"""Version v1 workflow code for DBOS application-version experiments."""

from __future__ import annotations

import asyncio
import os

from dbos import DBOS

from . import db


@DBOS.step(name="version.step_a", preemptible=True)
async def step_a(kind: str) -> str:
    run_id = os.environ["SPIKE_RUN_ID"]
    db.record_step_attempt(run_id, DBOS.workflow_id, kind, "version.step_a")
    if kind == "pending_slow":
        if db.get_marker(run_id, "slow_started") is None:
            db.set_marker(run_id, "slow_started", True)
            await asyncio.sleep(int(os.environ.get("SPIKE_VERSION_SLEEP_S", "60")))
    elif kind == "pinned":
        db.set_marker(run_id, "step_a_done", True)
    return f"a:{kind}"


@DBOS.step(name="version.step_b")
async def step_b(kind: str) -> str:
    run_id = os.environ["SPIKE_RUN_ID"]
    db.record_step_attempt(run_id, DBOS.workflow_id, kind, "version.step_b")
    if kind == "pinned":
        if db.get_marker(run_id, "step_b_started") is None:
            db.set_marker(run_id, "step_b_started", True)
            await asyncio.sleep(int(os.environ.get("SPIKE_VERSION_SLEEP_S", "60")))
    elif kind == "fast":
        db.set_marker(run_id, "fast_done_v1", True)
    return f"b:{kind}"


@DBOS.workflow(name="version_worker.flow")
async def versioned_flow(kind: str) -> str:
    """V1 order: step_a then step_b."""
    await step_a(kind)
    out = await step_b(kind)
    return f"v1:{out}"
