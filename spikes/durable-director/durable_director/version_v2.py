"""Version v2 workflow code: reordered steps, a new source hash for DBOS."""

from __future__ import annotations

import asyncio
import os

from dbos import DBOS

from . import db


@DBOS.step(name="version.step_b")
async def step_b(kind: str) -> str:
    run_id = os.environ["SPIKE_RUN_ID"]
    db.record_step_attempt(run_id, DBOS.workflow_id, kind, "version.step_b")
    if kind == "pinned":
        if db.get_marker(run_id, "step_b_started_v2") is None:
            db.set_marker(run_id, "step_b_started_v2", True)
            await asyncio.sleep(int(os.environ.get("SPIKE_VERSION_SLEEP_S", "60")))
    return f"b:{kind}"


@DBOS.step(name="version.step_a")
async def step_a(kind: str) -> str:
    run_id = os.environ["SPIKE_RUN_ID"]
    db.record_step_attempt(run_id, DBOS.workflow_id, kind, "version.step_a")
    if kind == "fast":
        db.set_marker(run_id, "fast_done_v2", True)
    return f"a:{kind}"


@DBOS.workflow(name="version_worker.flow")
async def versioned_flow(kind: str) -> str:
    """V2 order: step_b then step_a (deliberately incompatible replay)."""
    await step_b(kind)
    out = await step_a(kind)
    return f"v2:{out}"
