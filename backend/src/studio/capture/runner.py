"""Background finalize step-two runner and Postgres advisory-locked join."""

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from studio.capture.media import ChunkRef
from studio.capture.storage import (
    ChunkStorage,
    StorageError,
    TransientStorageError,
    UndecodableAudioError,
)
from studio.config import Settings
from studio.models import Capture, CaptureChunk, TranscriptionJob

logger = logging.getLogger(__name__)

JoinStatus = Literal["done", "already_done", "not_found", "locked", "retry", "undecodable_retry"]


@dataclass(frozen=True)
class JoinOutcome:
    status: JoinStatus
    error: str | None = None


def _now() -> datetime:
    return datetime.now(UTC)


def _advisory_lock_key(capture_id: uuid.UUID) -> int:
    return int.from_bytes(capture_id.bytes[:8], "big", signed=True)


def _build_audio_problem(
    expected_ms: int, decoded_ms: float, failed_seqs: list[int]
) -> dict[str, str] | None:
    missing_ms = expected_ms - decoded_ms
    duration_shortfall = expected_ms > 0 and missing_ms > 1000.0
    if failed_seqs and duration_shortfall:
        return {
            "code": "partial_decode",
            "message": (
                f"some audio chunks could not be decoded (seqs {failed_seqs}; "
                f"{missing_ms / 1000:.1f}s missing); decoded audio was kept"
            ),
        }
    if failed_seqs:
        return {
            "code": "partial_decode",
            "message": (
                f"some audio chunks could not be decoded (seqs {failed_seqs}); "
                "decoded audio was kept"
            ),
        }
    if duration_shortfall:
        return {
            "code": "duration_mismatch",
            "message": (
                f"decoded audio is {missing_ms / 1000:.1f}s shorter than expected "
                f"({decoded_ms / 1000:.1f}s of {expected_ms / 1000:.1f}s); "
                "decoded audio was kept"
            ),
        }
    return None


async def _record_join_error(
    session_factory: async_sessionmaker[AsyncSession],
    capture_id: uuid.UUID,
    error_message: str,
    *,
    finalize_undecodable_after: int | None = None,
) -> bool:
    """Increment join_attempts and store last error. Returns True if finalized as undecodable."""
    async with session_factory() as session:
        async with session.begin():
            cap = (
                await session.execute(
                    select(Capture).where(Capture.id == capture_id).with_for_update()
                )
            ).scalar_one_or_none()
            if cap is None or cap.state != "processing":
                return False
            cap.join_attempts += 1
            cap.join_last_error = error_message[:500]
            if (
                finalize_undecodable_after is not None
                and cap.join_attempts >= finalize_undecodable_after
            ):
                now = _now()
                cap.state = "finalized"
                cap.finalized_at = now
                cap.last_activity_at = now
                cap.audio_problem = {
                    "code": "undecodable",
                    "message": "recorded audio could not be decoded",
                }
                return True
            return False


