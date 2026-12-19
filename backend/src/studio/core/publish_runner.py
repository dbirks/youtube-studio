"""Durable publish runner: claims queued uploads and runs them to completion.

Pattern follows ``capture.runner.FinalizeRunner`` and
``core.services.narration.NarrationCheckRunner``: the durable queue is the
database (``publish_operation`` rows with an ``intent_digest``), so a server
restart during an upload loses nothing. At startup and every poll the runner
claims queued rows and rows whose lease expired mid-run, and continues them
with ``PublishOperation.run()`` (which resumes from the saved state document
and never makes a second video) or ``PublishOperation.resume()`` when the
owner asked to resume a halted operation (``resume_requested``, migration
0006).

Absolute rule: the client is built without ``allow_live``, so it refuses
every host but loopback. With no upload address configured (``Settings
.youtube_base_url``, environment ``STUDIO_YOUTUBE_BASE_URL``) approving is
refused with a plain sentence, and the runner fails such a row with the
same sentence instead of contacting anyone. Progress and state reach the
page through ``publish.updated`` events.

Wiring note for ``app.py`` (owned by another slice): construct one runner per
process and start/stop it in the lifespan, exactly like ``finalize_runner``::

    from studio.core.publish_runner import PublishRunner
    app.state.publish_runner = PublishRunner(
        app.state.engine, app.state.session_factory, settings,
        youtube_base_url=settings.youtube_base_url,
    )
    # lifespan: await app.state.publish_runner.start() / .stop()
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from studio.config import Settings
from studio.core import events
from studio.core.media import resolve_artifact_path
from studio.core.models import Artifact, Revision
from studio.core.services.publish_page import (
    intent_from_dict,
    operation_id_for,
)
from studio.publish import (
    TERMINAL_STATES,
    Approval,
    PublishOperation,
    YouTubeClient,
)
from studio.publish import errors as publish_errors
from studio.publish.pg_store import PostgresOperationStore

logger = logging.getLogger(__name__)

#: Chunk size the fake YouTube (and YouTube) require for non-final chunks.
DEFAULT_CHUNK_SIZE = 256 * 1024

#: Watch URL for a YouTube video id (same shape as the publisher's claims).
_WATCH = "https://www.youtube.com/watch?v={video_id}"

#: The one sentence shown when no upload address is configured.
SWITCHED_OFF = (
    "Uploads to the real YouTube are switched off in this version of the "
    "studio. The MP4 and captions can be downloaded instead."
)

#: A claim protects the row for this long (seconds): a PUT in this window
#: cannot mark the row failed, and a crash between claim and lease is picked
#: up again only after the window passes.
CLAIM_GUARD_S = 60

#: Growing pause before the next try of a mid-run failure (seconds), and the
#: most retries a failure is given before the row stops with
#: ``needs_attention``.
RETRY_PAUSES_S = (5, 30, 120, 600)
MAX_RETRIES = 6

#: Claim: queued rows (never started), rows whose lease expired mid-run
#: (continue them), and rows the owner asked to resume. The claim sets
#: ``not_before`` to now + 60 s in the same UPDATE: until then no other
#: claim takes the row, so a PUT cannot sneak between the claim and the
#: run, and a crash between claim and lease is picked up after the window.
#: The lease itself is taken by PublishOperation's own compare-and-set, so
#: two runners that pick the same row cannot both work on it.
_CLAIM_SQL = text(
    """
    UPDATE publish_operation
    SET updated_at = now(),
        not_before = now() + make_interval(secs => :guard_s)
    WHERE id = (
        SELECT id FROM publish_operation
        WHERE intent_digest IS NOT NULL
          AND (not_before IS NULL OR not_before <= clock_timestamp())
          AND (lease_holder IS NULL
               OR lease_expires_at <= extract(epoch from clock_timestamp()))
          AND (
            resume_requested
            OR (state = 'requested' AND state_doc -> 'state' IS NULL)
            OR (state_doc -> 'state' IS NOT NULL
                AND state_doc ->> 'state' NOT IN ('complete', 'failed',
                                                  'needs_attention'))
          )
        ORDER BY created_at
        FOR UPDATE SKIP LOCKED
        LIMIT 1
    )
    RETURNING id, revision_id, project_id, intent, intent_digest,
              resume_requested, approval_id
    """
)

#: Signature watched for publish.updated events while an upload runs.
_WATCH_COLUMNS = (
    "state_doc ->> 'state' AS state, "
    "state_doc ->> 'pending_step' AS pending_step, "
    "state_doc ->> 'video_id' AS video_id, "
    "state_doc ->> 'error' AS error, "
    "state_doc -> 'received_bytes' AS received_bytes"
)


def _plain_error(exc: BaseException) -> str:
    """A message safe to show David: plain words, no internals."""
    if isinstance(exc, publish_errors.PublishError):
        return str(exc)[:500]
    if isinstance(exc, ValueError):
        return str(exc)[:500]
    return f"the upload stopped unexpectedly ({type(exc).__name__})"


def _sent_suffix(doc: dict) -> str:
    """What David must check when bytes of the video may already be sent."""
    if doc.get("video_id"):
        return (
            " A video may already be on your channel: "
            f"{_WATCH.format(video_id=doc['video_id'])}. "
            "Check it before approving again."
        )
    if doc.get("all_bytes_sent") or (doc.get("received_bytes") or 0) > 0:
        return " Some of the video was already sent; check your channel before approving again."
    return ""


class PublishRunner:
    """Background runner for approved uploads, with startup recovery.

    ``drain_once`` is test-visible: in-process tests claim and run rows
    manually instead of waiting for the poll loop.
    """

    def __init__(
        self,
        engine,
        session_factory,
        settings: Settings,
        *,
        youtube_base_url: str = "",
        sleep=None,
        lease_ttl_s: float = 30.0,
        poll_interval_s: float = 0.25,
        event_interval_s: float = 0.5,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        max_polls: int = 200,
    ) -> None:
        self.engine = engine
        self.session_factory = session_factory
        self.settings = settings
        self.youtube_base_url = youtube_base_url
        self._sleep = sleep
        self.lease_ttl_s = lease_ttl_s
        self.poll_interval_s = poll_interval_s
        self.event_interval_s = event_interval_s
        self.chunk_size = chunk_size
        self.max_polls = max_polls
        self._task: asyncio.Task[None] | None = None
        self._stopping = False

    async def start(self) -> None:
        """Recover nothing by hand: the claim query picks up queued rows and
        rows whose lease expired mid-run, so a restart continues them."""
        self._stopping = False
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="publish-runner")

    async def stop(self) -> None:
        self._stopping = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._task = None

    async def _loop(self) -> None:
        while not self._stopping:
            try:
                ran = await self.drain_once(limit=1)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the loop must survive
                logger.warning("publish runner loop error: %s", exc)
                ran = 0
            if ran == 0:
                await asyncio.sleep(self.poll_interval_s)

    async def drain_once(self, limit: int = 1) -> int:
        """Claim and run queued operations; returns how many ran."""
        count = 0
        while count < limit:
            row = await self._claim_one()
            if row is None:
                break
            await self._run_claimed(row)
            count += 1
        return count

    async def _claim_one(self) -> dict[str, Any] | None:
        async with self.session_factory() as session:
            async with session.begin():
                result = await session.execute(_CLAIM_SQL, {"guard_s": CLAIM_GUARD_S})
                row = result.mappings().first()
        return dict(row) if row is not None else None

    # --- running one claimed operation --------------------------------------

    async def _run_claimed(self, row: dict[str, Any]) -> None:
        op_row_id = row["id"]
        revision_id: uuid.UUID = row["revision_id"]
        project_id: uuid.UUID = row["project_id"]
        digest = row["intent_digest"]
        watcher: asyncio.Task[None] | None = None
        store: PostgresOperationStore | None = None
        client: YouTubeClient | None = None
        try:
            intent = intent_from_dict(dict(row["intent"]))
            token = await self._channel_token()
            if not token:
                await self._fail_row(
                    op_row_id,
                    revision_id,
                    project_id,
                    "the YouTube token is missing from the channel settings. "
                    "Open Settings, then Channel, set the token, and approve "
                    "again",
                )
                return
            render_path, captions_path = await self._media_paths(revision_id)
            if render_path is None or not render_path.is_file():
                await self._fail_row(
                    op_row_id,
                    revision_id,
                    project_id,
                    "the video file is missing from studio storage. Finish "
                    "the video again, then approve",
                )
                return
            if not self.youtube_base_url:
                await self._fail_row(
                    op_row_id,
                    revision_id,
                    project_id,
                    SWITCHED_OFF,
                )
                return
            # No allow_live: the client refuses every non-loopback host.
            client = YouTubeClient(self.youtube_base_url, lambda: token)
            store = PostgresOperationStore(
                self.settings.database_url,
                project_id=project_id,
                revision_id=revision_id,
            )
            # Right before the run, in one transaction that locks the
            # operation row and the approval row: the approval with this
            # digest must still be active. A PUT that committed between the
            # claim and here cleared the approval, and the upload must not
            # start with fields the owner no longer approved. A PUT that
            # lands after this check finds the upload already started; the
            # page says so plainly.
            approved_at = await self._recheck_approval(
                op_row_id, revision_id, project_id, digest, row["approval_id"]
            )
            if approved_at is None:
                return
            operation = PublishOperation(
                operation_id=operation_id_for(revision_id, digest),
                intent=intent,
                approval=Approval(intent_digest=digest, approved_at=approved_at),
                render_path=render_path,
                captions_path=captions_path,
                client=client,
                store=store,
                chunk_size=self.chunk_size,
                sleep=self._sleep if self._sleep is not None else time.sleep,
                lease_ttl_s=self.lease_ttl_s,
                poll_interval_s=5.0,
                max_polls=self.max_polls,
            )
            watcher = asyncio.create_task(
                self._watch_progress(op_row_id, revision_id, project_id),
                name=f"publish-watch-{revision_id}",
            )
            try:
                if row["resume_requested"]:
                    await asyncio.to_thread(operation.resume)
                else:
                    await asyncio.to_thread(operation.run)
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
        except publish_errors.OperationBusy:
            # Another live runner owns the lease; try again later.
            return
        except Exception as exc:  # noqa: BLE001 - record, do not crash the loop
            logger.warning("publish operation %s failed: %s", revision_id, exc)
            await self._fail_row(op_row_id, revision_id, project_id, _plain_error(exc))
            return
        finally:
            if store is not None:
                store.close()
            if client is not None:
                client.close()
            await self._clear_resume_flag(op_row_id)
        await self._append_event(revision_id, project_id)

    async def _recheck_approval(
        self,
        op_row_id: uuid.UUID,
        revision_id: uuid.UUID,
        project_id: uuid.UUID,
        digest: str,
        approval_id: uuid.UUID | None,
    ) -> datetime | None:
        """The stored approval must still be active right before run().

        One transaction, in the same lock order as a PUT (approval row
        first, then the operation row): it locks the approval row, so a PUT
        either committed before this check (the approval is gone and the
        upload is refused here) or after it (the upload has started, and the
        page says the upload had already begun with the earlier text). On
        refusal the row is failed for good — nothing was sent, and a new
        approval of the new fields queues a fresh start.

        Returns the approval's stored time (the operation runs under the
        approval the owner gave, not under "now"), or None when the upload
        was refused (already recorded and announced).
        """
        async with self.session_factory() as session:
            async with session.begin():
                approval_row = None
                if approval_id is not None:
                    approval_row = (
                        await session.execute(
                            text(
                                "SELECT approved_at FROM approval "
                                "WHERE id = :aid AND state = 'active' "
                                "AND intent_digest = :digest "
                                "FOR SHARE"
                            ),
                            {"aid": approval_id, "digest": digest},
                        )
                    ).fetchone()
                row = (
                    await session.execute(
                        text("SELECT state_doc FROM publish_operation WHERE id = :id FOR UPDATE"),
                        {"id": op_row_id},
                    )
                ).fetchone()
        if approval_row is None:
            doc = row[0] if row is not None else None
            doc = doc if isinstance(doc, dict) else {}
            message = (
                "the publish fields changed before this upload started; "
                "nothing was uploaded. Approve the new fields to upload "
                "them." + _sent_suffix(doc)
            )
            await self._fail_row(op_row_id, revision_id, project_id, message, force=True)
            return None
        return approval_row[0] or datetime.now(UTC)

    async def _clear_resume_flag(self, op_row_id: uuid.UUID) -> None:
        async with self.session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        "UPDATE publish_operation "
                        "SET resume_requested = false, updated_at = now() "
                        "WHERE id = :id"
                    ),
                    {"id": op_row_id},
                )

    async def _channel_token(self) -> str | None:
        async with self.session_factory() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT secrets ->> 'youtube_oauth_token' AS token "
                        "FROM setting WHERE section = 'channel'"
                    )
                )
            ).fetchone()
        if row is None:
            return None
        token = row[0]
        return str(token) if isinstance(token, str) and token.strip() else None

    async def _media_paths(self, revision_id: uuid.UUID) -> tuple[Any, Any]:
        async with self.session_factory() as session:
            rev = await session.get(Revision, revision_id)
            if rev is None:
                return None, None
            render = (
                await session.get(Artifact, rev.video_artifact_id)
                if rev.video_artifact_id
                else None
            )
            captions_art = (
                await session.get(Artifact, rev.vtt_artifact_id) if rev.vtt_artifact_id else None
            ) or (await session.get(Artifact, rev.srt_artifact_id) if rev.srt_artifact_id else None)
        render_path = (
            resolve_artifact_path(self.settings.media_dir, render.path)
            if render is not None and render.path
            else None
        )
        captions_path = (
            resolve_artifact_path(self.settings.media_dir, captions_art.path)
            if captions_art is not None and captions_art.path
            else None
        )
        return render_path, captions_path

    async def _fail_row(
        self,
        op_row_id: uuid.UUID,
        revision_id: uuid.UUID,
        project_id: uuid.UUID,
        message: str,
        *,
        force: bool = False,
    ) -> None:
        """Record a failure, in one of three shapes.

        - The operation saved a final state itself: keep it, it is the
          truthful one.
        - No state document exists yet (or ``force``): nothing was sent, so
          the row stops for good and a new approval queues it again.
        - A state document that is not final (the run died mid-upload, the
          token or file went away in the middle): retry with a growing pause
          (``not_before``), at most :data:`MAX_RETRIES` times, then stop with
          ``needs_attention`` and a plain text. Without the pause the claim
          would take the row again four times a second, for ever.
        """
        async with self.session_factory() as session:
            async with session.begin():
                row = (
                    await session.execute(
                        text("SELECT state_doc, attempts FROM publish_operation WHERE id = :id"),
                        {"id": op_row_id},
                    )
                ).fetchone()
                doc = row[0] if row is not None else None
                attempts = row[1] if row is not None else 0
                doc = doc if isinstance(doc, dict) else {}
                doc_state = doc.get("state")
                if doc_state in TERMINAL_STATES:
                    return
                if doc_state is None or force:
                    if doc_state is not None:
                        # A run that had started is ended for good too, so
                        # the claim never takes the row again.
                        await session.execute(
                            text(
                                "UPDATE publish_operation "
                                "SET state = 'failed', error = :error, "
                                "state_doc = state_doc || jsonb_build_object("
                                "  'state', 'failed', 'error', CAST(:error AS text)), "
                                "lease_holder = NULL, lease_expires_at = NULL, "
                                "resume_requested = false, not_before = NULL, "
                                "updated_at = now() "
                                "WHERE id = :id"
                            ),
                            {"id": op_row_id, "error": message},
                        )
                    else:
                        await session.execute(
                            text(
                                "UPDATE publish_operation "
                                "SET state = 'failed', error = :error, "
                                "lease_holder = NULL, lease_expires_at = NULL, "
                                "resume_requested = false, not_before = NULL, "
                                "updated_at = now() "
                                "WHERE id = :id"
                            ),
                            {"id": op_row_id, "error": message},
                        )
                elif attempts < MAX_RETRIES:
                    pause = RETRY_PAUSES_S[min(attempts, len(RETRY_PAUSES_S) - 1)]
                    await session.execute(
                        text(
                            "UPDATE publish_operation "
                            "SET attempts = attempts + 1, "
                            "not_before = now() + make_interval(secs => :pause), "
                            "error = :error, lease_holder = NULL, "
                            "lease_expires_at = NULL, updated_at = now() "
                            "WHERE id = :id"
                        ),
                        {"id": op_row_id, "error": message, "pause": pause},
                    )
                else:
                    # Retries used up: needs_attention with a plain text and
                    # the link of the video if one exists.
                    full = message + _sent_suffix(doc)
                    await session.execute(
                        text(
                            "UPDATE publish_operation "
                            "SET state = 'unknown', error = :error, "
                            "state_doc = state_doc || jsonb_build_object("
                            "  'state', 'needs_attention', 'error', CAST(:error AS text)), "
                            "lease_holder = NULL, lease_expires_at = NULL, "
                            "resume_requested = false, not_before = NULL, "
                            "updated_at = now() "
                            "WHERE id = :id"
                        ),
                        {"id": op_row_id, "error": full},
                    )
        await self._append_event(revision_id, project_id)

    async def _append_event(self, revision_id: uuid.UUID, project_id: uuid.UUID) -> None:
        async with self.session_factory() as session:
            async with session.begin():
                await events.append(session, "publish.updated", project_id, revision_id)

    async def _watch_progress(
        self,
        op_row_id: uuid.UUID,
        revision_id: uuid.UUID,
        project_id: uuid.UUID,
    ) -> None:
        """Emit publish.updated whenever the operation's visible state moves,
        so the page refetches and shows progress while the upload runs."""
        last_core: tuple[Any, ...] | None = None
        last_signature: tuple[Any, ...] | None = None
        ticks = 0
        while True:
            await asyncio.sleep(self.event_interval_s)
            ticks += 1
            try:
                async with self.session_factory() as session:
                    row = (
                        (
                            await session.execute(
                                text(
                                    f"SELECT {_WATCH_COLUMNS} FROM publish_operation WHERE id = :id"
                                ),
                                {"id": op_row_id},
                            )
                        )
                        .mappings()
                        .first()
                    )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - watching must not break the run
                # drain_once() cancels this watcher, then gathers it. A
                # cancellation that interrupts the SELECT below can surface as
                # a SQLAlchemy cleanup error (PendingRollbackError) instead of
                # CancelledError. Swallowing it here would leave the watcher
                # looping forever while drain_once() waits on the gather, so a
                # pending cancellation must always win.
                task = asyncio.current_task()
                if task is not None and task.cancelling():
                    raise
                continue
            if row is None:
                continue
            core = (row["state"], row["pending_step"], row["video_id"], row["error"])
            terminal = core[0] in ("complete", "failed", "needs_attention")
            signature = core + (row["received_bytes"],)
            # Emit on any state move, plus a periodic heartbeat while the
            # upload runs, so the page refetches without an event per chunk.
            if core != last_core or (
                not terminal and signature != last_signature and ticks % 4 == 0
            ):
                last_core = core
                last_signature = signature
                await self._append_event(revision_id, project_id)
