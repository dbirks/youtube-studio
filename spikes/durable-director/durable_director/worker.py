"""Worker process: launch DBOS, start/recover the driver workflow, stay alive until terminal."""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any

from dbos import DBOS, SetWorkflowID

from . import db
from .config import DBOS_SCHEMA, QUEUE_CHILDREN, QUEUE_LIMITED, dbos_config


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def _driver(run_id: str, method: str, scenario: str) -> tuple[Any, str]:
    if method == "plain":
        from . import plain_path

        return plain_path.plain_director_run, f"{run_id}.director"
    from . import harness_path

    if scenario == "question":
        return harness_path.harness_question_run, f"{run_id}.director"
    return harness_path.harness_director_run, f"{run_id}.director"


def _dbos_status(workflow_id: str) -> tuple[str | None, str | None]:
    with db.db_conn() as conn:
        row = conn.execute(
            f"SELECT status, error FROM {DBOS_SCHEMA}.workflow_status WHERE workflow_uuid=%s",
            (workflow_id,),
        ).fetchone()
    return (row["status"], row["error"]) if row else (None, None)


def _register_queues() -> None:
    DBOS.register_queue(
        env("SPIKE_CHILDREN_QUEUE") or QUEUE_CHILDREN,
        global_concurrency=int(env("SPIKE_CHILDREN_CONCURRENCY", "3")),
        polling_interval_sec=0.05,
    )
    DBOS.register_queue(
        env("SPIKE_LIMITED_QUEUE") or QUEUE_LIMITED,
        global_concurrency=int(env("SPIKE_LIMITED_CONCURRENCY", "2")),
        polling_interval_sec=0.05,
    )


async def _amain(run_id: str, method: str, scenario: str, executor_id: str) -> None:
    workflow_fn, workflow_id = _driver(run_id, method, scenario)
    restart = env("SPIKE_RESTART", "0") == "1"
    if not restart:
        with SetWorkflowID(workflow_id):
            await DBOS.start_workflow_async(workflow_fn, run_id)
    deadline = time.time() + float(env("SPIKE_WORKER_TIMEOUT_S", "90"))
    while time.time() < deadline:
        run = db.get_run(run_id)
        dstatus, derror = _dbos_status(workflow_id)
        if run and run["status"] in ("completed", "refused", "failed"):
            if dstatus in ("SUCCESS", "ERROR", "CANCELLED", "MAX_RECOVERY_ATTEMPTS_EXCEEDED"):
                return
            await asyncio.sleep(0.03)
            continue
        if dstatus in ("ERROR", "CANCELLED", "MAX_RECOVERY_ATTEMPTS_EXCEEDED"):
            db.set_run_status(run_id, "failed", error=derror or f"DBOS status {dstatus}")
            return
        await asyncio.sleep(0.03)


def main() -> None:
    run_id = env("SPIKE_RUN_ID")
    method = env("SPIKE_METHOD", "harness_subagents")
    scenario = env("SPIKE_SCENARIO", "overlap")
    executor_id = env("SPIKE_EXECUTOR_ID") or f"{run_id}-worker"
    app_version = env("SPIKE_APP_VERSION") or None
    # Import workflow modules before launch so recovery sees registered names and the app-version hash is right.
    if method == "plain":
        from . import plain_path  # noqa: F401
    else:
        from . import harness_path  # noqa: F401
    DBOS(config=dbos_config(executor_id, app_version))
    DBOS.launch()
    _register_queues()
    db.set_marker(
        run_id,
        "worker_ready",
        {
            "pid": os.getpid(),
            "executor_id": executor_id,
            "app_version": os.environ.get("DBOS__APPVERSION", ""),
            "restart": env("SPIKE_RESTART", "0"),
        },
    )
    asyncio.run(_amain(run_id, method, scenario, executor_id))


if __name__ == "__main__":
    main()
