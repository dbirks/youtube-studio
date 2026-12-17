"""Q6 event reader reconnect, Q7 DBOS application-version behavior, and durability of DynamicWorkflow."""

from __future__ import annotations

import time

import psycopg
import pytest

from durable_director import db
from durable_director.config import DBOS_SCHEMA, QUEUE_VERSION

from conftest import new_run_id


def _version_status(wfid: str) -> dict | None:
    from dbos._serialization import DBOSDefaultSerializer

    with db.db_conn() as conn:
        row = conn.execute(
            f"SELECT ws.workflow_uuid,ws.status,ws.executor_id,ws.application_version,wo.error AS raw_error "
            f"FROM {DBOS_SCHEMA}.workflow_status ws LEFT JOIN {DBOS_SCHEMA}.workflow_output wo "
            "ON ws.workflow_uuid=wo.workflow_uuid WHERE ws.workflow_uuid=%s",
            (wfid,),
        ).fetchone()
    if row and row["raw_error"]:
        error = DBOSDefaultSerializer.deserialize(row["raw_error"])
        row["error"] = str(error)
    elif row:
        row["error"] = None
    return row


def _wait_version_status(wfid: str, statuses: set[str], timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        row = _version_status(wfid)
        if row and row["status"] in statuses:
            return row
        time.sleep(0.05)
    raise TimeoutError(f"{wfid} not in {statuses}: {_version_status(wfid)}")


def test_event_reader_reconnect_has_no_gaps_and_no_duplicates(spike):
    run_id = new_run_id("events")
    spike.create_run(run_id, "plain_queue")
    proc = spike.spawn(
        run_id,
        method="plain",
        scenario="events",
        env_extra={"SPIKE_CHILD_DELAY_S": "0.25", "SPIKE_EVENT_BURST": "12"},
    )
    cursor = 0
    seen: list[int] = []
    batches: list[int] = []
    reconnects = 0
    deadline = time.time() + 35
    while time.time() < deadline:
        rows = db.list_events(run_id, after_seq=cursor, limit=7)  # fresh connection each call
        reconnects += 1
        run = db.get_run(run_id)
        if rows:
            seqs = [int(r["seq"]) for r in rows]
            assert seqs == list(range(cursor + 1, cursor + len(seqs) + 1)), seqs
            assert len(set(seqs)) == len(seqs)
            seen.extend(seqs)
            batches.append(len(seqs))
            cursor = seqs[-1]
        elif run and run["status"] in ("completed", "failed", "refused"):
            break
        else:
            time.sleep(0.015)
    run = spike.wait_status(run_id, {"completed", "failed"}, timeout=10)
    assert run["status"] == "completed", spike.log(proc)
    while True:
        rows = db.list_events(run_id, after_seq=cursor, limit=7)
        reconnects += 1
        if not rows:
            break
        seqs = [int(r["seq"]) for r in rows]
        assert seqs == list(range(cursor + 1, cursor + len(seqs) + 1)), seqs
        seen.extend(seqs)
        batches.append(len(seqs))
        cursor = seqs[-1]
    assert seen == list(range(1, len(seen) + 1))
    assert len(seen) > 30 and max(batches) <= 7
    # Append-only guard rejects mutation.
    with pytest.raises(psycopg.Error, match="append-only"):
        with db.db_conn() as conn:
            conn.execute("UPDATE dd_events SET kind='mutated' WHERE run_id=%s AND seq=1", (run_id,))
    with pytest.raises(psycopg.Error, match="append-only"):
        with db.db_conn() as conn:
            conn.execute("DELETE FROM dd_events WHERE run_id=%s AND seq=1", (run_id,))
    # Duplicate append with same idempotency key returns the original seq and adds nothing.
    seq1 = db.append_event(run_id, "manual:key", "manual", {"x": 1})
    seq1b = db.append_event(run_id, "manual:key", "manual", {"x": 2})
    assert seq1 == seq1b and len(db.list_events(run_id)) == len(seen) + 1
    print(
        f"MEASURE events: total={len(seen)} batches={len(batches)} max_batch={max(batches)} "
        f"reconnects={reconnects} gaps=0 duplicates=0 append_only=blocked idempotent_append_same_seq={seq1}"
    )
    spike.stop(proc)


def test_version_change_leaves_old_workflows_stranded_until_old_worker_drains(spike):
    run_id = new_run_id("version-change")
    executor = f"{run_id}-exec"
    queue_name = f"{QUEUE_VERSION}_{run_id}"
    pending_wf = f"{run_id}.pending"
    fast_wf = f"{run_id}.fast"
    v1 = spike.spawn_version(
        run_id, variant="v1", executor_id=executor, queue_name=queue_name
    )
    v1_version = db.get_marker(run_id, "worker_ready")["app_version"]
    spike.enqueue_version_flow(pending_wf, queue_name, "pending_slow", v1_version)
    spike.wait_marker(run_id, "slow_started", timeout=15)
    spike.enqueue_version_flow(fast_wf, queue_name, "fast", v1_version)
    before_pending = _wait_version_status(pending_wf, {"PENDING"})
    before_fast = _wait_version_status(fast_wf, {"ENQUEUED"})
    assert before_pending["application_version"] == v1_version
    assert before_fast["application_version"] == v1_version
    spike.kill(v1)
    v2 = spike.spawn_version(
        run_id, variant="v2", executor_id=executor, queue_name=queue_name
    )
    v2_version = db.get_marker(run_id, "worker_ready")["app_version"]
    assert v1_version != v2_version, (v1_version, v2_version)
    time.sleep(2.0)
    still_pending = _version_status(pending_wf)
    still_fast = _version_status(fast_wf)
    assert still_pending["status"] == "PENDING" and still_pending["application_version"] == v1_version
    assert still_fast["status"] == "ENQUEUED" and still_fast["application_version"] == v1_version
    spike.kill(v2)
    # Old worker with old code/version drains its own PENDING (recovery) and ENQUEUED (queue) work.
    v1_again = spike.spawn_version(
        run_id, variant="v1", executor_id=executor, queue_name=queue_name
    )
    done_pending = _wait_version_status(pending_wf, {"SUCCESS", "ERROR"}, timeout=20)
    done_fast = _wait_version_status(fast_wf, {"SUCCESS", "ERROR"}, timeout=20)
    assert done_pending["status"] == "SUCCESS" and done_fast["status"] == "SUCCESS"
    assert db.get_marker(run_id, "fast_done_v1") is True
    print(
        f"MEASURE version_change: v1={v1_version[:8]} v2={v2_version[:8]} "
        f"after_v2_launch pending={still_pending['status']}/{still_pending['application_version'][:8]} "
        f"enqueued={still_fast['status']}/{still_fast['application_version'][:8]} "
        f"after_old_worker_drain pending={done_pending['status']} fast={done_fast['status']}"
    )
    spike.stop(v1_again)


def test_pinned_application_version_replay_fails_with_unexpected_step(spike):
    run_id = new_run_id("version-pinned")
    executor = f"{run_id}-exec"
    queue_name = f"{QUEUE_VERSION}_{run_id}"
    wfid = f"{run_id}.pinned"
    pinned = f"pinned-{run_id}"
    v1 = spike.spawn_version(
        run_id, variant="v1", executor_id=executor, queue_name=queue_name, app_version=pinned
    )
    spike.enqueue_version_flow(wfid, queue_name, "pinned", pinned)
    spike.wait_marker(run_id, "step_a_done", timeout=15)
    spike.wait_marker(run_id, "step_b_started", timeout=15)
    assert _version_status(wfid)["status"] == "PENDING"
    spike.kill(v1)
    v2 = spike.spawn_version(
        run_id, variant="v2", executor_id=executor, queue_name=queue_name, app_version=pinned
    )
    row = _wait_version_status(wfid, {"ERROR", "SUCCESS"}, timeout=15)
    assert row["status"] == "ERROR", row
    error = row["error"] or ""
    assert "version.step_a" in error and "version.step_b" in error and "expected" in error.lower(), error
    print(
        f"MEASURE version_pinned: status={row['status']} "
        f"error_contains={'version.step_a' in error and 'expected' in error.lower()} error_snippet={error[:160]!r}"
    )
    spike.stop(v2)


def test_harness_dynamic_kill_mid_model_recovers(spike):
    run_id = new_run_id("dynamic-mid-model")
    spike.create_run(run_id, "harness_dynamic")
    env = {
        "SPIKE_HARNESS_VARIANT": "dynamic",
        "SPIKE_CRASH_POINT": "mid_model",
        "SPIKE_SLOW_KIND": "research",
        "SPIKE_SLOW_CHILD_DELAY_S": "60",
        "SPIKE_CHILD_DELAY_S": "0.08",
    }
    proc = spike.spawn(run_id, method="harness_dynamic", scenario="crash", env_extra=env)
    spike.wait_marker(run_id, "model_started:research", timeout=20)
    spike.wait_marker(run_id, "task_done:visual", timeout=20)
    spike.wait_marker(run_id, "task_done:counterexample", timeout=20)
    spike.kill(proc)
    proc2 = spike.spawn(
        run_id, method="harness_dynamic", scenario="crash", env_extra=env, restart=True
    )
    run = spike.wait_status(run_id, {"completed", "failed"}, timeout=30)
    assert run["status"] == "completed", spike.log(proc2)
    research = [m for m in db.list_model_attempts(run_id) if m["role"] == "child-research"]
    assert len(research) == 2
    assert len(db.artifacts_for(run_id)) == 3
    events = db.list_events(run_id)
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    print(
        f"MEASURE dynamic_mid_model: research_model_attempts={len(research)} "
        f"artifacts=3 events={len(events)}"
    )
    spike.stop(proc2)
