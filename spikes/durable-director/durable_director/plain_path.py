"""Method 2: plain DBOS child workflows on a queue with stable workflow IDs."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from dbos import DBOS, SetWorkflowID

from pydantic_ai import Agent
from pydantic_ai_harness.dbos import DBOSDurability

from . import db
from .config import QUEUE_CHILDREN, QUEUE_LIMITED
from .contracts import (
    ChildTaskSpec,
    DirectorPlan,
    GrantRefused,
    authorize_depth,
    authorize_grants,
)
from .fake_model import make_plain_director_model, plain_child_artifact, record_and_delay
from .task_runtime import finish_run, mark_completed, mark_started, write_artifact_effect


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


ASSUMPTION = "Assume the owner wants the grid-anchored diagram; default to visual.plan."

PLAIN_DIRECTOR = Agent(
    make_plain_director_model(),
    name="plain_director",
    deps_type=dict,
    output_type=DirectorPlan,
    capabilities=[DBOSDurability()],
)


def child_workflow_id(run_id: str, task_id: str) -> str:
    return f"{run_id}.child.{task_id}"


def queue_name() -> str:
    if env("SPIKE_USE_LIMITED_QUEUE", "0") == "1":
        return env("SPIKE_LIMITED_QUEUE") or QUEUE_LIMITED
    return env("SPIKE_CHILDREN_QUEUE") or QUEUE_CHILDREN


def _plain_deps(run_id: str) -> dict[str, Any]:
    run = db.get_run(run_id)
    if run is None:
        raise KeyError(run_id)
    return {
        "run_id": run_id,
        "parent_capabilities": frozenset(run["parent_capabilities"]),
        "depth": 0,
        "max_depth": int(env("SPIKE_MAX_DEPTH", "2")),
    }


@DBOS.step(name="plain.child.model", preemptible=True)
async def plain_child_model_step(run_id: str, task_id: str, spec_json: str) -> str:
    spec = ChildTaskSpec.model_validate_json(spec_json)
    attempt = await record_and_delay(f"child-{spec.kind}", spec.kind)
    db.finish_model_attempt(attempt)
    return json.dumps(plain_child_artifact(spec, run_id))


@DBOS.step(name="plain.child.artifact")
async def plain_child_artifact_step(
    run_id: str, task_id: str, spec_json: str, artifact_json: str
) -> str:
    spec = ChildTaskSpec.model_validate_json(spec_json)
    artifact = json.loads(artifact_json)
    result = await write_artifact_effect(
        run_id=run_id,
        workflow_id=DBOS.workflow_id,
        spec=spec,
        content=artifact["content"],
    )
    return json.dumps(result)


@DBOS.step(name="plain.question.record")
async def plain_question_record_step(run_id: str, task_id: str, workflow_id: str, topic: str) -> str:
    question_id = f"{run_id}:owner-question"
    db.create_question(
        question_id,
        run_id,
        task_id=task_id,
        header="Assumption",
        question="Keep the default assumption that the owner wants a grid-anchored diagram?",
        options=["Keep assumption", "Revise"],
        assumption=ASSUMPTION,
        topic=topic,
        workflow_id=workflow_id,
    )
    db.append_event(
        run_id,
        "question.asked",
        "question.asked",
        {"question_id": question_id, "task_id": task_id, "assumption": ASSUMPTION},
    )
    db.set_marker(run_id, "question_pending", {"question_id": question_id, "topic": topic, "workflow_id": workflow_id})
    return question_id


@DBOS.step(name="plain.question.answered")
async def plain_question_answered_step(run_id: str, answer_json: str) -> str:
    db.append_event(
        run_id,
        "question.answered",
        "question.answered",
        {"answer": json.loads(answer_json)},
    )
    db.set_marker(run_id, "question_answered", True)
    return answer_json


async def _ask_owner_in_child(run_id: str, task_id: str) -> str | None:
    if env("SPIKE_SCENARIO") != "question":
        return None
    if env("SPIKE_QUESTION_KIND", "counterexample") != task_id.rsplit("-", 1)[-1]:
        return None
    topic = f"{run_id}:owner-question"
    await plain_question_record_step(run_id, task_id, DBOS.workflow_id or "", topic)
    answer = await DBOS.recv_async(topic, timeout_seconds=3600)
    answer_json = json.dumps(answer)
    await plain_question_answered_step(run_id, answer_json)
    return answer_json


@DBOS.step(name="plain.depth.refuse")
async def plain_depth_refuse_step(run_id: str, parent_task_id: str, requested_depth: int) -> str:
    max_depth = int(env("SPIKE_MAX_DEPTH", "2"))
    try:
        authorize_depth(requested_depth, max_depth)
    except ValueError as exc:
        db.append_event(
            run_id,
            f"depth.refused:{parent_task_id}:{requested_depth}",
            "depth.refused",
            {"parent_task_id": parent_task_id, "requested_depth": requested_depth, "detail": str(exc)},
        )
        db.set_marker(run_id, "depth_refused", {"parent_task_id": parent_task_id, "detail": str(exc)})
        return f"refused: {exc}"
    return "allowed"


@DBOS.workflow()
async def plain_child_workflow(run_id: str, task_id: str, spec_json: str) -> str:
    spec = ChildTaskSpec.model_validate_json(spec_json)
    db.record_step_attempt(run_id, DBOS.workflow_id, spec.task_id, "child.workflow.start")
    db.insert_task(
        run_id,
        spec,
        method="plain_queue",
        workflow_id=child_workflow_id(run_id, spec.task_id),
        depth=1,
        status="proposed",
    )
    mark_started(run_id, spec.task_id, spec)
    artifact_json = await plain_child_model_step(run_id, spec.task_id, spec_json)
    answer_json = await _ask_owner_in_child(run_id, spec.task_id)
    if env("SPIKE_DEPTH_TEST") == "1" and spec.kind == "research":
        await plain_depth_refuse_step(run_id, spec.task_id, int(env("SPIKE_MAX_DEPTH", "2")) + 1)
    result_json = await plain_child_artifact_step(run_id, spec.task_id, spec_json, artifact_json)
    result = json.loads(result_json)
    if answer_json is not None:
        result["owner_answer"] = json.loads(answer_json)
    mark_completed(run_id, spec.task_id, spec, result)
    return result_json


@DBOS.workflow()
async def plain_director_run(run_id: str) -> str:
    """Director plan -> validated tasks -> stable DBOS child workflows on a queue."""
    db.record_step_attempt(run_id, DBOS.workflow_id, None, "director.workflow.start")
    db.set_marker(run_id, "director_workflow_started", {"workflow_id": DBOS.workflow_id})
    dep = _plain_deps(run_id)
    result = await PLAIN_DIRECTOR.run(f"Plan three child tasks for {run_id}", deps=dep)
    plan: DirectorPlan = result.output
    try:
        for spec in plan.tasks:
            authorize_grants(dep["parent_capabilities"], spec.capabilities)
            authorize_depth(1, dep["max_depth"])
    except GrantRefused as exc:
        db.append_event(
            run_id,
            f"grant.refused:plan:{exc.reason}",
            "grant.refused",
            {"reason": exc.reason, "capability": exc.capability, "detail": str(exc)},
        )
        db.set_marker(run_id, "grant_refused", {"reason": exc.reason, "detail": str(exc)})
        db.set_run_status(run_id, "refused", error=str(exc))
        return "refused"
    queue = await DBOS.retrieve_queue_async(queue_name())
    if queue is None:
        raise RuntimeError("child queue was not registered before launch")
    handles = []
    for spec in plan.tasks:
        wfid = child_workflow_id(run_id, spec.task_id)
        db.insert_task(
            run_id,
            spec,
            method="plain_queue",
            workflow_id=wfid,
            depth=1,
            status="proposed",
        )
        with SetWorkflowID(wfid):
            handle = await queue.enqueue_async(
                plain_child_workflow, run_id, spec.task_id, spec.model_dump_json()
            )
        handles.append((spec, handle))
    results: dict[str, Any] = {}
    for spec, handle in handles:
        try:
            raw = await handle.get_result()
            results[spec.task_id] = {"status": "completed", "raw": raw}
        except Exception as exc:  # cancellation or child error
            db.close_task_window(spec.task_id, "cancelled")
            db.update_task(spec.task_id, error=repr(exc))
            db.append_event(
                run_id,
                f"task.cancelled:{spec.task_id}",
                "task.cancelled",
                {"task_id": spec.task_id, "error": repr(exc)},
            )
            results[spec.task_id] = {"status": "cancelled", "error": repr(exc)}
    db.set_marker(run_id, "director_done", {"tasks": results})
    finish_run(run_id, status="completed", result=results)
    return json.dumps(results)
