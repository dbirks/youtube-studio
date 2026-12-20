"""Narration in the owner's own voice: takes, word check, choice, build.

Contract: docs/contracts/app.md, "Narration in the owner's own voice".

A take is a finalized capture of kind ``narration`` bound to one script
segment of a revision. The background word check uses the same recogniser
(``voice.asr.transcribe``) and the same verifier (``voice.verify`` with the
glossary) as the capture transcription path, but narration takes are never
owner notes: they create no message and no director run. The check queue is
the take row itself (``check_state`` pending -> running -> done/failed), so a
server restart during a check loses nothing; ``NarrationCheckRunner`` reclaims
stale rows at startup.

Interpretation note: ``missing`` counts segments without a *chosen* take and
``ready`` means every segment has one; segments without a take keep the
synthetic voice (the build contract allows building with any chosen subset).
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from studio.capture.service import rfc3339
from studio.core import events
from studio.core.models import Revision, Run
from studio.core.models_narration import NarrationBuild, NarrationChoice, NarrationTake
from studio.core.services.serializers import revision_summary_dict
from studio.core.services.status_line import refresh_status_line
from studio.core.services.voices import sample_glossary, voices_glossary_overrides
from studio.errors import ApiError
from studio.models import Capture, CaptureChunk
from studio.voice.verify import verify

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(UTC)


#: After this many attempts a failing word check is marked failed for good.
MAX_CHECK_ATTEMPTS = 4


class CheckFailure(Exception):
    """A word-check outcome that retrying cannot fix."""


async def _load_revision(session: AsyncSession, revision_id: uuid.UUID) -> Revision:
    rev = await session.get(Revision, revision_id)
    if rev is None:
        raise ApiError(404, "not_found", "revision not found", revision_id=str(revision_id))
    return rev


def _script_rows(rev: Revision) -> list[dict]:
    return [dict(row) for row in (rev.script or []) if isinstance(row, dict)]


def _segment_text(row: dict) -> str:
    return str(row.get("written") or row.get("spoken") or "")


def _take_dict(take: NarrationTake) -> dict[str, Any]:
    return {
        "id": str(take.id),
        "capture_id": str(take.capture_id),
        "media_url": f"/api/captures/{take.capture_id}/audio",
        "duration_ms": take.duration_ms,
        "created_at": rfc3339(take.created_at),
        "state": take.state,
        "heard": take.heard,
        "differences": list(take.differences or []),
        "problem": take.problem,
    }


def _differences_from_report(report) -> list[dict[str, str | None]]:
    """Contract shape: [{"expected": str|null, "heard": str|null}, ...]."""
    out: list[dict[str, str | None]] = []
    for diff in [*report.omitted, *report.added, *report.substituted]:
        out.append({"expected": diff.expected_surface, "heard": diff.asr_surface})
    return out


async def get_narration(session: AsyncSession, revision_id: uuid.UUID) -> dict[str, Any]:
    """The Narration object for a revision (contract: GET .../narration)."""
    rev = await _load_revision(session, revision_id)
    takes = (
        (
            await session.execute(
                select(NarrationTake)
                .where(NarrationTake.revision_id == rev.id)
                .order_by(NarrationTake.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    takes_by_segment: dict[str, list[NarrationTake]] = {}
    for take in takes:
        takes_by_segment.setdefault(take.segment_id, []).append(take)
    choices = {
        row.segment_id: row.take_id
        for row in (
            await session.execute(
                select(NarrationChoice).where(NarrationChoice.revision_id == rev.id)
            )
        )
        .scalars()
        .all()
    }
    build = (
        await session.execute(select(NarrationBuild).where(NarrationBuild.revision_id == rev.id))
    ).scalar_one_or_none()

    segments: list[dict[str, Any]] = []
    for row in _script_rows(rev):
        segment_id = str(row.get("id") or "")
        chosen = choices.get(segment_id)
        segments.append(
            {
                "segment_id": segment_id,
                "text": _segment_text(row),
                "start_ms": int(row.get("start_ms") or 0),
                "end_ms": int(row.get("end_ms") or 0),
                "takes": [_take_dict(t) for t in takes_by_segment.get(segment_id, [])],
                "chosen_take_id": str(chosen) if chosen is not None else None,
            }
        )
    missing = sum(1 for segment in segments if segment["chosen_take_id"] is None)
    return {
        "revision_id": str(rev.id),
        "segments": segments,
        "ready": missing == 0,
        "missing": missing,
        "result_revision_id": (
            str(build.result_revision_id)
            if build is not None and build.result_revision_id
            else None
        ),
    }


async def create_take(
    session: AsyncSession, revision_id: uuid.UUID, capture_id: uuid.UUID, segment_id: str
) -> tuple[dict[str, Any], bool]:
    """Bind a finalized narration capture to a segment; returns (take, created).

    The same capture posted again returns the same take (contract), and the
    take starts in state ``checking`` with a durable pending word check.
    """
    rev = await _load_revision(session, revision_id)

    known = {str(row.get("id") or "") for row in _script_rows(rev)}
    if segment_id not in known:
        raise ApiError(
            422, "validation_error", "unknown segment_id for this revision", segment_id=segment_id
        )

    existing = (
        await session.execute(select(NarrationTake).where(NarrationTake.capture_id == capture_id))
    ).scalar_one_or_none()
    if existing is not None:
        if existing.segment_id == segment_id:
            return _take_dict(existing), False
        raise ApiError(
            409,
            "already_a_take",
            "this recording is already a take for another segment",
            capture_id=str(capture_id),
            segment_id=existing.segment_id,
        )

    cap = await session.get(Capture, capture_id)
    if cap is None:
        raise ApiError(404, "not_found", "capture not found", capture_id=str(capture_id))
    if cap.kind != "narration":
        raise ApiError(
            422,
            "validation_error",
            'this recording is not a narration take; record narration with kind "narration"',
            capture_kind=cap.kind,
        )
    if cap.state != "finalized":
        raise ApiError(
            409,
            "invalid_state",
            "the recording is not finished yet; wait for it to finalize",
            capture_state=cap.state,
        )

    duration_ms = int(cap.saved_through_ms or 0)
    if duration_ms <= 0:
        total = (
            await session.execute(
                select(func.coalesce(func.sum(CaptureChunk.duration_ms), 0)).where(
                    CaptureChunk.capture_id == cap.id
                )
            )
        ).scalar_one()
        duration_ms = int(total)

    take = NarrationTake(
        revision_id=rev.id,
        segment_id=segment_id,
        capture_id=cap.id,
        state="checking",
        check_state="pending",
        duration_ms=duration_ms,
    )
    session.add(take)
    await session.flush()
    await events.append(session, "narration.updated", rev.project_id, rev.id)
    return _take_dict(take), True


async def choose_take(
    session: AsyncSession, revision_id: uuid.UUID, segment_id: str, take_id: uuid.UUID | None
) -> dict[str, Any]:
    """Choose a take for a segment, or pass ``None`` to return to synthetic."""
    rev = await _load_revision(session, revision_id)
    known = {str(row.get("id") or "") for row in _script_rows(rev)}
    if segment_id not in known:
        raise ApiError(
            422, "validation_error", "unknown segment_id for this revision", segment_id=segment_id
        )
    if take_id is not None:
        take = await session.get(NarrationTake, take_id)
        if take is None:
            raise ApiError(404, "not_found", "take not found", take_id=str(take_id))
        if take.revision_id != rev.id:
            raise ApiError(
                422,
                "validation_error",
                "this take belongs to another revision",
                take_id=str(take_id),
            )
        if take.segment_id != segment_id:
            raise ApiError(
                422,
                "validation_error",
                "this take is not for this segment",
                take_id=str(take_id),
                segment_id=segment_id,
            )
    stmt = (
        pg_insert(NarrationChoice)
        .values(revision_id=rev.id, segment_id=segment_id, take_id=take_id)
        .on_conflict_do_update(
            index_elements=["revision_id", "segment_id"],
            set_={"take_id": take_id},
        )
    )
    await session.execute(stmt)
    await events.append(session, "narration.updated", rev.project_id, rev.id)
    return await get_narration(session, rev.id)


async def build_narration(
    session: AsyncSession, launcher, revision_id: uuid.UUID
) -> dict[str, Any]:
    """Queue a revise run that rebuilds the revision with the chosen takes.

    409 ``nothing_chosen`` when no take is chosen. Segments without a chosen
    take keep the synthetic voice; the revise run reads the source revision's
    ``narration_choice`` rows (production-side concern).
    """
    rev = await _load_revision(session, revision_id)
    chosen_count = (
        (
            await session.execute(
                select(NarrationChoice).where(
                    NarrationChoice.revision_id == rev.id, NarrationChoice.take_id.is_not(None)
                )
            )
        )
        .scalars()
        .all()
    )
    if not chosen_count:
        raise ApiError(
            409,
            "nothing_chosen",
            "choose at least one take before building; nothing is chosen yet",
        )

    max_num = (
        await session.execute(
            select(func.coalesce(func.max(Revision.number), 0)).where(
                Revision.candidate_id == rev.candidate_id
            )
        )
    ).scalar_one()
    now_run = Run(
        project_id=rev.project_id,
        kind="revise",
        state="queued",
        note=f"narration rebuild from rev {rev.number}: {len(chosen_count)} segment(s)",
    )
    session.add(now_run)
    await session.flush()

    new_rev = Revision(
        candidate_id=rev.candidate_id,
        project_id=rev.project_id,
        number=int(max_num) + 1,
        parent_ids=[str(rev.id)],
        branch=False,
        state="queued",
        progress=0.0,
        detail="Queued narration rebuild",
        change_summary=(
            f"Narration rebuild of rev {rev.number}: "
            f"{len(chosen_count)} segment(s) in the owner's voice"
        ),
        title=rev.title,
        mental_object=dict(rev.mental_object or {}),
        script=list(rev.script or []),
        scenes=list(rev.scenes or []),
        cues=list(rev.cues or []),
        claim_ids=list(rev.claim_ids or []),
        voice=dict(rev.voice or {}),
        checks=[],
        guidance_version_id=rev.guidance_version_id,
        script_text=rev.script_text,
    )
    session.add(new_rev)
    await session.flush()
    await refresh_status_line(session, rev.project_id)

    await launcher.start_revise(
        session,
        rev.project_id,
        new_rev.id,
        run_id=now_run.id,
        note=now_run.note,
    )
    await session.execute(
        pg_insert(NarrationBuild)
        .values(revision_id=rev.id, result_revision_id=new_rev.id)
        .on_conflict_do_update(
            index_elements=["revision_id"], set_={"result_revision_id": new_rev.id}
        )
    )
    await events.append(session, "narration.updated", rev.project_id, rev.id)
    await events.append(session, "revision.updated", new_rev.project_id, new_rev.id)
    return revision_summary_dict(new_rev)


class NarrationCheckRunner:
    """Background word-check runner with startup recovery and retry backoff.

    Pattern follows ``capture.runner.FinalizeRunner``: the durable queue is in
    the database, so a restart during a check loses nothing. At startup every
    check still marked ``running`` (its process died mid-check) is returned to
    ``pending`` and drained again. Tests can inject ``transcriber``; in
    production the recogniser comes from the inference settings.

    Wiring note: ``app.py`` (owned by another slice) must construct one runner
    per process and start/stop it in the lifespan, exactly like
    ``finalize_runner``; until then the checks drain whenever a runner is
    started (tests do this directly).
    """

    def __init__(
        self,
        engine,
        session_factory,
        settings,
        storage,
        *,
        transcriber=None,
        poll_interval_s: float = 0.25,
        max_attempts: int = MAX_CHECK_ATTEMPTS,
    ) -> None:
        self.engine = engine
        self.session_factory = session_factory
        self.settings = settings
        self.storage = storage
        self._transcriber = transcriber
        self.poll_interval_s = poll_interval_s
        self.max_attempts = max_attempts
        self._task: asyncio.Task[None] | None = None
        self._stopping = False

    async def start(self) -> None:
        """Recover stale checks, then poll for pending ones."""
        self._stopping = False
        async with self.session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        "UPDATE narration_take SET check_state = 'pending', updated_at = now() "
                        "WHERE check_state = 'running'"
                    )
                )
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="narration-check")

    async def stop(self) -> None:
        self._stopping = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._task = None

    async def _loop(self) -> None:
        while not self._stopping:
            try:
                ran = await self.drain_once(limit=4)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the loop must survive errors
                logger.warning("narration check loop error: %s", exc)
                ran = 0
            if ran == 0:
                await asyncio.sleep(self.poll_interval_s)

    async def drain_once(self, limit: int = 1) -> int:
        """Claim and run pending checks; returns how many ran. Test-visible."""
        count = 0
        while count < limit:
            row = await self._claim_one()
            if row is None:
                break
            await self._run_check(row)
            count += 1
        return count

    async def _claim_one(self) -> dict | None:
        async with self.session_factory() as session:
            async with session.begin():
                result = await session.execute(
                    text(
                        "UPDATE narration_take "
                        "SET check_state = 'running', check_attempts = check_attempts + 1, "
                        "updated_at = now() "
                        "WHERE id = (SELECT id FROM narration_take "
                        "WHERE check_state = 'pending' AND state = 'checking' "
                        "ORDER BY created_at ASC FOR UPDATE SKIP LOCKED LIMIT 1) "
                        "RETURNING id, revision_id, segment_id, capture_id, check_attempts"
                    )
                )
                row = result.mappings().first()
        return dict(row) if row is not None else None

    async def _run_check(self, row: dict) -> None:
        attempts = int(row["check_attempts"])
        try:
            await self._check(row)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - record, retry or fail for good
            logger.warning("narration check %s failed: %s", row["id"], exc)
            await self._finish_error(row["id"], attempts, exc)

    async def _check(self, row: dict) -> None:
        take_id = row["id"]
        async with self.session_factory() as session:
            async with session.begin():
                take = await session.get(NarrationTake, take_id)
                if take is None or take.state != "checking":
                    return
                rev = await session.get(Revision, row["revision_id"])
                if rev is None:
                    raise CheckFailure("the revision no longer exists")
                expected = None
                for script_row in _script_rows(rev):
                    if str(script_row.get("id") or "") == row["segment_id"]:
                        expected = _segment_text(script_row)
                        break
                if expected is None:
                    raise CheckFailure("the segment is no longer in the script")
                cap = await session.get(Capture, row["capture_id"])
                if cap is None or cap.state != "finalized" or cap.purged_at is not None:
                    raise CheckFailure("the recording audio is not available")
                audio_path = self.storage.joined_audio_path(cap.id)
                if not audio_path.is_file():
                    raise CheckFailure("the recording audio is not available")
                glossary = sample_glossary(await voices_glossary_overrides(session))

        if self._transcriber is None:
            if not self.settings.inference_base_url:
                raise CheckFailure("speech recognition is not configured on this server")
            result = await self._default_transcribe(audio_path, self.settings.asr_model)
        else:
            result = await self._transcriber(audio_path, self.settings.asr_model)

        report = verify(expected, result.text, glossary=glossary)
        async with self.session_factory() as session:
            async with session.begin():
                take = await session.get(NarrationTake, take_id)
                if take is None or take.state != "checking":
                    return
                take.state = "ok" if report.ok else "differs"
                take.check_state = "done"
                take.heard = result.text
                take.differences = _differences_from_report(report)
                take.problem = None
                take.updated_at = _utcnow()
                await events.append(session, "narration.updated", rev.project_id, rev.id)

    async def _default_transcribe(self, audio_path, model: str):
        from studio.voice.asr import transcribe
        from studio.voice.client import InferenceClient

        key = None
        if self.settings.inference_api_key is not None:
            key = self.settings.inference_api_key.get_secret_value()
        client = InferenceClient(
            self.settings.inference_base_url or "",
            key,
            timeout_s=self.settings.inference_timeout_s,
            connect_timeout_s=self.settings.inference_connect_timeout_s,
            max_retries=self.settings.inference_max_retries,
        )
        return await transcribe(client, audio_path, model=model)

    async def _finish_error(self, take_id, attempts: int, exc: Exception) -> None:
        message = f"{type(exc).__name__}: {exc}"[:500]
        permanent = isinstance(exc, CheckFailure)
        async with self.session_factory() as session:
            async with session.begin():
                take = await session.get(NarrationTake, take_id)
                if take is None or take.state != "checking":
                    return
                take.check_last_error = message
                if permanent or attempts >= self.max_attempts:
                    take.check_state = "failed"
                    take.state = "failed"
                    # The owner reads this: the cause, without the name of the exception class.
                    reason = str(exc)[:500] or "speech recognition did not answer"
                    take.problem = f"the word check could not finish: {reason}"
                    rev = await session.get(Revision, take.revision_id)
                    project_id = rev.project_id if rev is not None else None
                    await events.append(session, "narration.updated", project_id, take.revision_id)
                else:
                    take.check_state = "pending"
                take.updated_at = _utcnow()
