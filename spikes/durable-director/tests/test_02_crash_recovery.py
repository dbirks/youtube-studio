"""Q2/Q3/Q4: SIGKILL at four points, restart, reruns, duplicates, and late owner answers."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from durable_director import db

from conftest import (
    new_run_id,
    resolve_harness_event,
    send_dbos_message,
)


def _spawn_method(spike, run_id, method, scenario, env, proc=None, restart=False):
    m = "harness_subagents" if method == "harness_subagents" else (
        "harness_dynamic" if method == "harness_dynamic" else "plain"
    )
    extra = dict(env)
    if method == "harness_dynamic":
        extra["SPIKE_HARNESS_VARIANT"] = "dynamic"
    elif method == "harness_subagents":
        extra["SPIKE_HARNESS_VARIANT"] = "subagents"
    return spike.spawn(run_id, method=m, scenario=scenario, env_extra=extra, restart=restart)


def _model_count(run_id: str, role: str, status: str | None = None) -> int:
    rows = db.list_model_attempts(run_id)
    return sum(1 for r in rows if r["role"] == role and (status is None or r["status"] == status))


def _event_kinds(run_id: str) -> list[str]:
    return [e["kind"] for e in db.list_events(run_id)]


def _assert_clean_safe_events(run_id: str) -> list[dict[str, Any]]:
    events = db.list_events(run_id)
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    keys = [e["event_key"] for e in events]
    assert len(keys) == len(set(keys))
    for task in ("research", "visual", "counterexample"):
        full = next((t for t in db.list_tasks(run_id) if t["kind"] == task), None)
        assert full is not None and full["status"] == "completed", (task, full)
    artifacts = db.artifacts_for(run_id)
    assert len(artifacts) == 3
    assert len({a["artifact_id"] for a in artifacts}) == 3
    return events


@pytest.mark.parametrize("method", ["plain_queue", "harness_subagents"])
def test_kill_mid_model_call_restarts_and_reruns_only_that_model(spike, method):
    run_id = new_run_id(f"mid-model-{method}")
    spike.create_run(run_id, method)
    env = {
        "SPIKE_CRASH_POINT": "mid_model",
        "SPIKE_SLOW_KIND": "research",
        "SPIKE_SLOW_CHILD_DELAY_S": "60",
        "SPIKE_CHILD_DELAY_S": "0.08",
    }
    proc = _spawn_method(spike, run_id, method, "crash", env)
    spike.wait_marker(run_id, "model_started:research", timeout=20)
    spike.wait_marker(run_id, "task_done:visual", timeout=20)
    spike.wait_marker(run_id, "task_done:counterexample", timeout=20)
    spike.kill(proc)
    proc2 = _spawn_method(spike, run_id, method, "crash", env, restart=True)
    run = spike.wait_status(run_id, {"completed", "failed"}, timeout=30)
    assert run["status"] == "completed", spike.log(proc2)
    assert _model_count(run_id, "child-research") == 2
    assert _model_count(run_id, "child-visual") == 1
    assert _model_count(run_id, "child-counterexample") == 1
    events = _assert_clean_safe_events(run_id)
    steps = db.step_attempt_counts(run_id)
    print(
        f"MEASURE crash_mid_model {method}: model_attempts research=2 visual=1 counter=1 "
        f"artifact.write.research={steps.get('artifact.write.research')} events={len(events)} "
        f"artifacts={len(db.artifacts_for(run_id))}"
    )
    spike.stop(proc2)


@pytest.mark.parametrize("method", ["plain_queue", "harness_subagents"])
def test_kill_while_children_run_restarts_all_in_flight(spike, method):
    run_id = new_run_id(f"children-run-{method}")
    spike.create_run(run_id, method)
    env = {
        "SPIKE_CRASH_POINT": "children_running",
        "SPIKE_CHILD_DELAY_S": "1.0",
        "SPIKE_SLOW_CHILD_DELAY_S": "60",
    }
    proc = _spawn_method(spike, run_id, method, "crash", env)
    for kind in ("research", "visual", "counterexample"):
        spike.wait_marker(run_id, f"model_started:{kind}", timeout=20)
    spike.kill(proc)
    proc2 = _spawn_method(spike, run_id, method, "crash", env, restart=True)
    run = spike.wait_status(run_id, {"completed", "failed"}, timeout=35)
    assert run["status"] == "completed", spike.log(proc2)
    for role in ("child-research", "child-visual", "child-counterexample"):
        assert _model_count(run_id, role) == 2, (role, db.list_model_attempts(run_id))
    events = _assert_clean_safe_events(run_id)
    print(
        f"MEASURE crash_children_running {method}: all 3 child model attempts=2 "
        f"events={len(events)} artifacts=3"
    )
    spike.stop(proc2)


@pytest.mark.parametrize("method", ["plain_queue", "harness_subagents"])
def test_kill_after_side_effect_before_result_recorded_safe(spike, method):
    run_id = new_run_id(f"after-effect-safe-{method}")
    spike.create_run(run_id, method)
    env = {
        "SPIKE_CRASH_POINT": "after_effect",
        "SPIKE_SLOW_STAGE": "artifact",
        "SPIKE_SLOW_KIND": "research",
        "SPIKE_SLOW_CHILD_DELAY_S": "60",
        "SPIKE_CHILD_DELAY_S": "0.08",
        "SPIKE_IDEMPOTENCY": "on",
    }
    proc = _spawn_method(spike, run_id, method, "crash", env)
    spike.wait_marker(run_id, "effect_written", timeout=20)
    spike.kill(proc)
    # Ambiguous window: effect written, intent still pending, step result unrecorded.
    with db.db_conn() as conn:
        pending_intent = conn.execute(
            "SELECT status FROM dd_effect_intents WHERE op_key=%s",
            (f"{run_id}:{run_id}-research:artifact",),
        ).fetchone()
        early_artifacts = conn.execute(
            "SELECT count(*) AS n FROM dd_artifacts WHERE run_id=%s AND task_id=%s",
            (run_id, f"{run_id}-research"),
        ).fetchone()["n"]
        early_effects = conn.execute(
            "SELECT count(*) AS n FROM dd_effects_safe WHERE run_id=%s AND task_id=%s",
            (run_id, f"{run_id}-research"),
        ).fetchone()["n"]
    assert pending_intent["status"] == "pending" and early_artifacts == 1 and early_effects == 1
    proc2 = _spawn_method(spike, run_id, method, "crash", env, restart=True)
    run = spike.wait_status(run_id, {"completed", "failed"}, timeout=30)
    assert run["status"] == "completed", spike.log(proc2)
    events = _assert_clean_safe_events(run_id)
    steps = db.step_attempt_counts(run_id)
    assert steps["artifact.write.research"] == 2, steps
    assert _model_count(run_id, "child-research") == 1
    with db.db_conn() as conn:
        effects = conn.execute(
            "SELECT count(*) AS n FROM dd_effects_safe WHERE run_id=%s AND task_id=%s",
            (run_id, f"{run_id}-research"),
        ).fetchone()["n"]
        intents = conn.execute(
            "SELECT status FROM dd_effect_intents WHERE op_key=%s",
            (f"{run_id}:{run_id}-research:artifact",),
        ).fetchone()
        artifact_events = conn.execute(
            "SELECT count(*) AS n FROM dd_events WHERE run_id=%s AND kind='artifact.written' "
            "AND payload->>'task_id'=%s",
            (run_id, f"{run_id}-research"),
        ).fetchone()["n"]
    assert effects == 1 and intents["status"] == "done"
    assert artifact_events == 1
    print(
        f"MEASURE crash_after_effect safe {method}: step_attempts={steps['artifact.write.research']} "
        f"artifacts_research=1 effects_safe=1 intents_done=1 artifact_events=1 total_events={len(events)}"
    )
    spike.stop(proc2)


def test_kill_after_side_effect_without_idempotency_duplicates(spike):
    run_id = new_run_id("after-effect-naive")
    spike.create_run(run_id, "plain_queue")
    env = {
        "SPIKE_CRASH_POINT": "after_effect",
        "SPIKE_SLOW_STAGE": "artifact",
        "SPIKE_SLOW_KIND": "research",
        "SPIKE_SLOW_CHILD_DELAY_S": "60",
        "SPIKE_CHILD_DELAY_S": "0.08",
        "SPIKE_IDEMPOTENCY": "off",
    }
    proc = _spawn_method(spike, run_id, "plain_queue", "crash", env)
    spike.wait_marker(run_id, "effect_written", timeout=20)
    spike.kill(proc)
    proc2 = _spawn_method(spike, run_id, "plain_queue", "crash", env, restart=True)
    run = spike.wait_status(run_id, {"completed", "failed"}, timeout=30)
    assert run["status"] == "completed", spike.log(proc2)
    artifacts = [a for a in db.artifacts_for(run_id) if a["task_id"] == f"{run_id}-research"]
    events = [e for e in db.list_events(run_id) if e["kind"] == "artifact.written"
              and e["payload"]["task_id"] == f"{run_id}-research"]
    with db.db_conn() as conn:
        naive = conn.execute(
            "SELECT count(*) AS n FROM dd_effects_naive WHERE run_id=%s AND task_id=%s",
            (run_id, f"{run_id}-research"),
        ).fetchone()["n"]
    steps = db.step_attempt_counts(run_id)["artifact.write.research"]
    assert len(artifacts) == 2 and len(events) == 2 and naive == 2 and steps == 2
    print(
        f"MEASURE side_effect_naive: step_attempts={steps} duplicate_artifacts={len(artifacts)} "
        f"duplicate_artifact_events={len(events)} duplicate_external_effects={naive}"
    )
    spike.stop(proc2)


def test_owner_question_harness_survives_kill_and_late_answer(spike):
    run_id = new_run_id("question-harness")
    spike.create_run(run_id, "harness_subagents")
    proc = _spawn_method(
        spike, run_id, "harness_subagents", "question",
        {"SPIKE_CHILD_DELAY_S": "0.05"},
    )
    spike.wait_marker(run_id, "question_pending", timeout=20)
    pending = db.get_pending_question(run_id)
    assert pending is not None and pending["status"] == "pending"
    assert pending["assumption"].startswith("Assume the owner wants")
    token = pending["token"]
    spike.kill(proc)
    proc2 = _spawn_method(
        spike, run_id, "harness_subagents", "question",
        {"SPIKE_CHILD_DELAY_S": "0.05"}, restart=True,
    )
    # Wait briefly; recovery must ask nothing new and keep the same question row/token.
    time.sleep(0.6)
    assert db.raw_scalar("SELECT count(*) FROM dd_questions WHERE run_id=%s", (run_id,)) == 1
    again = db.get_pending_question(run_id)
    assert again is not None and again["token"] == token
    payload = {"answers": [{"header": again["header"], "selected": ["Keep assumption"]}]}
    db.answer_question(again["question_id"], payload)
    resolve_harness_event(token, payload)
    run = spike.wait_status(run_id, {"completed", "failed"}, timeout=25)
    assert run["status"] == "completed", spike.log(proc2)
    print(
        f"MEASURE question_harness: persisted=1 same_token_after_restart=1 "
        f"model_attempts={len(db.list_model_attempts(run_id))} "
        f"workflow_start_attempts={db.step_attempt_counts(run_id).get('question.workflow.start')} "
        f"events={_event_kinds(run_id)}"
    )
    spike.stop(proc2)


def test_owner_question_plain_survives_kill_and_late_answer(spike):
    run_id = new_run_id("question-plain")
    spike.create_run(run_id, "plain_queue")
    env = {
        "SPIKE_CHILD_DELAY_S": "0.08",
        "SPIKE_QUESTION_KIND": "counterexample",
    }
    proc = _spawn_method(spike, run_id, "plain_queue", "question", env)
    spike.wait_marker(run_id, "question_pending", timeout=20)
    pending = db.get_pending_question(run_id)
    assert pending is not None and pending["status"] == "pending"
    assert pending["assumption"].startswith("Assume the owner wants")
    topic = pending["topic"]
    child_wid = pending["workflow_id"]
    spike.kill(proc)
    proc2 = _spawn_method(spike, run_id, "plain_queue", "question", env, restart=True)
    time.sleep(0.6)
    assert db.raw_scalar("SELECT count(*) FROM dd_questions WHERE run_id=%s", (run_id,)) == 1
    still = db.get_pending_question(run_id)
    assert still is not None and still["topic"] == topic and still["workflow_id"] == child_wid
    answer = {"header": still["header"], "selected": ["Keep assumption"]}
    db.answer_question(still["question_id"], answer)
    send_dbos_message(child_wid, topic, answer)
    run = spike.wait_status(run_id, {"completed", "failed"}, timeout=30)
    assert run["status"] == "completed", spike.log(proc2)
    tasks = {t["kind"]: t for t in db.list_tasks(run_id)}
    assert all(t["status"] == "completed" for t in tasks.values())
    assert tasks["counterexample"]["result"]["owner_answer"] == answer
    assert db.raw_scalar(
        "SELECT count(*) FROM dd_events WHERE run_id=%s AND kind='question.asked'", (run_id,)
    ) == 1
    print(
        f"MEASURE question_plain: persisted=1 same_topic_after_restart=1 "
        f"model_attempts_counterexample={_model_count(run_id, 'child-counterexample')} "
        f"artifact_events={len([e for e in db.list_events(run_id) if e['kind'] == 'artifact.written'])} "
        f"events={_event_kinds(run_id)}"
    )
    spike.stop(proc2)
