"""State logic for durable voice capture.

Routes stay thin: every decision (idempotency, gaps, finalize races, the
no-speech rule) lives here. Transactions are owned by these functions; the
routes only hand over a session.

Locking choices:
- Chunk writes and finalize lock the capture row with SELECT ... FOR UPDATE,
  so concurrent PUTs of the same seq serialize: one stores, the other sees the
  committed row and reports a duplicate (or a hash conflict).
- ffmpeg assembly runs with NO row lock held. It can take seconds; holding the
  lock would stall every other upload of the capture. The state checks commit
  first, and the decision transaction re-verifies after assembly, so a chunk
  that lands mid-assembly is still accounted for.
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from studio.capture import speech
from studio.capture.storage import AssembledAudio, ChunkStorage, StorageError
from studio.config import Settings
from studio.errors import ApiError
from studio.models import Capture, CaptureChunk, CaptureEvent, TranscriptionJob

#: How many times finalize re-assembles when a chunk lands mid-assembly.
MAX_ASSEMBLY_ATTEMPTS = 5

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
    has_job: bool,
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
        "transcription": "pending" if has_job else None,
    }


async def serialize_capture(
    session: AsyncSession, settings: Settings, cap: Capture
) -> dict[str, Any]:
    progress = await capture_progress(session, cap.id)
    job = (
        await session.execute(
            select(TranscriptionJob.id).where(TranscriptionJob.capture_id == cap.id)
        )
    ).first()
    return _capture_payload(cap, settings, _now(), progress, job is not None)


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
    job_ids = {
        row.capture_id
        for row in (
            await session.execute(
                select(TranscriptionJob.capture_id).where(TranscriptionJob.capture_id.in_(ids))
            )
        ).all()
    }
    now = _now()
    result = []
    for cap in caps:
        progress = progress_from(seqs.get(cap.id, set()), durations.get(cap.id, {}))
        result.append(_capture_payload(cap, settings, now, progress, cap.id in job_ids))
    return result


async def create_capture(
    session: AsyncSession, settings: Settings, payload: dict[str, Any]
) -> tuple[dict[str, Any], bool]:
    """Create a capture, or return the existing one when ``client_id`` repeats.

    Returns ``(capture, created)``: ``created`` is True only for a fresh 201.
    """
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
        # Lost a race with a concurrent POST of the same client_id: that one wins.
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
    speech_ms: int,
) -> dict[str, Any]:
    """Store one chunk durably, then acknowledge. Idempotent by (capture_id, seq)."""
    # Write and fsync the temp file before taking the row lock so the lock is
    # held only for the checks, the atomic rename and the row commit.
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
                # Identical duplicate: 200 even if the capture is no longer recording.
                progress = await capture_progress(session, capture_id)
                response = {
                    "seq": seq,
                    "duplicate": True,
                    "next_seq": progress["next_seq"],
                    "saved_through_ms": progress["saved_through_ms"],
                    "missing_seqs": progress["missing_seqs"],
                }
            else:
                if cap.state != "recording":
                    raise ApiError(
                        409, "not_recording", "capture is not recording", state=cap.state
                    )
                # Durable write before the row commits (contract rule 1). The rename
                # and dir fsync are quick syscalls; unlike ffmpeg they do not justify
                # holding the row lock any longer.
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
        # After a successful commit: no-op when the file was renamed into place;
        # removes the unused temp on the duplicate path.
        storage.remove_file(tmp)
        return response
    except Exception:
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
            # RETURNING counts only rows actually inserted (conflicts are skipped),
            # which rowcount does not reliably report for multi-row ON CONFLICT.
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


async def _finish_capture(
    session: AsyncSession, cap: Capture, *, state: str, queue_job: bool
) -> None:
    cap.state = state
    cap.finalized_at = _now()
    cap.last_activity_at = _now()
    if queue_job:
        existing = (
            await session.execute(
                select(TranscriptionJob.id).where(TranscriptionJob.capture_id == cap.id)
            )
        ).first()
        if existing is None:
            session.add(TranscriptionJob(capture_id=cap.id, state="pending"))
            # autoflush is off; make the new job visible to the serialize read below.
            await session.flush()


async def finalize(
    session: AsyncSession,
    settings: Settings,
    storage: ChunkStorage,
    capture_id: uuid.UUID,
    last_seq: int,
    accept_gaps: bool = False,
) -> dict[str, Any]:
    """Finalize a capture: verify completeness, join audio, decide speech vs no_speech.

    Idempotent: an already-finalized capture returns as-is and never gets a
    second transcription job. With ``accept_gaps`` missing chunks are assembled
    as they exist and remain visible in ``missing_seqs``.
    """
    # Phase 1: validate under the row lock. This also serializes against a late
    # chunk PUT: whichever grabs the lock first wins, and a chunk that lands
    # after finalize is rejected as not_recording (or counted as a duplicate).
    async with session.begin():
        cap = await lock_capture(session, capture_id)
        if cap.state != "recording":
            return await serialize_capture(session, settings, cap)
        rows = (
            await session.execute(
                select(CaptureChunk.seq, CaptureChunk.segment).where(
                    CaptureChunk.capture_id == capture_id
                )
            )
        ).all()
        seqs = {row.seq for row in rows}
        highest = max(seqs) if seqs else -1
        missing = [s for s in range(highest + 1) if s not in seqs]
        # Reject when the highest stored seq is below last_seq, not only for gaps.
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
    # NOTE: no fast path here. Every finalized capture needs the joined audio
    # artifact for GET /audio, so assembly always runs; the client-speech shortcut
    # only affects the no_speech decision, which phase 3 makes.

    assembled: AssembledAudio | None = None
    try:
        for attempt in range(1, MAX_ASSEMBLY_ATTEMPTS + 1):
            if attempt > 1:
                async with session.begin():
                    rows = (
                        await session.execute(
                            select(CaptureChunk.seq, CaptureChunk.segment).where(
                                CaptureChunk.capture_id == capture_id
                            )
                        )
                    ).all()
            assembled_set = {(row.segment, row.seq) for row in rows}

            # Phase 2: assemble and analyse with no row lock held. Any failure is
            # treated as "speech present" in phase 3: filing a quiet note beats
            # losing audio.
            analysis: speech.SpeechAnalysis | None = None
            analysis_ok = False
            try:
                assembled = await storage.assemble(
                    capture_id, [(row.segment, row.seq) for row in rows]
                )
            except (StorageError, OSError, ValueError):
                assembled = None
            else:
                try:
                    analysis = await asyncio.to_thread(speech.analyze_pcm_file, assembled.pcm_path)
                    analysis_ok = True
                except (StorageError, OSError, ValueError):
                    analysis_ok = False

            # Phase 3: under the lock, confirm the assembled set still matches.
            # Do not publish the ogg until the set is confirmed.
            requeue = False
            async with session.begin():
                cap = await lock_capture(session, capture_id)
                if cap.state != "recording":
                    return await serialize_capture(session, settings, cap)
                current_rows = (
                    await session.execute(
                        select(
                            CaptureChunk.seq,
                            CaptureChunk.segment,
                            CaptureChunk.speech_ms,
                        ).where(CaptureChunk.capture_id == capture_id)
                    )
                ).all()
                current_set = {(row.segment, row.seq) for row in current_rows}
                if current_set != assembled_set:
                    if attempt >= MAX_ASSEMBLY_ATTEMPTS:
                        logger.error(
                            "capture %s changed chunks during %d assembly attempts;"
                            " finalizing as speech with the last assembly",
                            capture_id,
                            MAX_ASSEMBLY_ATTEMPTS,
                        )
                        if assembled is not None:
                            try:
                                await storage.publish_assembled(capture_id, assembled)
                            except (StorageError, OSError) as exc:
                                logger.error(
                                    "publishing last assembly failed for %s: %s",
                                    capture_id,
                                    exc,
                                )
                        await _finish_capture(session, cap, state="finalized", queue_job=True)
                    else:
                        requeue = True
                else:
                    if assembled is not None:
                        try:
                            await storage.publish_assembled(capture_id, assembled)
                        except (StorageError, OSError) as exc:
                            logger.error("publishing assembly failed for %s: %s", capture_id, exc)
                            analysis = None
                            analysis_ok = False
                    client_speech_now = sum(row.speech_ms for row in current_rows)
                    server_speech = analysis_ok and analysis is not None and analysis.speech
                    if not current_rows:
                        state = "no_speech"
                    elif client_speech_now > 0 or not analysis_ok or server_speech:
                        state = "finalized"
                    else:
                        state = "no_speech"
                    await _finish_capture(session, cap, state=state, queue_job=state == "finalized")
            if requeue:
                if assembled is not None:
                    await storage.remove_work_dir(assembled.work_dir)
                    assembled = None
                continue
            return await serialize_capture(session, settings, cap)
    finally:
        if assembled is not None:
            await storage.remove_work_dir(assembled.work_dir)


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
    """Delete stored audio, but only for no_speech or discarded captures."""
    async with session.begin():
        cap = await lock_capture(session, capture_id)
        if cap.state not in ("no_speech", "discarded"):
            raise ApiError(
                409,
                "not_purgeable",
                "audio can only be purged for no_speech or discarded captures",
                state=cap.state,
            )
    # Files go after the state check commits; purge is an explicit, owner-driven act.
    await storage.purge_capture(capture_id)


async def resolve_audio_path(
    session: AsyncSession, storage: ChunkStorage, capture_id: uuid.UUID
) -> Path:
    cap = (
        await session.execute(select(Capture).where(Capture.id == capture_id))
    ).scalar_one_or_none()
    if cap is None:
        raise ApiError(404, "not_found", "capture not found", capture_id=str(capture_id))
    if cap.state == "recording":
        raise ApiError(404, "not_finalized", "joined audio is available only after finalize")
    path = storage.joined_audio_path(capture_id)
    if not path.is_file():
        raise ApiError(404, "audio_unavailable", "joined audio is not available")
    return path
