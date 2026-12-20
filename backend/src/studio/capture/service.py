"""State logic for durable voice capture.

Routes stay thin: every decision (idempotency, gaps, two-step finalize,
purging, the no-speech rule) lives here.

Locking choices:
- Chunk writes, step-one finalize, discard, and purge lock the capture row with
  SELECT ... FOR UPDATE, serializing conflicting state transitions.
- Step two (join_capture in runner.py) runs out of band under a capture-scoped
  Postgres advisory lock over the frozen chunk set.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from studio.capture.runner import FinalizeRunner
from studio.capture.storage import ChunkStorage
from studio.config import Settings
from studio.core.models_work import Message
from studio.errors import ApiError
from studio.models import Capture, CaptureChunk, CaptureEvent, TranscriptionJob

#: How long POST /finalize waits for step two before returning processing.
FINALIZE_WAIT_S = 25.0

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


def rfc3339(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


async def lock_capture(session: AsyncSession, capture_id: uuid.UUID) -> Capture:
    cap = (
        await session.execute(select(Capture).where(Capture.id == capture_id).with_for_update())
    ).scalar_one_or_none()
    if cap is None:
        raise ApiError(404, "not_found", "capture not found", capture_id=str(capture_id))
    return cap


def progress_from(seqs: set[int], durations: dict[int, int]) -> dict[str, Any]:
    """Contiguous-run progress: next_seq, saved_through_ms, missing below highest."""
    highest = max(seqs) if seqs else -1
    run = 0
    while run in seqs:
        run += 1
    missing = [s for s in range(highest + 1) if s not in seqs]
    saved = sum(durations.get(s, 0) for s in range(run))
    return {
        "next_seq": run,
        "saved_through_ms": saved,
        "missing_seqs": missing,
        "highest_seq": highest,
    }


async def capture_progress(session: AsyncSession, capture_id: uuid.UUID) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(CaptureChunk.seq, CaptureChunk.duration_ms).where(
                CaptureChunk.capture_id == capture_id
            )
        )
    ).all()
    return progress_from({row.seq for row in rows}, {row.seq: row.duration_ms for row in rows})


def _is_interrupted(cap: Capture, settings: Settings, now: datetime) -> bool:
    if cap.state != "recording":
        return False
    cutoff = now - timedelta(seconds=settings.interrupted_after_s)
    return cap.last_activity_at < cutoff


def _capture_payload(
    cap: Capture,
    settings: Settings,
    now: datetime,
    progress: dict[str, Any],
    job: Any,  # a TranscriptionJob or a (capture_id, state, failure) row; reads .state/.failure
    reply: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": str(cap.id),
        "client_id": str(cap.client_id),
        "kind": cap.kind,
        "state": cap.state,
        "mime_type": cap.mime_type,
        "device_label": cap.device_label,
        "started_at": rfc3339(cap.started_at),
        "last_activity_at": rfc3339(cap.last_activity_at),
        "finalized_at": rfc3339(cap.finalized_at) if cap.finalized_at else None,
        "next_seq": progress["next_seq"],
        "saved_through_ms": progress["saved_through_ms"],
        "missing_seqs": progress["missing_seqs"],
        "interrupted": _is_interrupted(cap, settings, now),
        # The transcription job's real state (null until finalize creates the
        # job): clients keep showing pending text until it is done or failed,
        # and a failed job carries its one-line reason for the "Try again".
        "transcription": job.state if job is not None else None,
        "transcription_failure": job.failure if job is not None else None,
        "audio_problem": cap.audio_problem,
        # The director's reply to a review session (message.capture_id link),
        # once the workflow wrote it; null until then and for every other
        # capture. The review dock shows it when it arrives.
        "reply": reply,
    }


async def _director_replies(
    session: AsyncSession, capture_ids: list[uuid.UUID]
) -> dict[uuid.UUID, dict[str, Any]]:
    """The director reply message linked to each capture, newest wins.

    The review and triage workflows answer a session with one director
    message linked to the recording (message.capture_id); this is how a
    client reads the answer back per capture without the conversation.
    """
    if not capture_ids:
        return {}
    rows = (
        await session.execute(
            select(Message)
            .where(Message.capture_id.in_(capture_ids), Message.role == "director")
            .order_by(Message.created_at.asc(), Message.id.asc())
        )
    ).scalars()
    replies: dict[uuid.UUID, dict[str, Any]] = {}
    for msg in rows:
        if msg.capture_id is None:
            continue
        replies[msg.capture_id] = {
            "message_id": str(msg.id),
            "text": msg.text,
            "project_id": str(msg.project_id) if msg.project_id else None,
        }
    return replies


async def serialize_capture(
    session: AsyncSession, settings: Settings, cap: Capture
) -> dict[str, Any]:
    progress = await capture_progress(session, cap.id)
    job = (
        await session.execute(select(TranscriptionJob).where(TranscriptionJob.capture_id == cap.id))
    ).scalar_one_or_none()
    replies = await _director_replies(session, [cap.id])
    return _capture_payload(cap, settings, _now(), progress, job, replies.get(cap.id))


async def get_capture(
    session: AsyncSession, settings: Settings, capture_id: uuid.UUID
) -> dict[str, Any]:
    cap = (
        await session.execute(select(Capture).where(Capture.id == capture_id))
    ).scalar_one_or_none()
    if cap is None:
        raise ApiError(404, "not_found", "capture not found", capture_id=str(capture_id))
    return await serialize_capture(session, settings, cap)


async def list_captures(
    session: AsyncSession,
    settings: Settings,
    state: str | None,
    interrupted: bool | None,
) -> list[dict[str, Any]]:
    query = select(Capture).order_by(Capture.started_at.desc())
    if state is not None:
        query = query.where(Capture.state == state)
    cutoff = _now() - timedelta(seconds=settings.interrupted_after_s)
    if interrupted is True:
        query = query.where(Capture.state == "recording", Capture.last_activity_at < cutoff)
    elif interrupted is False:
        query = query.where(or_(Capture.state != "recording", Capture.last_activity_at >= cutoff))
    caps = list((await session.execute(query)).scalars().all())
    if not caps:
        return []
    ids = [cap.id for cap in caps]
    chunk_rows = (
        await session.execute(
            select(CaptureChunk.capture_id, CaptureChunk.seq, CaptureChunk.duration_ms).where(
                CaptureChunk.capture_id.in_(ids)
            )
        )
    ).all()
    seqs: dict[uuid.UUID, set[int]] = {}
    durations: dict[uuid.UUID, dict[int, int]] = {}
    for row in chunk_rows:
        seqs.setdefault(row.capture_id, set()).add(row.seq)
        durations.setdefault(row.capture_id, {})[row.seq] = row.duration_ms
    jobs = {
        row.capture_id: row
        for row in (
            await session.execute(
                select(
                    TranscriptionJob.capture_id,
                    TranscriptionJob.state,
                    TranscriptionJob.failure,
                ).where(TranscriptionJob.capture_id.in_(ids))
            )
        ).all()
    }
    now = _now()
    replies = await _director_replies(session, ids)
    result = []
    for cap in caps:
        progress = progress_from(seqs.get(cap.id, set()), durations.get(cap.id, {}))
        result.append(
            _capture_payload(cap, settings, now, progress, jobs.get(cap.id), replies.get(cap.id))
        )
    return result


async def create_capture(
    session: AsyncSession, settings: Settings, payload: dict[str, Any]
) -> tuple[dict[str, Any], bool]:
    """Create a capture, or return the existing one when ``client_id`` repeats."""
    started_at: datetime = payload["started_at"]
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=UTC)
    cap = Capture(
        client_id=payload["client_id"],
        kind=payload["kind"],
        mime_type=payload["mime_type"],
        device_label=payload.get("device_label"),
        started_at=started_at,
        last_activity_at=_now(),
    )
    created = True
    result_cap: Capture = cap
    try:
        async with session.begin():
            existing = (
                await session.execute(select(Capture).where(Capture.client_id == cap.client_id))
            ).scalar_one_or_none()
            if existing is not None:
                created = False
                result_cap = existing
            else:
                session.add(cap)
    except IntegrityError:
        existing = (
            await session.execute(select(Capture).where(Capture.client_id == cap.client_id))
        ).scalar_one_or_none()
        if existing is None:
            raise
        created = False
        result_cap = existing
    return await serialize_capture(session, settings, result_cap), created


async def put_chunk(
    session: AsyncSession,
    storage: ChunkStorage,
    capture_id: uuid.UUID,
    seq: int,
    body: bytes,
    *,
    sha256: str,
    segment: int,
    start_ms: int,
    duration_ms: int,
    speech_ms: int | None,
) -> dict[str, Any]:
    """Store one chunk durably, then acknowledge. Idempotent by (capture_id, seq)."""
    tmp = await storage.write_chunk_temp(capture_id, body)
    try:
        async with session.begin():
            cap = await lock_capture(session, capture_id)
            existing = (
                await session.execute(
                    select(CaptureChunk).where(
                        CaptureChunk.capture_id == capture_id, CaptureChunk.seq == seq
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                if existing.sha256 != sha256:
                    raise ApiError(
                        409,
                        "chunk_conflict",
                        "chunk conflicts with the stored chunk for this seq",
                        seq=seq,
                        stored_sha256=existing.sha256,
                        provided_sha256=sha256,
                    )
                if cap.purged_at is not None:
                    raise ApiError(
                        410,
                        "audio_purged",
                        "capture audio has been purged",
                        seq=seq,
                    )
                progress = await capture_progress(session, capture_id)
                response = {
                    "seq": seq,
                    "duplicate": True,
                    "next_seq": progress["next_seq"],
                    "saved_through_ms": progress["saved_through_ms"],
                    "missing_seqs": progress["missing_seqs"],
                }
            else:
                if cap.state == "discarded":
                    # Walk item #1: an upload in flight when the owner hit
                    # "Discard for good". 410 (not 409) tells the client the
                    # upload is done for good: it drops the chunk instead of
                    # surfacing "capture is not recording" on a recording the
                    # owner already threw away.
                    raise ApiError(
                        410,
                        "capture_discarded",
                        "capture was discarded; the late chunk is dropped",
                        seq=seq,
                    )
                if cap.state != "recording":
                    raise ApiError(
                        409, "not_recording", "capture is not recording", state=cap.state
                    )
                await storage.commit_chunk_file(tmp, capture_id, seq)
                session.add(
                    CaptureChunk(
                        capture_id=capture_id,
                        seq=seq,
                        segment=segment,
                        start_ms=start_ms,
                        duration_ms=duration_ms,
                        speech_ms=speech_ms,
                        sha256=sha256,
                        size_bytes=len(body),
                        path=storage.chunk_relpath(capture_id, seq),
                    )
                )
                await session.flush()
                progress = await capture_progress(session, capture_id)
                cap.next_seq = progress["next_seq"]
                cap.saved_through_ms = progress["saved_through_ms"]
                cap.highest_seq = progress["highest_seq"]
                cap.last_activity_at = _now()
                response = {
                    "seq": seq,
                    "duplicate": False,
                    "next_seq": progress["next_seq"],
                    "saved_through_ms": progress["saved_through_ms"],
                    "missing_seqs": progress["missing_seqs"],
                }
        storage.remove_file(tmp)
        return response
    except BaseException:
        storage.remove_file(tmp)
        raise


async def add_events(
    session: AsyncSession, capture_id: uuid.UUID, events: list[dict[str, Any]]
) -> dict[str, int]:
    """Accept context events, idempotent by (capture_id, client_seq)."""
    async with session.begin():
        cap = await lock_capture(session, capture_id)
        if cap.state != "recording":
            raise ApiError(
                409, "not_recording", "capture is not recording; events are closed", state=cap.state
            )
        accepted = 0
        if events:
            stmt = (
                pg_insert(CaptureEvent)
                .values(
                    [
                        {
                            "capture_id": capture_id,
                            "client_seq": event["client_seq"],
                            "at_ms": event["at_ms"],
                            "type": event["type"],
                            "payload": event["payload"],
                        }
                        for event in events
                    ]
                )
                .on_conflict_do_nothing(index_elements=["capture_id", "client_seq"])
                .returning(CaptureEvent.id)
            )
            result = await session.execute(stmt)
            accepted = len(result.all())
        cap.last_activity_at = _now()
    return {"accepted": accepted, "duplicates": len(events) - accepted}


async def finalize(
    session: AsyncSession,
    settings: Settings,
    runner: FinalizeRunner,
    capture_id: uuid.UUID,
    last_seq: int,
    accept_gaps: bool = False,
    wait_timeout_s: float = FINALIZE_WAIT_S,
) -> dict[str, Any]:
    """Step one: validate completeness, freeze chunks as ``processing``, and wait for step two."""
    should_wait = False
    async with session.begin():
        cap = await lock_capture(session, capture_id)
        if cap.state in ("finalized", "no_speech"):
            return await serialize_capture(session, settings, cap)
        if cap.state == "discarded":
            raise ApiError(409, "not_recording", "capture was discarded", state=cap.state)
        if cap.state == "processing":
            should_wait = True
        else:
            rows = (
                await session.execute(
                    select(CaptureChunk.seq).where(CaptureChunk.capture_id == capture_id)
                )
            ).all()
            seqs = {row.seq for row in rows}
            highest = max(seqs) if seqs else -1
            missing = [s for s in range(highest + 1) if s not in seqs]
            if highest > last_seq:
                raise ApiError(
                    409,
                    "more_audio_exists",
                    "capture has chunks beyond last_seq",
                    highest_seq=highest,
                    last_seq=last_seq,
                )
            if not accept_gaps and (highest < last_seq or missing):
                gaps = [s for s in range(max(highest, last_seq) + 1) if s not in seqs]
                raise ApiError(
                    409,
                    "incomplete",
                    "capture is not complete",
                    missing_seqs=gaps,
                    highest_seq=highest,
                    last_seq=last_seq,
                )
            cap.state = "processing"
            cap.accept_gaps = accept_gaps
            cap.finalize_last_seq = last_seq
            cap.last_activity_at = _now()
            should_wait = True

    if should_wait:
        entry, start_gen = runner.enqueue(capture_id, wake=True)
        await runner.wait_for(entry, start_gen, wait_s=wait_timeout_s)

    session.expire_all()
    async with session.begin():
        cap = (await session.execute(select(Capture).where(Capture.id == capture_id))).scalar_one()
        return await serialize_capture(session, settings, cap)


async def discard_capture(
    session: AsyncSession, settings: Settings, capture_id: uuid.UUID
) -> dict[str, Any]:
    """Discard a recording. Raw files are kept until an explicit purge."""
    async with session.begin():
        cap = await lock_capture(session, capture_id)
        if cap.state == "discarded":
            return await serialize_capture(session, settings, cap)
        if cap.state != "recording":
            raise ApiError(409, "not_recording", "capture is not recording", state=cap.state)
        cap.state = "discarded"
        cap.last_activity_at = _now()
        return await serialize_capture(session, settings, cap)


async def purge_audio(session: AsyncSession, storage: ChunkStorage, capture_id: uuid.UUID) -> None:
    """Delete stored audio under capture lock, tolerating missing files, and set purged_at."""
    async with session.begin():
        cap = await lock_capture(session, capture_id)
        if cap.state not in ("no_speech", "discarded"):
            raise ApiError(
                409,
                "not_purgeable",
                "audio can only be purged for no_speech or discarded captures",
                state=cap.state,
            )
        await storage.purge_capture(capture_id)
        if cap.purged_at is None:
            cap.purged_at = _now()


async def resolve_audio_path(
    session: AsyncSession, storage: ChunkStorage, capture_id: uuid.UUID
) -> Path:
    cap = (
        await session.execute(select(Capture).where(Capture.id == capture_id))
    ).scalar_one_or_none()
    if cap is None:
        raise ApiError(404, "not_found", "capture not found", capture_id=str(capture_id))
    if cap.state in ("recording", "processing"):
        raise ApiError(404, "not_finalized", "joined audio is available only after finalize")
    if cap.state not in ("finalized", "no_speech"):
        raise ApiError(404, "audio_unavailable", "joined audio is not available")
    path = storage.joined_audio_path(capture_id)
    if not path.is_file():
        raise ApiError(404, "audio_unavailable", "joined audio is not available")
    return path
