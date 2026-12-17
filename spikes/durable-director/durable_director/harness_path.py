"""Method 1: Pydantic AI Harness SubAgents and DynamicWorkflow under DBOS."""

from __future__ import annotations

import json
import os
from typing import Any

from dbos import DBOS
from pydantic_ai import Agent, RunContext
from pydantic_ai.capabilities import AbstractCapability, DurableTraits, SetToolMetadata
from pydantic_ai_harness import (
    AskUser,
    DynamicWorkflow,
    SubAgent,
    SubAgents,
)
from pydantic_ai_harness.ask_user import AskUserRequest, AskUserResponse, AskUserAnswer
from pydantic_ai_harness.dbos import DBOSDurability

from . import db
from .contracts import ChildArtifact, GrantRefused, authorize_grants
from .fake_model import (
    make_child_model,
    make_harness_dynamic_director_model,
    make_harness_subagent_director_model,
    make_question_director_model,
)
from .task_runtime import (
    mark_completed,
    mark_started,
    parse_prompt_spec,
    write_artifact_effect,
)


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


class ChildPolicy(AbstractCapability[dict[str, Any]]):
    """Server-side grant check, task provenance row, and app-side observation."""

    def __init__(self, role: str) -> None:
        self.role = role

    def durable_traits(self) -> DurableTraits:
        return DurableTraits(safe_at_runtime=True)

    async def before_run(self, ctx: RunContext[dict[str, Any]]) -> None:
        run_id = ctx.deps["run_id"]
        spec = parse_prompt_spec(ctx.prompt)
        db.record_step_attempt(run_id, DBOS.workflow_id, spec.task_id, f"policy.check.{self.role}")
        db.set_marker(run_id, f"child_before_run:{self.role}", {"pid": os.getpid()})
        try:
            authorize_grants(ctx.deps["parent_capabilities"], spec.capabilities)
        except GrantRefused as exc:
            db.append_event(
                run_id,
                f"grant.refused:{spec.task_id}:{exc.reason}",
                "grant.refused",
                {"task_id": spec.task_id, "reason": exc.reason, "detail": str(exc)},
            )
            db.set_marker(run_id, "grant_refused", {"task_id": spec.task_id, "reason": exc.reason, "detail": str(exc)})
            raise
        db.insert_task(
            run_id,
            spec,
            method=env("SPIKE_METHOD"),
            workflow_id=DBOS.workflow_id,
            depth=int(ctx.deps.get("depth", 0)) + 1,
            status="proposed",
        )
        mark_started(run_id, spec.task_id, spec)

    async def after_run(self, ctx: RunContext[dict[str, Any]], *, result: Any) -> Any:
        run_id = ctx.deps["run_id"]
        spec = parse_prompt_spec(ctx.prompt)
        artifact = result.output
        if isinstance(artifact, ChildArtifact):
            row = db.get_artifact_for_task(run_id, spec.task_id)
            mark_completed(
                run_id,
                spec.task_id,
                spec,
                {
                    "artifact_id": row["artifact_id"] if row else None,
                    "content_hash": row["content_hash"] if row else None,
                    "claim": artifact.claim,
                },
            )
        return result


@DBOS.step(name="harness.child.artifact")
async def harness_artifact_step(
    run_id: str, task_id: str, spec_json: str, artifact_kind: str, content: str
) -> str:
    spec = parse_prompt_spec(spec_json)
    result = await write_artifact_effect(
        run_id=run_id,
        workflow_id=DBOS.workflow_id,
        spec=spec,
        content=content,
    )
    return json.dumps(result)


async def write_artifact(
    ctx: RunContext[dict[str, Any]], artifact_kind: str, content: str
) -> str:
    """Write the child's expected artifact and append an event idempotently."""
    run_id = ctx.deps["run_id"]
    spec = parse_prompt_spec(ctx.prompt)
    return await harness_artifact_step(
        run_id, spec.task_id, spec.model_dump_json(), artifact_kind, content
    )


def build_child(role: str, kind: str, description: str) -> Agent[dict[str, Any], ChildArtifact]:
    step_config = {"preemptible": True} if env("SPIKE_CHILD_MODEL_PREEMPTIBLE", "0") == "1" else None
    return Agent(
        make_child_model(role),
        name=role,
        description=description,
        deps_type=dict,
        output_type=ChildArtifact,
        tools=[write_artifact],
        capabilities=[DBOSDurability(model_step_config=step_config), ChildPolicy(role)],
    )


RESEARCH = build_child("research", "research", "Research a question with provenance.")
VISUAL = build_child("visual", "visual", "Plan a grid-anchored visual explanation.")
COUNTEREXAMPLE = build_child("counterexample", "counterexample", "Construct and validate a counterexample.")
CHILDREN = {"research": RESEARCH, "visual": VISUAL, "counterexample": COUNTEREXAMPLE}

