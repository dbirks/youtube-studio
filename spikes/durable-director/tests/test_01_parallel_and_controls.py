"""Q1 overlap, Q5 cancel/concurrency/depth, and server-side grant refusal."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from durable_director import db
from durable_director.config import DBOS_SCHEMA
from durable_director.contracts import GrantRefused, authorize_grants

from conftest import new_run_id, overlap_seconds

THREE = {"research", "visual", "counterexample"}


def _task_intervals(run_id: str) -> list[tuple[Any, Any]]:
    tasks = [t for t in db.list_tasks(run_id) if t["start_ts"] and t["end_ts"]]
    assert len(tasks) == 3
    return [(t["start_ts"], t["end_ts"]) for t in tasks]


@pytest.mark.parametrize(
    "method,variant",
    [
        ("harness_subagents", "subagents"),
        ("harness_dynamic", "dynamic"),
        ("plain_queue", "plain"),
    ],
)
def test_three_children_overlap_in_wall_time(spike, method, variant):
    run_id = new_run_id(f"overlap-{method}")
    spike.create_run(run_id, method)
    env = {"SPIKE_CHILD_DELAY_S": "0.65"}
    if variant == "dynamic":
        env["SPIKE_HARNESS_VARIANT"] = "dynamic"
    proc = spike.spawn(
        run_id,
        method="harness_dynamic" if variant == "dynamic" else ("plain" if variant == "plain" else "harness_subagents"),
        scenario="overlap",
        env_extra=env,
    )
    run = spike.wait_status(run_id, {"completed", "failed", "refused"}, timeout=40)
    assert run["status"] == "completed", spike.log(proc)
    tasks = db.list_tasks(run_id)
    assert {t["kind"] for t in tasks} == THREE
    assert all(t["status"] == "completed" for t in tasks)
    intervals = _task_intervals(run_id)
    union_span, max_sim, pair_count = overlap_seconds(intervals)
    print(
        f"MEASURE overlap {method}: union={union_span:.3f}s max_simultaneous={max_sim:.0f} "
        f"overlapping_pairs={pair_count} tasks={[round(t['duration_ms'], 1) for t in tasks]}"
    )
    assert max_sim >= 2.99 and pair_count == 3, (union_span, max_sim, pair_count)
    assert len(db.artifacts_for(run_id)) == 3
    events = db.list_events(run_id)
    seqs = [e["seq"] for e in events]
    assert seqs == list(range(1, len(events) + 1))
    spike.stop(proc)


def test_queue_concurrency_limit_is_respected(spike):
    run_id = new_run_id("queue-limit")
    spike.create_run(run_id, "plain_queue")
    proc = spike.spawn(
        run_id,
        method="plain",
        scenario="queue_limit",
        env_extra={"SPIKE_USE_LIMITED_QUEUE": "1", "SPIKE_LIMITED_CONCURRENCY": "2", "SPIKE_CHILD_DELAY_S": "0.8"},
    )
    run = spike.wait_status(run_id, {"completed", "failed", "refused"}, timeout=45)
    assert run["status"] == "completed", spike.log(proc)
    tasks = db.list_tasks(run_id)
    assert len(tasks) == 3 and all(t["status"] == "completed" for t in tasks)
    intervals = _task_intervals(run_id)
    union_span, max_sim, _ = overlap_seconds(intervals)
    first_end = min(t["end_ts"] for t in tasks)
    last_start = max(t["start_ts"] for t in tasks)
    print(
        f"MEASURE queue_limit: limit=2 observed_max={max_sim:.0f} union={union_span:.3f}s "
        f"last_start_after_first_end={(last_start > first_end)}"
    )
    assert max_sim <= 2.01, "queue limit 2 must never run three children at once"
    assert last_start > first_end, "third child should wait for a slot"
    spike.stop(proc)


def test_cancel_one_child_while_siblings_finish(spike):
    run_id = new_run_id("cancel")
    spike.create_run(run_id, "plain_queue")
    proc = spike.spawn(
        run_id,
        method="plain",
        scenario="cancel",
        env_extra={
            "SPIKE_CHILD_DELAY_S": "0.7",
            "SPIKE_SLOW_KIND": "counterexample",
            "SPIKE_SLOW_CHILD_DELAY_S": "60",
        },
    )
    for kind in ("research", "visual", "counterexample"):
        spike.wait_marker(run_id, f"model_started:{kind}", timeout=20)
    counter_task = next(t for t in db.list_tasks(run_id) if t["kind"] == "counterexample")
    from dbos import DBOSClient
    from durable_director.config import DB_URL, DBOS_APP_NAME

    async def cancel() -> None:
        client = DBOSClient(
            system_database_url=DB_URL,
            dbos_system_schema=DBOS_SCHEMA,
            application_name=DBOS_APP_NAME,
        )
        try:
            await client.cancel_workflow_async(counter_task["workflow_id"])
        finally:
            client.destroy()

    asyncio.run(cancel())
    run = spike.wait_status(run_id, {"completed", "failed", "refused"}, timeout=30)
    assert run["status"] == "completed", spike.log(proc)
    tasks = {t["kind"]: t for t in db.list_tasks(run_id)}
    assert tasks["research"]["status"] == "completed"
    assert tasks["visual"]["status"] == "completed"
    assert tasks["counterexample"]["status"] == "cancelled", tasks["counterexample"]
    intervals = [(tasks["research"]["start_ts"], tasks["research"]["end_ts"]),
                 (tasks["visual"]["start_ts"], tasks["visual"]["end_ts"])]
    _, max_sim, pairs = overlap_seconds(intervals)
    print(
        f"MEASURE cancel: siblings_completed={sum(t['status'] == 'completed' for t in tasks.values())} "
        f"cancelled={tasks['counterexample']['status']} sibling_overlap_pairs={pairs} max_sim={max_sim:.0f} "
        f"events={len(db.list_events(run_id))}"
    )
    assert pairs == 1 and max_sim == 2
    spike.stop(proc)


def test_plain_depth_limit_server_enforced(spike):
    run_id = new_run_id("depth-plain")
    spike.create_run(run_id, "plain_queue")
    proc = spike.spawn(
        run_id,
        method="plain",
        scenario="depth",
        env_extra={"SPIKE_DEPTH_TEST": "1", "SPIKE_MAX_DEPTH": "2", "SPIKE_CHILD_DELAY_S": "0.05"},
    )
    run = spike.wait_status(run_id, {"completed", "failed", "refused"}, timeout=40)
    assert run["status"] == "completed", spike.log(proc)
    refused = spike.wait_marker(run_id, "depth_refused", timeout=10)
    assert "depth 3 exceeds max_depth 2" in refused["detail"]
    assert all(t["depth"] == 1 for t in db.list_tasks(run_id))
    print(f"MEASURE depth_plain: refused={refused['detail']!r} max_task_depth=1")
    spike.stop(proc)


def test_grant_registry_unknown_and_excess_refused():
    parent = frozenset({"research.web_read", "artifact.write"})
    with pytest.raises(GrantRefused) as unknown:
        authorize_grants(parent, ["research.web_read", "research.teleport"])
    assert unknown.value.reason == "unknown"
    with pytest.raises(GrantRefused) as excess:
        authorize_grants(parent, ["research.web_read", "publish.youtube"])
    assert excess.value.reason == "excess"
    authorize_grants(parent, ["research.web_read", "artifact.write"])
    print(
        f"MEASURE registry: unknown={unknown.value.reason!r}({unknown.value.capability}) "
        f"excess={excess.value.reason!r}({excess.value.capability}) valid=accepted"
    )


@pytest.mark.parametrize("bad", ["unknown", "excess"])
def test_plain_invalid_grant_refused_before_children(spike, bad):
    run_id = new_run_id(f"grant-plain-{bad}")
    spike.create_run(run_id, "plain_queue")
    proc = spike.spawn(
        run_id,
        method="plain",
        scenario="grants",
        env_extra={"SPIKE_BAD_GRANT": bad, "SPIKE_CHILD_DELAY_S": "0.1"},
    )
    run = spike.wait_status(run_id, {"refused", "failed", "completed"}, timeout=30)
    assert run["status"] == "refused", spike.log(proc)
    assert db.list_tasks(run_id) == []
    assert len(db.artifacts_for(run_id)) == 0
    marker = spike.wait_marker(run_id, "grant_refused", timeout=10)
    assert marker["reason"] == bad
    assert len(db.list_events(run_id)) >= 1
    print(f"MEASURE grant_plain:{bad} status={run['status']} tasks=0 reason={marker['reason']}")
    spike.stop(proc)


def test_harness_invalid_grant_refused_in_child_policy(spike):
    run_id = new_run_id("grant-harness")
    spike.create_run(run_id, "harness_subagents")
    proc = spike.spawn(
        run_id,
        method="harness_subagents",
        scenario="grants",
        env_extra={"SPIKE_BAD_GRANT": "excess", "SPIKE_HARNESS_VARIANT": "subagents", "SPIKE_CHILD_DELAY_S": "0.1"},
    )
    run = spike.wait_status(run_id, {"refused", "failed", "completed"}, timeout=30)
    assert run["status"] == "refused", spike.log(proc)
    refused = spike.wait_marker(run_id, "grant_refused", timeout=10)
    assert refused["reason"] == "excess"
    tasks = db.list_tasks(run_id)
    assert all(t["kind"] != "research" for t in tasks), "refused child must not leave a task row"
    print(f"MEASURE grant_harness: status={run['status']} refused_reason={refused['reason']} tasks={len(tasks)}")
    spike.stop(proc)


def test_harness_cancel_one_child_preemptible_dbos_attempt(spike):
    run_id = new_run_id("cancel-harness")
    spike.create_run(run_id, "harness_subagents")
    proc = spike.spawn(
        run_id,
        method="harness_subagents",
        scenario="cancel",
        env_extra={
            "SPIKE_HARNESS_VARIANT": "subagents",
            "SPIKE_CHILD_MODEL_PREEMPTIBLE": "1",
            "SPIKE_CHILD_DELAY_S": "0.7",
            "SPIKE_SLOW_KIND": "counterexample",
            "SPIKE_SLOW_CHILD_DELAY_S": "60",
        },
    )
    for kind in ("research", "visual", "counterexample"):
        spike.wait_marker(run_id, f"model_started:{kind}", timeout=20)
    with db.db_conn() as conn:
        rows = conn.execute(
            f"SELECT workflow_uuid FROM {DBOS_SCHEMA}.workflow_status "
            "WHERE parent_workflow_id=%s AND workflow_uuid LIKE %s",
            (f"{run_id}.director", "%counterexample-delegate"),
        ).fetchall()
    assert len(rows) == 1, rows
    slow_wf = rows[0]["workflow_uuid"]
    from dbos import DBOSClient
    from durable_director.config import DB_URL, DBOS_APP_NAME

    async def cancel() -> None:
        client = DBOSClient(
            system_database_url=DB_URL,
            dbos_system_schema=DBOS_SCHEMA,
            application_name=DBOS_APP_NAME,
        )
        try:
            await client.cancel_workflow_async(slow_wf)
        finally:
            client.destroy()

    asyncio.run(cancel())
    run = spike.wait_status(run_id, {"completed", "failed", "refused"}, timeout=25)
    spike.wait_marker(run_id, "task_done:research", timeout=20)
    spike.wait_marker(run_id, "task_done:visual", timeout=20)
    tasks = {t["kind"]: t for t in db.list_tasks(run_id)}
    assert tasks["research"]["status"] == "completed" and tasks["visual"]["status"] == "completed"
    print(
        f"MEASURE cancel_harness: run_status={run['status']} slow_task_status={tasks['counterexample']['status']} "
        f"sibling_statuses={tasks['research']['status']},{tasks['visual']['status']} "
        f"slow_wf_exists={len(rows)}"
    )
    spike.stop(proc)
