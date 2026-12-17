"""Pydantic AI agent runners for child tasks, brief synthesis, and treatment judging."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from pydantic_ai import Agent, ModelRetry, RunContext, UnexpectedModelBehavior, UsageLimits
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.usage import RunUsage

from studio.director.agents import (
    ModelRepairFailed,
    extract_usage,
    log_and_record_model_failure,
    run_agent_execute,
    run_agent_timed,
)
from studio.director.config import (
    RuntimeModels,
    build_chat_model,
    build_model_settings,
    structured_output,
)
from studio.director.policy import find_meta_work_text
from studio.director.prompts import (
    CHILD_TASK_SYSTEM_PROMPT,
    DISTINCTNESS_JUDGE_PROMPT,
    REPAIR_GROUNDING_PROMPT,
    REPLACE_TREATMENT_PROMPT,
    SYNTHESIS_SYSTEM_PROMPT,
)
from studio.director.schemas import (
    ClaimProposal,
    DistinctnessJudgment,
    ExploreBrief,
    GroundingRepairOut,
    MentalObjectSpec,
    PlanTask,
    TreatmentReplacement,
    TreatmentSpec,
)
from studio.director.tools import ChildToolDeps, register_granted_tools

logger = logging.getLogger("studio.director.agents_explore")


def _treatment_texts(t: TreatmentSpec) -> list[str]:
    return [
        t.title,
        t.mental_model,
        t.spatial_representation,
        t.what_moves_and_why,
        t.where_it_breaks,
        t.viewer_can_predict,
    ]


def _mental_object_texts(mo: MentalObjectSpec) -> list[str]:
    return [
        mo.summary,
        mo.mechanism,
        mo.picture,
        *mo.maps_to,
        *mo.breaks_at,
        *mo.viewer_can_predict,
    ]


async def run_child_task_agent(
    spec: PlanTask,
    deps: ChildToolDeps,
    model_name: str,
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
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
    t0 = time.monotonic()
    step_name = f"task:{spec.title}"
    try:
        res = await run_agent_execute(
            agent,
            prompt,
            usage=run_usage,
            deps=deps,
            usage_limits=UsageLimits(request_limit=14),
        )
    except asyncio.CancelledError:
        elapsed_s = time.monotonic() - t0
        logger.info(
            "Child task cancelled: step=%s model=%s elapsed=%.2fs",
            step_name,
            model_name,
            elapsed_s,
        )
        raise
    except UsageLimitExceeded:
        elapsed_s = time.monotonic() - t0
        logger.warning(
            "Child task reached request limit: step=%s model=%s elapsed=%.2fs in=%d out=%d",
            step_name,
            model_name,
            elapsed_s,
            int(run_usage.input_tokens or 0),
            int(run_usage.output_tokens or 0),
        )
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
            "step": step_name,
            "model": model_name,
            "requests": int(run_usage.requests or 14),
            "input_tokens": int(run_usage.input_tokens or 0),
            "output_tokens": int(run_usage.output_tokens or 0),
            "elapsed_s": round(elapsed_s, 3),
        }
    except UnexpectedModelBehavior as exc:
        elapsed_s = time.monotonic() - t0
        await log_and_record_model_failure(
            step_name=step_name,
            model_name=model_name,
            elapsed_s=elapsed_s,
            exc=exc,
            failure_ctx=failure_ctx,
        )
        raise ModelRepairFailed(
            f"Task '{spec.title}' could not produce valid output "
            f"(model={model_name}, elapsed={elapsed_s:.2f}s)."
        ) from exc
    except Exception as exc:
        elapsed_s = time.monotonic() - t0
        await log_and_record_model_failure(
            step_name=step_name,
            model_name=model_name,
            elapsed_s=elapsed_s,
            exc=exc,
            failure_ctx=failure_ctx,
        )
        raise
    elapsed_s = time.monotonic() - t0
    return res.output, extract_usage(
        res, model_name, step_name, elapsed_s=elapsed_s, run_usage=run_usage
    )


async def run_explore_synthesis(
    prompt: str,
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[ExploreBrief, dict[str, Any]]:
    model_name = models_cfg.director_model
    model = build_chat_model(model_name, models_cfg, role_hint="synthesize")
    agent: Agent[None, ExploreBrief] = Agent(
        model,
        name="director_synthesize",
        system_prompt=SYNTHESIS_SYSTEM_PROMPT,
        output_type=structured_output(ExploreBrief, model),
        model_settings=build_model_settings(effort="low", max_tokens=32768, timeout_s=420.0),
        retries=2,
    )

    @agent.output_validator
    def _check_brief(ctx: RunContext[None], out: ExploreBrief) -> ExploreBrief:
        if len(out.treatments) != 4:
            raise ModelRetry("Exactly 4 treatments are required.")
        texts = _mental_object_texts(out.mental_object)
        for tr in out.treatments:
            texts.extend(_treatment_texts(tr))
        meta = find_meta_work_text(texts)
        if meta:
            raise ModelRetry(
                "Remove meta-work/planning text and describe only the subject: " + "; ".join(meta)
            )
        return out

    res, usage = await run_agent_timed(
        agent,
        prompt,
        step_name="synthesize",
        model_name=model_name,
        repair_message="Could not build a valid research brief and 4 treatments after two repairs.",
        failure_ctx=failure_ctx,
    )
    return res.output, usage


async def run_distinctness_judge(
    treatments: list[TreatmentSpec],
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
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
    res, usage = await run_agent_timed(
        agent,
        f"Judge these 4 treatments:\n\n{rendered}",
        step_name="distinctness_judge",
        model_name=model_name,
        repair_message="Distinctness check failed after two repairs.",
        failure_ctx=failure_ctx,
    )
    return res.output, usage


async def run_replace_treatment(
    goal: str,
    treatments: list[TreatmentSpec],
    replace_index: int,
    reason: str,
    models_cfg: RuntimeModels,
    *,
    mental_object: MentalObjectSpec | None = None,
    claims: list[ClaimProposal] | None = None,
    evidence_context: str = "",
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[TreatmentReplacement, dict[str, Any]]:
    model_name = models_cfg.director_model
    model = build_chat_model(model_name, models_cfg, role_hint="replace_treatment")
    agent: Agent[int, TreatmentReplacement] = Agent(
        model,
        name="director_replace_treatment",
        deps_type=int,
        system_prompt=REPLACE_TREATMENT_PROMPT.format(replace_index=replace_index),
        output_type=structured_output(TreatmentReplacement, model),
        model_settings=build_model_settings(effort="low", max_tokens=8192, timeout_s=180.0),
        retries=2,
    )

    @agent.output_validator
    def _check_replacement(ctx: RunContext[int], out: TreatmentReplacement) -> TreatmentReplacement:
        out.replace_index = ctx.deps
        meta = find_meta_work_text(_treatment_texts(out.treatment))
        if meta:
            raise ModelRetry(
                "Replacement talks about the work instead of the subject; remove: "
                + "; ".join(meta)
            )
        return out

    existing = "\n\n".join(
        f"Treatment {idx}: {t.title} — {t.mental_model} | {t.spatial_representation}"
        for idx, t in enumerate(treatments)
    )
    mo_block = (
        f"Mental object:\n{json.dumps(mental_object.model_dump(), indent=1)}\n\n"
        if mental_object is not None
        else ""
    )
    claims_block = (
        "Claims:\n"
        + "\n".join(f"- {c.text}" + (f" (quote: {c.quote})" if c.quote else "") for c in claims)
        + "\n\n"
        if claims
        else ""
    )
    ev_block = (
        f"Evidence from tasks and sources:\n{evidence_context}\n\n" if evidence_context else ""
    )
    prompt = (
        f"Topic goal: {goal}\n\n"
        f"{mo_block}"
        f"{claims_block}"
        f"{ev_block}"
        f"Replace index: {replace_index}\n"
        f"Overlap reason: {reason}\n\n"
        f"Current treatments:\n{existing}"
    )
    res, usage = await run_agent_timed(
        agent,
        prompt,
        step_name="replace_treatment",
        model_name=model_name,
        repair_message="Could not replace overlapping treatment after two repairs.",
        failure_ctx=failure_ctx,
        deps=replace_index,
    )
    return res.output, usage


async def run_repair_grounding(
    prompt: str,
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[GroundingRepairOut, dict[str, Any]]:
    model_name = models_cfg.director_model
    model = build_chat_model(model_name, models_cfg, role_hint="repair_grounding")
    agent: Agent[None, GroundingRepairOut] = Agent(
        model,
        name="director_repair_grounding",
        system_prompt=REPAIR_GROUNDING_PROMPT,
        output_type=structured_output(GroundingRepairOut, model),
        model_settings=build_model_settings(effort="low", max_tokens=24576, timeout_s=300.0),
        retries=1,
    )

    @agent.output_validator
    def _check_repaired(ctx: RunContext[None], out: GroundingRepairOut) -> GroundingRepairOut:
        if len(out.treatments) != 4:
            raise ModelRetry("Exactly 4 treatments are required.")
        texts = _mental_object_texts(out.mental_object)
        for tr in out.treatments:
            texts.extend(_treatment_texts(tr))
        meta = find_meta_work_text(texts)
        if meta:
            raise ModelRetry("Remove meta-work/planning text: " + "; ".join(meta))
        return out

    res, usage = await run_agent_timed(
        agent,
        prompt,
        step_name="repair_grounding",
        model_name=model_name,
        repair_message="Could not repair ungrounded details after one attempt.",
        failure_ctx=failure_ctx,
    )
    return res.output, usage
