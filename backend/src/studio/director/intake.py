"""Outbox/transcription job intake and DBOS worker lifecycle."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import socket
import uuid
from typing import Any

import psycopg
from dbos import DBOS, SetWorkflowID
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from studio.config import Settings
from studio.core.jobs import OutboxJobLauncher
from studio.director import production_intake
from studio.director.config import DEFAULT_DBOS_SCHEMA, sync_dsn
from studio.director.db import (
    append_event_sync,
    det_uuid,
    ensure_director_tables,
    get_sync_engine,
    utcnow,
)
from studio.director.explore_steps import RUN_QUEUE_NAME, set_runtime_settings
from studio.director.review.workflow import capture_workflow
from studio.director.workflows import (
    card_answered_workflow,
    register_director_queues,
    register_director_queues_async,
    triage_message_workflow,
)
from studio.director.workflows_explore import (
    explore_project_workflow,
    retry_task_workflow,
    stop_task_workflow,
)

logger = logging.getLogger("studio.director.intake")

#: DBOS application name of this worker. It scopes the system-table rows the
#: foreign-executor recovery below looks at, so it must match the DBOS config.
APP_NAME = "studio_director"

_SCHEMA_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

JOBS_NOTIFY_CHANNEL = "studio_jobs"
HANDLED_JOB_TYPES = (
    "start_transcription",
    "start_explore",
    "stop_task",
    "retry_task",
    "card_answered",
    "start_produce",
    "start_revise",
    "retry_revision",
    "stop_revision",
)


class DirectorJobLauncher(OutboxJobLauncher):
    """OutboxJobLauncher that also notifies listening director workers via pg_notify."""

    async def _record(
        self,
        session: AsyncSession,
        job_type: str,
        target_id: uuid.UUID,
        run_id: uuid.UUID | None,
        payload: dict,
    ) -> uuid.UUID:
        row_id = await super()._record(session, job_type, target_id, run_id, payload)
        await session.execute(
            text("SELECT pg_notify(:ch, :payload)"),
            {"ch": JOBS_NOTIFY_CHANNEL, "payload": str(row_id)},
        )
        return row_id


def _default_executor_id() -> str:
    env_id = os.environ.get("STUDIO_EXECUTOR_ID", "").strip()
    if env_id:
        return env_id
    return f"director-{socket.gethostname()}"


def recover_other_executors_enabled() -> bool:
    """Whether a starting director reclaims the pending work of dead executors.

    Default true: the director runs as a single replica, and a restarted
    container (new hostname, new Kubernetes pod) must continue the workflows
    of the executor that died with it - DBOS startup recovery only continues
    *this* process's executor id. Set ``STUDIO_RECOVER_OTHER_EXECUTORS`` to 0
    only when several directors share one database and must never take over
    each other's work (then a restarted director with a new executor id
    strands its old pending work, which is why a fixed ``STUDIO_EXECUTOR_ID``
    is the deployment default anyway).
    """
    raw = os.environ.get("STUDIO_RECOVER_OTHER_EXECUTORS", "").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _advisory_key(*parts: str) -> int:
    """Positive int64 advisory-lock key of *parts* (stable across processes)."""
    digest = hashlib.sha256(":".join(parts).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") & 0x7FFF_FFFF_FFFF_FFFF


def _executor_liveness_lock_key(executor_id: str) -> int:
    return _advisory_key("studio-executor-liveness", executor_id)


def _retry_claim_lock_key(revision_id: str) -> int:
    return _advisory_key("studio-retry-claim", str(revision_id))


def _ensure_owner_message_for_capture(
    conn: Any,
    *,
    capture_id: uuid.UUID,
) -> uuid.UUID:
    """Create at most one owner Message (with spoken length) for *capture_id*."""
    msg_id = det_uuid(f"owner_msg:{capture_id}")
    cap = (
        conn.execute(
            text("SELECT saved_through_ms FROM capture WHERE id = :cid"),
            {"cid": capture_id},
        )
        .mappings()
        .first()
    )
    spoken_ms = int(cap["saved_through_ms"]) if cap and cap["saved_through_ms"] else 0
    if spoken_ms <= 0:
        total_dur = conn.execute(
            text("SELECT COALESCE(SUM(duration_ms), 0) FROM capture_chunk WHERE capture_id = :cid"),
            {"cid": capture_id},
        ).scalar_one()
        spoken_ms = int(total_dur or 0)

    inserted = conn.execute(
        text(
            """
            INSERT INTO message (
                id, role, project_id, text, capture_id, spoken_ms,
                transcription_state, transcription_progress, created_at
            )
            VALUES (
                :id, 'owner', NULL, '', :cid, :spoken_ms,
                'pending', 0.0, :now
            )
            ON CONFLICT (id) DO NOTHING
            RETURNING id
            """
        ),
        {
            "id": msg_id,
            "cid": capture_id,
            "spoken_ms": spoken_ms,
            "now": utcnow(),
        },
    ).scalar_one_or_none()
    if inserted is not None:
        append_event_sync(conn, "message.created", None, msg_id)
    return msg_id


class DirectorWorker:
    """DBOS-backed worker polling/listening for transcription_job and job_outbox."""

    def __init__(
        self,
        settings: Settings,
        *,
        executor_id: str | None = None,
        dbos_schema: str = DEFAULT_DBOS_SCHEMA,
        poll_interval_s: float = 0.25,
    ) -> None:
        self.settings = settings
        self.executor_id = executor_id or _default_executor_id()
        self.dbos_schema = dbos_schema
        self.poll_interval_s = poll_interval_s
        self._task: asyncio.Task[None] | None = None
        self._handoff_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._launched = False
        #: Dedicated connection holding this executor's liveness lock (None
        #: when another live process already holds the same executor id).
        self._liveness_conn: Any | None = None

    def launch_dbos(self, *, register_queues: bool = True) -> None:
        if self._launched:
            return
        set_runtime_settings(self.settings)
        ensure_director_tables(self.settings.database_url)
        production_intake.set_dbos_schema(self.dbos_schema)
        DBOS(
            config={
                "name": APP_NAME,
                "system_database_url": sync_dsn(self.settings.database_url),
                "dbos_system_schema": self.dbos_schema,
                "executor_id": self.executor_id,
                "log_level": "ERROR",
                "console_log_level": "ERROR",
                "use_listen_notify": True,
                "notification_listener_polling_interval_sec": 0.05,
                "notification_coalesce_sec": 0.01,
                "scheduler_polling_interval_sec": 0.2,
            }
        )
        DBOS.launch()
        if register_queues:
            register_director_queues()
            production_intake.register_production_queues()
        self._launched = True

    async def start(self) -> None:
        if not self._launched:
            self.launch_dbos(register_queues=False)
            await register_director_queues_async()
            await production_intake.register_production_queues_async()
        self._stop_event.clear()
        # Advertise this executor's liveness before any job can be claimed,
        # then reclaim the pending work of executors that are no longer alive
        # (a restarted container/pod gets a new executor id; DBOS startup
        # recovery would not continue the old one's work).
        await asyncio.to_thread(self._acquire_executor_liveness)
        await asyncio.to_thread(self._recover_foreign_executors)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._intake_loop(), name="director-intake")
        if self._handoff_task is None or self._handoff_task.done():
            self._handoff_task = asyncio.create_task(
                production_intake.run_research_handoff_loop(self.settings, self._stop_event),
                name="production-handoff",
            )

    async def stop(self, *, destroy_dbos: bool = False) -> None:
        self._stop_event.set()
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._task = None
        if self._handoff_task is not None and not self._handoff_task.done():
            self._handoff_task.cancel()
            await asyncio.gather(self._handoff_task, return_exceptions=True)
        self._handoff_task = None
        if destroy_dbos and self._launched:
            DBOS.destroy(destroy_registry=False)
            self._launched = False
        # Last: while shutting down this executor may still finish in-flight
        # workflows, so it keeps advertising liveness until it is fully stopped.
        self._release_executor_liveness()

    # --- executor liveness and foreign-executor recovery --------------------

    def _acquire_executor_liveness(self) -> None:
        """Hold a session-level advisory lock for this executor id.

        The lock is the liveness signal the foreign-executor recovery uses:
        it dies with the process (a killed worker's connection is gone), so an
        executor whose lock a newcomer can still take is dead. If another live
        process already holds the same executor id, continue without one -
        two directors must not share an executor id anyway.
        """
        if self._liveness_conn is not None:
            return
        dsn = sync_dsn(self.settings.database_url)
        key = _executor_liveness_lock_key(self.executor_id)
        conn = psycopg.connect(dsn, autocommit=True)
        try:
            row = conn.execute("SELECT pg_try_advisory_lock(%s)", (key,)).fetchone()
            held = bool(row and row[0])
        except psycopg.Error:
            conn.close()
            raise
        if not held:
            conn.close()
            logger.warning(
                "another live process already holds executor id %r; this worker "
                "cannot advertise its liveness (directors must not share an "
                "executor id)",
                self.executor_id,
            )
            return
        self._liveness_conn = conn

    def _release_executor_liveness(self) -> None:
        conn, self._liveness_conn = self._liveness_conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - shutting down anyway
                pass

    def _foreign_pending_executors(self) -> list[str]:
        """Executor ids with PENDING workflows that are not this worker's.

        ENQUEUED workflows need nothing here: any live worker's queue thread
        dispatches them (the dequeue has no executor filter). Only PENDING
        rows - a workflow a dead executor had dequeued - would strand.
        """
        if not _SCHEMA_NAME_RE.match(self.dbos_schema):
            return []
        eng = get_sync_engine(self.settings.database_url)
        with eng.connect() as conn:
            rows = conn.execute(
                text(
                    f"SELECT DISTINCT executor_id FROM {self.dbos_schema}.workflow_status "
                    "WHERE status = 'PENDING' AND executor_id IS NOT NULL "
                    "AND executor_id <> :self "
                    "AND (application_name = :app OR application_name IS NULL)"
                ),
                {"self": self.executor_id, "app": APP_NAME},
            ).scalars()
            return [str(row) for row in rows]

    def _executor_looks_dead(self, executor_id: str) -> bool:
        """True when no live process holds the executor's liveness lock.

        Taking the lock and closing the connection both release it, so this
        never leaves a lock held. A network-partitioned executor whose lock
        connection dies while its process lives can look dead here; the
        re-enqueue below is atomic and idempotent, but that window is the
        accepted trade-off of a liveness signal built on connections (the
        render gate uses the same one).
        """
        dsn = sync_dsn(self.settings.database_url)
        conn = psycopg.connect(dsn, autocommit=True)
        try:
            row = conn.execute(
                "SELECT pg_try_advisory_lock(%s)", (_executor_liveness_lock_key(executor_id),)
            ).fetchone()
            held = bool(row and row[0])
        finally:
            conn.close()
        return held

    def _recover_foreign_executors(self) -> None:
        """Re-enqueue the PENDING workflows of executors that are no longer alive.

        Uses the DBOS recovery API (``DBOS.recover_workflows`` ->
        ``recover_executor_workflows`` in dbos/_recovery.py): each pending
        workflow is atomically moved back to its queue, admitting exactly one
        runner, so concurrent or repeated recoveries never double-run a
        workflow. Never raises: recovery must not stop a worker startup.
        """
        if not recover_other_executors_enabled():
            return
        try:
            foreign = self._foreign_pending_executors()
        except Exception as exc:  # noqa: BLE001
            logger.warning("foreign-executor discovery failed: %s", exc)
            return
        for executor_id in foreign:
            if not self._executor_looks_dead(executor_id):
                logger.info(
                    "executor %s still holds its liveness lock; leaving its work alone",
                    executor_id,
                )
                continue
            try:
                handles = DBOS.recover_workflows([executor_id])
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "recovering workflows of dead executor %s failed: %s", executor_id, exc
                )
                continue
            if handles:
                logger.info(
                    "recovered %d workflow(s) of dead executor %s: %s",
                    len(handles),
                    executor_id,
                    ", ".join(sorted(h.workflow_id for h in handles)),
                )

    async def drain_once(self) -> int:
        """Process all currently pending transcription_job and handled job_outbox rows."""
        count = 0
        while await self._claim_one_transcription_job():
            count += 1
        while await self._claim_one_outbox_job():
            count += 1
        return count

    async def _claim_one_transcription_job(self) -> bool:
        run_q = await DBOS.retrieve_queue_async(RUN_QUEUE_NAME)
        if run_q is None:
            raise RuntimeError("director_runs queue not registered")
        return await asyncio.to_thread(self._claim_one_transcription_job_sync, run_q)

    def _claim_one_transcription_job_sync(self, run_q: Any) -> bool:
        eng = get_sync_engine(self.settings.database_url)
        with eng.begin() as conn:
            job = (
                conn.execute(
                    text(
                        """
                        SELECT id, capture_id
                        FROM transcription_job
                        WHERE state = 'pending'
                        ORDER BY created_at ASC
                        FOR UPDATE SKIP LOCKED
                        LIMIT 1
                        """
                    )
                )
                .mappings()
                .first()
            )
            if job is None:
                return False
            cid = uuid.UUID(str(job["capture_id"]))
            msg_id = _ensure_owner_message_for_capture(conn, capture_id=cid)
            kind = conn.execute(
                text("SELECT kind FROM capture WHERE id = :cid"), {"cid": cid}
            ).scalar_one_or_none()
            wfid = f"review-{cid}" if kind == "review" else f"transcribe-{cid}"
            with SetWorkflowID(wfid):
                run_q.enqueue(
                    capture_workflow,
                    str(cid),
                    str(msg_id),
                    None,
                )
            conn.execute(
                text("UPDATE transcription_job SET state = 'running' WHERE id = :id"),
                {"id": job["id"]},
            )
        return True

    async def _claim_one_outbox_job(self) -> bool:
        run_q = await DBOS.retrieve_queue_async(RUN_QUEUE_NAME)
        if run_q is None:
            raise RuntimeError("director_runs queue not registered")
        return await asyncio.to_thread(self._claim_one_outbox_job_sync, run_q)

    def _claim_one_outbox_job_sync(self, run_q: Any) -> bool:
        eng = get_sync_engine(self.settings.database_url)
        with eng.begin() as conn:
            row = (
                conn.execute(
                    text(
                        """
                        SELECT id, job_type, target_id, run_id, payload
                        FROM job_outbox
                        WHERE state = 'pending'
                          AND job_type IN (
                              'start_transcription',
                              'start_explore',
                              'stop_task',
                              'retry_task',
                              'card_answered',
                              'start_produce',
                              'start_revise',
                              'retry_revision',
                              'stop_revision'
                          )
                          AND (
                              job_type NOT IN (
                                  'start_produce', 'start_revise', 'retry_revision'
                              )
                              OR (
                                  job_type IN ('start_revise', 'retry_revision')
                                  AND payload ->> 'revision_id' IS NOT NULL
                              )
                              OR (
                                  job_type = 'start_produce'
                                  AND payload ->> 'revision_id' IS NOT NULL
                                  AND payload ->> 'candidate_id' IS NOT NULL
                              )
                          )
                          AND NOT (
                              job_type IN (
                                  'start_produce', 'start_revise', 'retry_revision'
                              )
                              AND EXISTS (
                                  SELECT 1 FROM job_outbox s
                                  WHERE s.job_type = 'stop_revision'
                                    AND s.state IN ('pending', 'dispatched')
                                    AND s.target_id = job_outbox.target_id
                              )
                          )
                        ORDER BY created_at ASC
                        FOR UPDATE SKIP LOCKED
                        LIMIT 1
                        """
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                return False

            outbox_id = str(row["id"])
            jtype = str(row["job_type"])
            target_id = uuid.UUID(str(row["target_id"]))
            run_id = uuid.UUID(str(row["run_id"])) if row["run_id"] else None
            payload = dict(row["payload"] or {})

            if jtype == "start_transcription":
                cid = uuid.UUID(str(payload.get("capture_id") or target_id))
                mid = (
                    uuid.UUID(str(payload["message_id"]))
                    if payload.get("message_id")
                    else _ensure_owner_message_for_capture(conn, capture_id=cid)
                )
                # Every transcription Retry press writes its own outbox row,
                # so the workflow id carries the row id: a retry becomes a new
                # workflow instead of DBOS handing back the stored result of
                # the first (failed) attempt under review-{cid}/transcribe-{cid},
                # which would leave the note failed forever. The row id is
                # stable across worker restarts, like the retry-task ids below.
                wfid = f"retry-{cid}-{uuid.UUID(outbox_id).hex[:12]}"
                with SetWorkflowID(wfid):
                    run_q.enqueue(capture_workflow, str(cid), str(mid), outbox_id)
                conn.execute(
                    text("UPDATE transcription_job SET state = 'running' WHERE capture_id = :cid"),
                    {"cid": cid},
                )
            elif jtype == "start_explore":
                run_row = (
                    conn.execute(
                        text("SELECT id, kind, project_id, note FROM run WHERE id = :rid"),
                        {"rid": run_id},
                    )
                    .mappings()
                    .first()
                    if run_id is not None
                    else None
                )
                run_kind = str(run_row["kind"]) if run_row else "explore"
                note = str(payload.get("note") or (run_row["note"] if run_row else "") or "")
                proj_id = payload.get("project_id") or (
                    str(run_row["project_id"]) if run_row and run_row["project_id"] else None
                )
                if run_kind == "triage":
                    msg_row = (
                        conn.execute(
                            text(
                                """
                                SELECT id FROM message
                                WHERE role = 'owner' AND text = :note
                                ORDER BY created_at DESC LIMIT 1
                                """
                            ),
                            {"note": note},
                        )
                        .mappings()
                        .first()
                    )
                    if msg_row is not None and run_id is not None:
                        with SetWorkflowID(f"triage-{run_id}"):
                            run_q.enqueue(
                                triage_message_workflow,
                                str(msg_row["id"]),
                                str(run_id),
                                outbox_id,
                            )
                elif proj_id is not None and run_id is not None:
                    with SetWorkflowID(f"explore-{run_id}"):
                        run_q.enqueue(
                            explore_project_workflow,
                            str(proj_id),
                            str(run_id),
                            note,
                            outbox_id,
                        )
            elif jtype == "stop_task":
                with SetWorkflowID(f"stop-task-{target_id}-{uuid.UUID(outbox_id).hex[:8]}"):
                    run_q.enqueue(stop_task_workflow, str(target_id), outbox_id)
            elif jtype == "stop_revision":
                # The API process does not run workflows: the stop lands as a
                # durable job here, and the worker cancels the production
                # workflow (it survives a worker restart before the cancel).
                with SetWorkflowID(f"stop-revision-{target_id}-{uuid.UUID(outbox_id).hex[:8]}"):
                    run_q.enqueue(
                        production_intake.stop_revision_workflow, str(target_id), outbox_id
                    )
            elif jtype == "retry_task":
                with SetWorkflowID(f"retry-task-{target_id}-{uuid.UUID(outbox_id).hex[:8]}"):
                    run_q.enqueue(retry_task_workflow, str(target_id), outbox_id)
            elif jtype == "card_answered":
                with SetWorkflowID(f"card-answered-{target_id}-{uuid.UUID(outbox_id).hex[:8]}"):
                    run_q.enqueue(card_answered_workflow, str(target_id), outbox_id)
            elif jtype in production_intake.PRODUCTION_JOB_TYPES:
                # Malformed rows never reach here (the claim SQL filters them).
                # Produce/revise ids derive from the revision and give exactly-
                # once; a retry id carries this row's id, so a second Retry
                # press is a new workflow. A second retry row claiming while
                # the first retry workflow is still active (a concurrent
                # double-click the API state guard can race) is failed instead
                # of started: one active retry workflow per revision.
                revision_id = str(payload.get("revision_id") or target_id)
                if jtype == "retry_revision" and self._duplicate_retry_row(conn, revision_id):
                    conn.execute(
                        text("UPDATE job_outbox SET state = 'failed' WHERE id = :id"),
                        {"id": row["id"]},
                    )
                    return True
                wfid = production_intake.production_workflow_id(
                    jtype, target_id, run_id, payload, outbox_id
                )
                prod_q = production_intake.retrieve_produce_queue()
                with SetWorkflowID(wfid):
                    production_intake.enqueue_production_job(
                        prod_q, jtype, target_id, run_id, payload, outbox_id
                    )

            conn.execute(
                text("UPDATE job_outbox SET state = 'dispatched' WHERE id = :id"),
                {"id": row["id"]},
            )
        return True

    def _duplicate_retry_row(self, conn: Any, revision_id: str) -> bool:
        """True when another retry workflow of this revision is still active.

        Every Retry press has its own workflow id now, so two retry rows
        claimed close together (a concurrent double-click the API state guard
        can race) would start two pipelines for one revision. A transaction-
        scoped advisory lock on the revision serialises the check and the
        enqueue per revision: the loser sees the winner's ENQUEUED/PENDING
        workflow and is failed instead of started. A retry workflow that
        finished or was cancelled (e.g. by a stop) does not block a new one.
        """
        if not _SCHEMA_NAME_RE.match(self.dbos_schema):
            return False
        conn.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": _retry_claim_lock_key(revision_id)},
        )
        base = f"retry-{revision_id}"
        statuses = conn.execute(
            text(
                f"SELECT status FROM {self.dbos_schema}.workflow_status "
                "WHERE workflow_uuid = :base OR workflow_uuid LIKE :pattern"
            ),
            {"base": base, "pattern": base + "-%"},
        ).scalars()
        return any(status in ("PENDING", "ENQUEUED", "DELAYED") for status in statuses)

    async def _intake_loop(self) -> None:
        dsn = sync_dsn(self.settings.database_url)
        conn: psycopg.AsyncConnection | None = None
        try:
            conn = await psycopg.AsyncConnection.connect(dsn, autocommit=True)
            await conn.execute(f"LISTEN {JOBS_NOTIFY_CHANNEL}")
            while not self._stop_event.is_set():
                try:
                    await self.drain_once()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.warning("director intake error: %s", exc)
                try:
                    async for _ in conn.notifies(timeout=self.poll_interval_s, stop_after=1):
                        break
                except asyncio.CancelledError:
                    raise
                except Exception:
                    await asyncio.sleep(self.poll_interval_s)
        finally:
            if conn is not None:
                try:
                    await conn.close()
                except Exception:
                    pass
