"""Deterministic fake models (FunctionModel) for the director and its children."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo

from . import db
from .config import CHILD_DELAY_S, SLOW_CHILD_DELAY_S
from .contracts import ChildArtifact, ChildTaskSpec, DirectorPlan, child_artifact, default_plan


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def run_id() -> str:
    return env("SPIKE_RUN_ID")


def plan_for_env() -> DirectorPlan:
    plan = default_plan(run_id())
    bad = env("SPIKE_BAD_GRANT")
    if bad and plan.tasks:
        spec = plan.tasks[0].model_copy(deep=True)
        spec.capabilities = (
            ["research.web_read", "research.teleport"] if bad == "unknown"
            else ["research.web_read", "publish.youtube"]
        )
        plan.tasks[0] = spec
    return plan


def _has_return(messages: list[ModelMessage], tool_name: str | None = None) -> bool:
    for message in messages:
        for part in getattr(message, "parts", ()):
            if isinstance(part, ToolReturnPart):
                if tool_name is None or part.tool_name == tool_name:
                    return True
    return False


def _prompt_texts(content: Any) -> list[str]:
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [item.content for item in content if isinstance(getattr(item, "content", None), str)]
    return []


def extract_spec(messages: list[ModelMessage]) -> ChildTaskSpec:
    decoder = json.JSONDecoder()
    for message in messages:
        for part in getattr(message, "parts", ()):
            if not isinstance(part, UserPromptPart):
                continue
            for text in _prompt_texts(part.content):
                if text.startswith("{"):
                    try:
                        return ChildTaskSpec.model_validate(json.loads(text))
                    except Exception:
                        pass
                marker = text.find('{"task_id"')
                if marker < 0:
                    marker = text.find('{\'task_id\'')
                if marker >= 0:
                    try:
                        obj, _ = decoder.raw_decode(text[marker:])
                        return ChildTaskSpec.model_validate(obj)
                    except Exception:
                        pass
    raise ValueError("no ChildTaskSpec found in fake-model prompt")


async def record_and_delay(
    role: str, kind: str | None, *, slow_enable: bool = True
) -> int:
    """Record a model attempt in the app log and optionally hold for a crash point."""
    attempt_id = db.start_model_attempt(run_id(), role, kind)
    scenario = env("SPIKE_SCENARIO")
    crash_point = env("SPIKE_CRASH_POINT")
    slow_kind = env("SPIKE_SLOW_KIND", "research")
    if not slow_enable:
        return attempt_id
    if scenario == "crash" and crash_point == "mid_model" and kind == slow_kind:
        marker = f"model_started:{kind}"
        if db.get_marker(run_id(), marker) is None:
            db.set_marker(run_id(), marker, True)
            await asyncio.sleep(SLOW_CHILD_DELAY_S)
    elif scenario == "crash" and crash_point == "children_running":
        marker = f"model_started:{kind}"
        if db.get_marker(run_id(), marker) is None:
            db.set_marker(run_id(), marker, True)
            await asyncio.sleep(CHILD_DELAY_S)
    elif scenario == "cancel" and role.startswith("child-"):
        marker = f"model_started:{kind}"
        if db.get_marker(run_id(), marker) is None:
            db.set_marker(run_id(), marker, True)
            await asyncio.sleep(SLOW_CHILD_DELAY_S if kind == slow_kind else CHILD_DELAY_S)
    elif role.startswith("child-") and CHILD_DELAY_S > 0:
        await asyncio.sleep(CHILD_DELAY_S)
    return attempt_id


def make_plain_director_model():
    """Director model for method 2: structured DirectorPlan in one durable model step."""

    async def fake(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        attempt = await record_and_delay("director", "plan")
        db.finish_model_attempt(attempt)
        tool = info.output_tools[0]
        return ModelResponse(parts=[ToolCallPart(tool.name, plan_for_env().model_dump(mode="json"))])

    from pydantic_ai.models.function import FunctionModel

    return FunctionModel(fake, model_name="fake-director")


def _delegate_tasks(plan: DirectorPlan) -> list[ToolCallPart]:
    names = {"research": "research", "visual": "visual", "counterexample": "counterexample"}
    parts: list[ToolCallPart] = []
    for i, spec in enumerate(plan.tasks):
        payload = json.dumps(spec.model_dump(mode="json"), separators=(",", ":"))
        parts.append(
            ToolCallPart(
                "delegate_task",
                {"agent_name": names[spec.kind], "task": payload},
                tool_call_id=f"{spec.kind}-delegate",
            )
        )
    return parts


def make_harness_subagent_director_model():
    from pydantic_ai.models.function import FunctionModel

    async def fake(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        attempt = await record_and_delay("director", "delegate")
        if _has_return(messages, "delegate_task"):
            db.finish_model_attempt(attempt)
            return ModelResponse(parts=[TextPart("delegated 3 children via SubAgents")])
        db.finish_model_attempt(attempt)
        return ModelResponse(parts=_delegate_tasks(plan_for_env()))

    return FunctionModel(fake, model_name="fake-harness-director")


def make_harness_dynamic_director_model():
    from pydantic_ai.models.function import FunctionModel

    async def fake(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        attempt = await record_and_delay("director", "dynamic")
        if _has_return(messages, "run_workflow"):
            db.finish_model_attempt(attempt)
            return ModelResponse(parts=[TextPart("delegated 3 children via DynamicWorkflow")])
        db.finish_model_attempt(attempt)
        plan = plan_for_env()
        calls = []
        for spec in plan.tasks:
            payload = json.dumps(spec.model_dump(mode="json"), separators=(",", ":"))
            calls.append(f"{spec.kind}(task={payload!r})")
        code = "import asyncio\nresults = await asyncio.gather(\n"
        code += ",\n".join("    " + call for call in calls)
        code += "\n)\nstr(results)"
        return ModelResponse(parts=[ToolCallPart("run_workflow", {"code": code})])

    return FunctionModel(fake, model_name="fake-harness-dynamic")


def make_question_director_model():
    from pydantic_ai.models.function import FunctionModel

    async def fake(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        attempt = await record_and_delay("question", "owner")
        if _has_return(messages, "ask_user_question"):
            db.finish_model_attempt(attempt)
            return ModelResponse(parts=[TextPart("owner answered; continuing")])
        db.finish_model_attempt(attempt)
        args = {
            "questions": [
                {
                    "header": "Assumption",
                    "question": "Keep the default assumption that the owner wants a grid-anchored diagram?",
                    "options": [
                        {"label": "Keep assumption", "description": "Continue with visual.plan"},
                        {"label": "Revise", "description": "Owner will supply a different composition"},
                    ],
                }
            ]
        }
        return ModelResponse(parts=[ToolCallPart("ask_user_question", args, tool_call_id="owner-q")])

    return FunctionModel(fake, model_name="fake-question-director")


def make_child_model(role: str):
    from pydantic_ai.models.function import FunctionModel

    async def fake(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        spec = extract_spec(messages)
        if _has_return(messages, "write_artifact"):
            attempt = await record_and_delay(f"child-{role}-final", spec.kind, slow_enable=False)
            db.finish_model_attempt(attempt)
            tool = info.output_tools[0]
            artifact = child_artifact(spec, env("SPIKE_RUN_ID"))
            return ModelResponse(parts=[ToolCallPart(tool.name, artifact.model_dump(mode="json"))])
        attempt = await record_and_delay(f"child-{role}", spec.kind)
        db.finish_model_attempt(attempt)
        artifact = child_artifact(spec, env("SPIKE_RUN_ID"))
        return ModelResponse(
            parts=[
                ToolCallPart(
                    "write_artifact",
                    {"artifact_kind": artifact.artifact_kind, "content": artifact.content},
                    tool_call_id=f"{spec.task_id}-write",
                )
            ]
        )

    return FunctionModel(fake, model_name=f"fake-{role}")


def plain_child_artifact(spec: ChildTaskSpec, extra: str = "") -> dict[str, Any]:
    return child_artifact(spec, extra).model_dump(mode="json")