async def join_capture(
    engine: AsyncEngine,
    session_factory: async_sessionmaker[AsyncSession],
    storage: ChunkStorage,
    capture_id: uuid.UUID,
    *,
    undecodable_max_attempts: int = 3,
) -> JoinOutcome:
    """Run step two for a capture under a capture-scoped Postgres advisory lock."""
    lock_key = _advisory_lock_key(capture_id)
    async with engine.connect() as raw_conn:
        lock_conn = await raw_conn.execution_options(isolation_level="AUTOCOMMIT")
        acquired = (
            await lock_conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": lock_key})
        ).scalar_one()
        if not acquired:
            return JoinOutcome("locked")

        try:
            async with session_factory() as session:
                cap = (
                    await session.execute(select(Capture).where(Capture.id == capture_id))
                ).scalar_one_or_none()
                if cap is None:
                    return JoinOutcome("not_found")
                if cap.state != "processing":
                    return JoinOutcome("already_done")
                chunk_rows = (
                    (
                        await session.execute(
                            select(CaptureChunk)
                            .where(CaptureChunk.capture_id == capture_id)
                            .order_by(CaptureChunk.seq.asc())
                        )
                    )
                    .scalars()
                    .all()
                )

            if not chunk_rows:
                async with session_factory() as session:
                    async with session.begin():
                        cap = (
                            await session.execute(
                                select(Capture).where(Capture.id == capture_id).with_for_update()
                            )
                        ).scalar_one_or_none()
                        if cap is None or cap.state != "processing":
                            return JoinOutcome("already_done")
                        now = _now()
                        cap.state = "no_speech"
                        cap.finalized_at = now
                        cap.last_activity_at = now
                        cap.audio_problem = None
                        cap.join_last_error = None
                return JoinOutcome("done")

            chunk_refs = [
                ChunkRef(
                    seq=row.seq,
                    segment=row.segment,
                    duration_ms=row.duration_ms,
                    size_bytes=row.size_bytes,
                    path=storage.chunk_path(capture_id, row.seq),
                )
                for row in chunk_rows
            ]

            try:
                assembled = await storage.assemble(capture_id, chunk_refs)
            except UndecodableAudioError as exc:
                finalized = await _record_join_error(
                    session_factory,
                    capture_id,
                    str(exc),
                    finalize_undecodable_after=undecodable_max_attempts,
                )
                return JoinOutcome("done" if finalized else "undecodable_retry", error=str(exc))
            except (TransientStorageError, StorageError, OSError) as exc:
                await _record_join_error(session_factory, capture_id, str(exc))
                return JoinOutcome("retry", error=str(exc))

            try:
                try:
                    await storage.publish_assembled(capture_id, assembled)
                except (StorageError, OSError) as exc:
                    await _record_join_error(session_factory, capture_id, str(exc))
                    return JoinOutcome("retry", error=str(exc))

                failed_seqs = [
                    seq for result in assembled.run_results if not result.ok for seq in result.seqs
                ]
                audio_problem = _build_audio_problem(
                    assembled.expected_duration_ms,
                    assembled.decoded_duration_ms,
                    failed_seqs,
                )
                explicit_zero = all(
                    row.speech_ms is not None and row.speech_ms == 0 for row in chunk_rows
                )
                server_speech = assembled.speech_analysis.speech
                if (
                    explicit_zero
                    and assembled.all_runs_ok
                    and audio_problem is None
                    and not server_speech
                ):
                    final_state = "no_speech"
                else:
                    final_state = "finalized"

                async with session_factory() as session:
                    async with session.begin():
                        cap = (
                            await session.execute(
                                select(Capture).where(Capture.id == capture_id).with_for_update()
                            )
                        ).scalar_one_or_none()
                        if cap is None or cap.state != "processing":
                            return JoinOutcome("already_done")
                        now = _now()
                        cap.state = final_state
                        cap.finalized_at = now
                        cap.last_activity_at = now
                        cap.audio_problem = audio_problem
                        cap.join_last_error = None
                        if final_state == "finalized" and cap.kind != "narration":
                            # Narration takes are checked by the narration
                            # word-check runner, never by the message/director
                            # transcription path (docs/contracts/app.md,
                            # "Narration in the owner's own voice").
                            stmt = (
                                pg_insert(TranscriptionJob)
                                .values(capture_id=cap.id, state="pending")
                                .on_conflict_do_nothing(index_elements=["capture_id"])
                            )
                            await session.execute(stmt)
                return JoinOutcome("done")
            finally:
                await storage.remove_work_dir(assembled.work_dir)
        finally:
            try:
                await lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": lock_key})
            except Exception:
                pass


@dataclass
class _RunnerEntry:
    task: asyncio.Task[None] | None = None
    wake_event: asyncio.Event = field(default_factory=asyncio.Event)
    cond: asyncio.Condition = field(default_factory=asyncio.Condition)
    generation: int = 0
    done: bool = False


