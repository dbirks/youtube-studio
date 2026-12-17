"""Pydantic AI agent runners for child tasks, brief synthesis, and treatment judging."""

from __future__ import annotations

from typing import Any

from pydantic_ai import Agent, ModelRetry, RunContext, UnexpectedModelBehavior, UsageLimits
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.usage import RunUsage

from studio.director.agents import ModelRepairFailed, extract_usage
from studio.director.config import (
    RuntimeModels,
    build_chat_model,
    build_model_settings,
    structured_output,
)
from studio.director.prompts import (
    CHILD_TASK_SYSTEM_PROMPT,
    DISTINCTNESS_JUDGE_PROMPT,
    REPLACE_TREATMENT_PROMPT,
    SYNTHESIS_SYSTEM_PROMPT,
)
from studio.director.schemas import (
    DistinctnessJudgment,
    ExploreBrief,
    PlanTask,
    TreatmentReplacement,
    TreatmentSpec,
)
from studio.director.tools import ChildToolDeps, register_granted_tools


async def run_child_task_agent(
    spec: PlanTask,
    deps: ChildToolDeps,
    model_name: str,
    models_cfg: RuntimeModels,
) -> tuple[str, dict[str, Any]]:
    model = build_chat_model(model_name, models_cfg, role_hint=f"child:{spec.title}")
    agent: Agent[ChildToolDeps, str] = Agent(
        model,
        name="director_child_task",
        deps_type=ChildToolDeps,
        system_prompt=CHILD_TASK_SYSTEM_PROMPT,
        output_type=str,
        model_settings=build_model_settings(effort="low", max_tokens=8192, timeout_s=180.0),
        retries=2,
    )
    register_granted_tools(agent, deps.capabilities)
    prompt = (
        f"Task title: {spec.title}\n"
        f"Goal: {spec.goal}\n"
        f"Instructions: {spec.instructions}\n"
        f"Expected artifact: {spec.expected_artifact}\n"
        f"Granted capabilities: {sorted(deps.capabilities)}"
    )
    run_usage = RunUsage()
    try:
        res = await agent.run(
            prompt,
            deps=deps,
            usage_limits=UsageLimits(request_limit=14),
            usage=run_usage,
        )
    except UsageLimitExceeded:
        note_bits = [f"{n.get('title')}: {n.get('summary')}" for n in deps.notes]
        src_bits = [f"{s.get('url')}" for s in deps.fetched_sources]
        summary = (
            " ".join(note_bits)
            if note_bits
            else (
                "Collected primary sources ("
                + ", ".join(src_bits[:5])
                + ") before hitting tool-step budget."
                if src_bits
                else "Reached tool-step budget."
            )
        )
        return summary, {
            "step": f"task:{spec.title}",
            "model": model_name,
            "requests": int(run_usage.requests or 14),
            "input_tokens": int(run_usage.input_tokens or 0),
            "output_tokens": int(run_usage.output_tokens or 0),
        }
    except UnexpectedModelBehavior as exc:
        raise ModelRepairFailed(f"Task '{spec.title}' could not produce valid output.") from exc
    return res.output, extract_usage(res, model_name, f"task:{spec.title}")


async def run_explore_synthesis(
    prompt: str, models_cfg: RuntimeModels
) -> tuple[ExploreBrief, dict[str, Any]]:
    model_name = models_cfg.director_model
    model = build_chat_model(model_name, models_cfg, role_hint="synthesize")
    agent: Agent[None, ExploreBrief] = Agent(
        model,
        name="director_synthesize",
        system_prompt=SYNTHESIS_SYSTEM_PROMPT,
        output_type=structured_output(ExploreBrief, model),
        model_settings=build_model_settings(effort="low", max_tokens=20480, timeout_s=420.0),
        retries=2,
    )

    @agent.output_validator
    def _check_brief(ctx: RunContext[None], out: ExploreBrief) -> ExploreBrief:
        if len(out.treatments) != 4:
            raise ModelRetry("Exactly 4 treatments are required.")
        return out

    try:
        res = await agent.run(prompt)
    except UnexpectedModelBehavior as exc:
        raise ModelRepairFailed(
            "Could not build a valid research brief and 4 treatments after two repairs."
        ) from exc
    return res.output, extract_usage(res, model_name, "synthesize")


async def run_distinctness_judge(
    treatments: list[TreatmentSpec], models_cfg: RuntimeModels
) -> tuple[DistinctnessJudgment, dict[str, Any]]:
    """Separate model call that sees ONLY the 4 treatments."""
    model_name = models_cfg.director_model
    model = build_chat_model(model_name, models_cfg, role_hint="distinctness_judge")
    agent = Agent(
        model,
        name="treatment_distinctness_judge",
        system_prompt=DISTINCTNESS_JUDGE_PROMPT,
        output_type=structured_output(DistinctnessJudgment, model),
        model_settings=build_model_settings(effort="low", max_tokens=4096),
        retries=2,
    )
    rendered = "\n\n".join(
        f"Treatment {idx}:\n"
        f"  Title: {t.title}\n"
        f"  Mental model: {t.mental_model}\n"
        f"  Spatial representation: {t.spatial_representation}\n"
        f"  What moves and why: {t.what_moves_and_why}\n"
        f"  Where it breaks: {t.where_it_breaks}\n"
        f"  Viewer can predict: {t.viewer_can_predict}"
        for idx, t in enumerate(treatments)
    )
    try:
        res = await agent.run(f"Judge these 4 treatments:\n\n{rendered}")
    except UnexpectedModelBehavior as exc:
        raise ModelRepairFailed("Distinctness check failed after two repairs.") from exc
    return res.output, extract_usage(res, model_name, "distinctness_judge")


async def run_replace_treatment(
    goal: str,
    treatments: list[TreatmentSpec],
    replace_index: int,
    reason: str,
    models_cfg: RuntimeModels,
    facts_summary: str = "",
) -> tuple[TreatmentReplacement, dict[str, Any]]:
    model_name = models_cfg.director_model
    model = build_chat_model(model_name, models_cfg, role_hint="replace_treatment")
    agent = Agent(
        model,
        name="director_replace_treatment",
        system_prompt=REPLACE_TREATMENT_PROMPT.format(replace_index=replace_index),
        output_type=structured_output(TreatmentReplacement, model),
        model_settings=build_model_settings(effort="low", max_tokens=8192, timeout_s=180.0),
        retries=2,
    )
    existing = "\n\n".join(
        f"Treatment {idx}: {t.title} — {t.mental_model} | {t.spatial_representation}"
        for idx, t in enumerate(treatments)
    )
    facts_block = f"Verified findings:\n{facts_summary}\n\n" if facts_summary else ""
    prompt = (
        f"Topic goal: {goal}\n"
        f"{facts_block}"
        f"Replace index: {replace_index}\n"
        f"Overlap reason: {reason}\n\n"
        f"Current treatments:\n{existing}"
    )
    try:
        res = await agent.run(prompt)
    except UnexpectedModelBehavior as exc:
        raise ModelRepairFailed(
            "Could not replace overlapping treatment after two repairs."
        ) from exc
    return res.output, extract_usage(res, model_name, "replace_treatment")
