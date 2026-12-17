"""Outbox/transcription job intake and DBOS worker lifecycle."""

from __future__ import annotations

import asyncio
import logging
import os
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

    def launch_dbos(self, *, register_queues: bool = True) -> None:
        if self._launched:
            return
        set_runtime_settings(self.settings)
        ensure_director_tables(self.settings.database_url)
        DBOS(
            config={
                "name": "studio_director",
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
                kind = conn.execute(
                    text("SELECT kind FROM capture WHERE id = :cid"), {"cid": cid}
                ).scalar_one_or_none()
                wfid = f"review-{cid}" if kind == "review" else f"transcribe-{cid}"
                with SetWorkflowID(wfid):
                    run_q.enqueue(capture_workflow, str(cid), str(mid), outbox_id)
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
                # Malformed rows never reach here (the claim SQL filters them);
                # a workflow id derived from the revision gives exactly-once.
                wfid = production_intake.production_workflow_id(jtype, target_id, run_id, payload)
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