class FinalizeRunner:
    """In-process background runner for step two with startup recovery and backoff."""

    def __init__(
        self,
        engine: AsyncEngine,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        storage: ChunkStorage,
    ) -> None:
        self.engine = engine
        self.session_factory = session_factory
        self.settings = settings
        self.storage = storage
        self.base_backoff_s: float = 1.0
        self.max_backoff_s: float = 60.0
        self.undecodable_max_attempts: int = 3
        self.undecodable_backoff_s: float = 0.05
        self.locked_retry_s: float = 0.5
        self._entries: dict[uuid.UUID, _RunnerEntry] = {}
        self._stopping = False

    async def start(self) -> None:
        """Pick up every capture already in ``processing`` at startup."""
        self._stopping = False
        async with self.session_factory() as session:
            ids = (
                (await session.execute(select(Capture.id).where(Capture.state == "processing")))
                .scalars()
                .all()
            )
        for capture_id in ids:
            self.enqueue(capture_id)

    async def stop(self) -> None:
        """Cancel active join tasks on shutdown; BaseException cleans procs and work dirs."""
        self._stopping = True
        entries = list(self._entries.values())
        tasks = [
            entry.task for entry in entries if entry.task is not None and not entry.task.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._entries.clear()

    def enqueue(self, capture_id: uuid.UUID, *, wake: bool = False) -> tuple[_RunnerEntry, int]:
        """Ensure a background join task is running for ``capture_id``."""
        entry = self._entries.get(capture_id)
        if entry is None or entry.done or (entry.task is not None and entry.task.done()):
            entry = _RunnerEntry()
            self._entries[capture_id] = entry
            if not self._stopping:
                entry.task = asyncio.create_task(
                    self._run_loop(capture_id, entry),
                    name=f"join-capture-{capture_id}",
                )
            else:
                entry.done = True
        elif wake:
            entry.wake_event.set()
        return entry, entry.generation

    async def wait_for(
        self, entry: _RunnerEntry, start_generation: int, wait_s: float = 25.0
    ) -> None:
        """Wait up to ``wait_s`` seconds for one attempt or final completion."""
        if entry.done or entry.generation > start_generation:
            return
        try:
            async with asyncio.timeout(wait_s):
                async with entry.cond:
                    await entry.cond.wait_for(
                        lambda: entry.done or entry.generation > start_generation
                    )
        except TimeoutError:
            return

    async def _run_loop(self, capture_id: uuid.UUID, entry: _RunnerEntry) -> None:
        transient_failures = 0
        try:
            while not self._stopping:
                entry.wake_event.clear()
                try:
                    outcome = await join_capture(
                        self.engine,
                        self.session_factory,
                        self.storage,
                        capture_id,
                        undecodable_max_attempts=self.undecodable_max_attempts,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("join_capture failed for %s: %s", capture_id, exc)
                    try:
                        await _record_join_error(self.session_factory, capture_id, str(exc))
                    except Exception:
                        pass
                    outcome = JoinOutcome("retry", error=str(exc))

                if outcome.status in ("done", "already_done", "not_found"):
                    break

                if outcome.status == "undecodable_retry":
                    delay = self.undecodable_backoff_s
                elif outcome.status == "locked":
                    delay = self.locked_retry_s
                else:
                    transient_failures += 1
                    delay = min(
                        self.max_backoff_s,
                        self.base_backoff_s * (2 ** min(transient_failures - 1, 10)),
                    )
                    async with entry.cond:
                        entry.generation += 1
                        entry.cond.notify_all()

                try:
                    await asyncio.wait_for(entry.wake_event.wait(), timeout=delay)
                except TimeoutError:
                    pass
        finally:
            async with entry.cond:
                entry.done = True
                entry.generation += 1
                entry.cond.notify_all()
            if self._entries.get(capture_id) is entry:
                del self._entries[capture_id]