VARIANT = env("SPIKE_HARNESS_VARIANT", "subagents")


def build_harness_director() -> Agent[dict[str, Any], str]:
    if VARIANT == "dynamic":
        return Agent(
            make_harness_dynamic_director_model(),
            name="director_dynamic",
            deps_type=dict,
            output_type=str,
            capabilities=[
                DynamicWorkflow(agents=[RESEARCH, VISUAL, COUNTEREXAMPLE], max_agent_calls=6),
                DBOSDurability(),
            ],
        )
    caps: list[Any] = [
        SubAgents(
            agents=[
                SubAgent(agent, description=agent.description) for agent in CHILDREN.values()
            ],
            max_depth=int(env("SPIKE_MAX_DEPTH", "2")) + 1,
        ),
        DBOSDurability(),
    ]
    if env("SPIKE_SUBAGENT_CHILD_WORKFLOW", "1") == "1":
        caps.insert(1, SetToolMetadata(tools=["delegate_task"], dbos={"child_workflow": {}}))
    return Agent(
        make_harness_subagent_director_model(),
        name="director_subagents",
        deps_type=dict,
        output_type=str,
        capabilities=caps,
    )


DIRECTOR = build_harness_director()

QUESTION_ASSUMPTION = "Assume the owner wants the grid-anchored diagram; default to visual.plan."


async def hand_on(ctx: RunContext[dict[str, Any]], request: AskUserRequest, token: str, /) -> AskUserResponse | None:
    run_id = ctx.deps["run_id"]
    question = request.questions[0]
    qid = f"{run_id}:owner-question"
    db.create_question(
        qid,
        run_id,
        task_id=None,
        header=question.header,
        question=question.question,
        options=[o.label for o in question.options],
        assumption=QUESTION_ASSUMPTION,
        token=token,
        workflow_id=DBOS.workflow_id,
    )
    db.set_marker(run_id, "question_pending", {"question_id": qid, "token": token})
    return None


QUESTION_DIRECTOR = Agent(
    make_question_director_model(),
    name="director_question",
    deps_type=dict,
    output_type=str,
    capabilities=[DBOSDurability(), AskUser(answerer=hand_on)],
)


def _deps(run_id: str) -> dict[str, Any]:
    run = db.get_run(run_id)
    if run is None:
        raise KeyError(run_id)
    return {
        "run_id": run_id,
        "parent_capabilities": frozenset(run["parent_capabilities"]),
        "depth": 0,
        "max_depth": int(env("SPIKE_MAX_DEPTH", "2")),
    }


@DBOS.workflow()
async def harness_director_run(run_id: str) -> str:
    """Durable director run using Harness delegation capabilities."""
    db.record_step_attempt(run_id, DBOS.workflow_id, None, "director.workflow.start")
    db.set_marker(run_id, f"workflow_started:{VARIANT}", {"workflow_id": DBOS.workflow_id})
    try:
        result = await DIRECTOR.run("Create three child tasks for this run.", deps=_deps(run_id))
        db.set_marker(run_id, "director_done", {"output": result.output})
        db.append_event(run_id, "director.completed", "director.completed", {"output": result.output})
        db.set_run_status(run_id, "completed")
        return result.output
    except Exception as exc:  # noqa: BLE001
        status = "refused" if isinstance(exc, GrantRefused) or "GrantRefused" in repr(exc) else "failed"
        db.append_event(run_id, "director.failed", "director.failed", {"error": repr(exc)})
        db.set_run_status(run_id, status, error=repr(exc))
        db.set_marker(run_id, "director_error", {"error": repr(exc)})
        return f"error: {exc!r}"


@DBOS.workflow()
async def harness_question_run(run_id: str) -> str:
    """Durable Harness AskUser question wait; answer arrives later through a token."""
    db.record_step_attempt(run_id, DBOS.workflow_id, None, "question.workflow.start")
    db.set_marker(run_id, "question_workflow_started", {"workflow_id": DBOS.workflow_id})
    try:
        result = await QUESTION_DIRECTOR.run(
            "Ask the owner one question with an assumption, then continue.", deps=_deps(run_id)
        )
        db.set_marker(run_id, "question_done", {"output": result.output})
        db.append_event(run_id, "question.completed", "question.completed", {"output": result.output})
        db.set_run_status(run_id, "completed")
        return result.output
    except Exception as exc:  # noqa: BLE001
        db.append_event(run_id, "question.failed", "question.failed", {"error": repr(exc)})
        db.set_run_status(run_id, "failed", error=repr(exc))
        db.set_marker(run_id, "question_error", {"error": repr(exc)})
        return f"error: {exc!r}"
