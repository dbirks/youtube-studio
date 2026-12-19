"""Standalone DBOS worker process for offline creative workflow tests.

Claims pending job_outbox rows of the three creative job types and enqueues the
exported durable workflows on one queue with stable workflow ids. Restarting
with the same executor id and DBOS schema recovers killed workflows.
"""

from __future__ import annotations

import asyncio
import importlib
import os
import sys
import traceback
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dbos import DBOS, SetWorkflowID
from sqlalchemy import text

from studio.config import Settings
from studio.director.config import sync_dsn
from studio.director.db import ensure_director_tables, get_sync_engine
from studio.production.creative import retry_revision, start_produce, start_revise

QUEUE = "creative_runs"
JOB_TYPES = ("start_produce", "start_revise", "retry_revision")


def _load_setup() -> None:
    hook = os.environ.get("STUDIO_CREATIVE_TEST_SETUP", "").strip()
    if not hook:
        return
    mod_name, _, fn_name = hook.partition(":")
    mod = importlib.import_module(mod_name)
    fn = getattr(mod, fn_name or "setup")
    fn()


def _claim_one_sync(run_q: object, database_url: str) -> bool:
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        row = (
            conn.execute(
                text(
                    """
                    SELECT id, job_type, target_id, run_id, payload
                    FROM job_outbox
                    WHERE state = 'pending'
                      AND job_type IN ('start_produce', 'start_revise', 'retry_revision')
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
        payload = dict(row["payload"] or {})
        target = str(row["target_id"])
        run_id = str(row["run_id"]) if row["run_id"] else None
        with SetWorkflowID(f"creative-{jtype}-{outbox_id}"):
            if jtype == "start_produce":
                project_id = str(payload.get("project_id") or target)
                candidate_id = str(payload.get("candidate_id"))
                revision_id = str(payload.get("revision_id") or target)
                run_q.enqueue(  # type: ignore[attr-defined]
                    start_produce,
                    project_id,
                    candidate_id,
                    revision_id,
                    run_id,
                    outbox_id,
                )
            elif jtype == "start_revise":
                project_id = str(payload.get("project_id") or target)
                revision_id = str(payload.get("revision_id") or target)
                note = payload.get("note")
                run_q.enqueue(  # type: ignore[attr-defined]
                    start_revise,
                    project_id,
                    revision_id,
                    run_id,
                    note,
                    outbox_id,
                )
            else:
                revision_id = str(payload.get("revision_id") or target)
                run_q.enqueue(retry_revision, revision_id, outbox_id)  # type: ignore[attr-defined]
        conn.execute(
            text("UPDATE job_outbox SET state = 'dispatched' WHERE id = :id"),
            {"id": uuid.UUID(outbox_id)},
        )
    return True


async def _run() -> None:
    _load_setup()
    settings = Settings()
    database_url = settings.database_url
    ensure_director_tables(database_url)
    schema = os.environ.get("STUDIO_DBOS_SCHEMA", "dbos_creative_test")
    executor_id = os.environ.get("STUDIO_EXECUTOR_ID", "creative-worker")
    DBOS(
        config={
            "name": "studio_creative_test",
            "system_database_url": sync_dsn(database_url),
            "dbos_system_schema": schema,
            "executor_id": executor_id,
            "log_level": "ERROR",
            "console_log_level": "ERROR",
            # DBOS defaults the system-database engine to pool_size=20 per
            # process. Test workers run with global_concurrency=4, so 8 covers
            # the workflow steps plus the notification listener and scheduler
            # and keeps several workers of a loaded test host far under the
            # Postgres max_connections budget (docs: backend/README.md "Test").
            "sys_db_pool_size": 8,
        }
    )
    DBOS.launch()
    concurrency = int(os.environ.get("STUDIO_CREATIVE_CONCURRENCY", "4"))
    await DBOS.register_queue_async(
        QUEUE, global_concurrency=concurrency, polling_interval_sec=0.05
    )
    run_q = await DBOS.retrieve_queue_async(QUEUE)
    if run_q is None:
        raise RuntimeError("creative queue not registered")
    stop = False
    while not stop:
        try:
            while await asyncio.to_thread(_claim_one_sync, run_q, database_url):
                pass
        except Exception:  # noqa: BLE001 - keep polling; tests inspect DB/logs
            traceback.print_exc()
            await asyncio.sleep(0.2)
        await asyncio.sleep(0.05)


def main() -> None:
    asyncio.run(_run())


if __name__ == "__main__":
    main()
