"""Pydantic AI agent runners for transcript cleanup, triage, planning, and card answers."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pydantic_ai import Agent, ModelRetry, RunContext, UnexpectedModelBehavior

from studio.director.config import (
    RuntimeModels,
    build_chat_model,
    build_model_settings,
    structured_output,
)
from studio.director.policy import GrantRefused, find_unmatched_quotes, validate_plan_tasks
from studio.director.prompts import (
    CARD_ANSWER_PROMPT,
    CLEAN_TRANSCRIPT_PROMPT,
    PLAN_SYSTEM_PROMPT,
    TRIAGE_SYSTEM_PROMPT,
)
from studio.director.schemas import (
    CardAnswerResponse,
    CleanTranscriptOut,
    DirectorPlan,
    RoundReview,
    TriagePlan,
)


class ModelRepairFailed(RuntimeError):
    """Raised in plain words when model output stays invalid after two repair attempts."""


def extract_usage(result: Any, model_name: str, step_name: str) -> dict[str, Any]:
    usage = getattr(result, "usage", None)
    return {
        "step": step_name,
        "model": model_name,
        "requests": int(getattr(usage, "requests", 0) or 0),
        "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
        "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
    }


async def run_clean_transcript(
    raw_text: str, models_cfg: RuntimeModels
) -> tuple[CleanTranscriptOut, dict[str, Any]]:
    model_name = models_cfg.task_model
    model = build_chat_model(model_name, models_cfg, role_hint="clean_transcript")
    agent = Agent(
        model,
        name="transcript_cleaner",
        system_prompt=CLEAN_TRANSCRIPT_PROMPT,
        output_type=structured_output(CleanTranscriptOut, model),
        model_settings=build_model_settings(effort="low", max_tokens=10240, timeout_s=180.0),
        retries=2,
    )
    try:
        res = await agent.run(f"Raw voice transcript:\n{raw_text}")
    except UnexpectedModelBehavior as exc:
        raise ModelRepairFailed("Could not clean the transcript after two attempts.") from exc
    return res.output, extract_usage(res, model_name, "clean_transcript")


async def run_triage(
    transcripts: Sequence[str],
    context_prompt: str,
    models_cfg: RuntimeModels,
) -> tuple[TriagePlan, dict[str, Any]]:
    model_name = models_cfg.director_model
    model = build_chat_model(model_name, models_cfg, role_hint="triage")
    agent: Agent[Sequence[str], TriagePlan] = Agent(
        model,
        name="director_triage",
        deps_type=Sequence[str],
        system_prompt=TRIAGE_SYSTEM_PROMPT,
        output_type=structured_output(TriagePlan, model),
        model_settings=build_model_settings(effort="low", max_tokens=10240, timeout_s=180.0),
        retries=2,
    )

    @agent.output_validator
    def _check_quotes(ctx: RunContext[Sequence[str]], out: TriagePlan) -> TriagePlan:
        bad = find_unmatched_quotes(out.items, ctx.deps)
        if bad:
            raise ModelRetry(
                f"Each item quote must appear verbatim in the transcript. Fix these quotes: {bad}"
            )
        return out

    try:
        res = await agent.run(context_prompt, deps=transcripts)
    except UnexpectedModelBehavior as exc:
        raise ModelRepairFailed(
            "Could not turn the note into valid triage items after two repairs."
        ) from exc
    return res.output, extract_usage(res, model_name, "triage")


async def run_director_plan(
    prompt: str,
    parent_caps: frozenset[str],
    max_depth: int,
    models_cfg: RuntimeModels,
) -> tuple[DirectorPlan, dict[str, Any]]:
    model_name = models_cfg.director_model
    model = build_chat_model(model_name, models_cfg, role_hint="plan")
    agent: Agent[tuple[frozenset[str], int], DirectorPlan] = Agent(
        model,
        name="director_plan",
        deps_type=tuple[frozenset[str], int],
        system_prompt=PLAN_SYSTEM_PROMPT,
        output_type=structured_output(DirectorPlan, model),
        model_settings=build_model_settings(effort="low", max_tokens=10240, timeout_s=180.0),
        retries=2,
    )

    last_refusal: list[GrantRefused] = []

    @agent.output_validator
    def _check_plan(ctx: RunContext[tuple[frozenset[str], int]], out: DirectorPlan) -> DirectorPlan:
        caps, depth_limit = ctx.deps
        try:
            validate_plan_tasks(out.tasks, caps, depth=1, max_depth=depth_limit)
        except GrantRefused as exc:
            last_refusal.append(exc)
            raise ModelRetry(str(exc)) from exc
        except Exception as exc:
            raise ModelRetry(str(exc)) from exc
        return out

    try:
        res = await agent.run(prompt, deps=(parent_caps, max_depth))
    except UnexpectedModelBehavior as exc:
        if last_refusal:
            raise last_refusal[-1] from exc
        raise ModelRepairFailed("Could not build a valid research plan after two repairs.") from exc
    return res.output, extract_usage(res, model_name, "plan")


async def run_round_review(
    prompt: str,
    parent_caps: frozenset[str],
    max_depth: int,
    models_cfg: RuntimeModels,
) -> tuple[RoundReview, dict[str, Any]]:
    model_name = models_cfg.director_model
    model = build_chat_model(model_name, models_cfg, role_hint="round_review")
    agent: Agent[tuple[frozenset[str], int], RoundReview] = Agent(
        model,
        name="director_round_review",
        deps_type=tuple[frozenset[str], int],
        system_prompt=PLAN_SYSTEM_PROMPT,
        output_type=structured_output(RoundReview, model),
        model_settings=build_model_settings(effort="low", max_tokens=12288, timeout_s=240.0),
        retries=2,
    )

    last_refusal: list[GrantRefused] = []

    @agent.output_validator
    def _check_round2(ctx: RunContext[tuple[frozenset[str], int]], out: RoundReview) -> RoundReview:
        if out.needs_more_research and out.tasks:
            caps, depth_limit = ctx.deps
            try:
                validate_plan_tasks(out.tasks, caps, depth=1, max_depth=depth_limit)
            except GrantRefused as exc:
                last_refusal.append(exc)
                raise ModelRetry(str(exc)) from exc
            except Exception as exc:
                raise ModelRetry(str(exc)) from exc
        return out

    try:
        res = await agent.run(prompt, deps=(parent_caps, max_depth))
    except UnexpectedModelBehavior as exc:
        if last_refusal:
            raise last_refusal[-1] from exc
        raise ModelRepairFailed(
            "Could not validate follow-up research tasks after two repairs."
        ) from exc
    return res.output, extract_usage(res, model_name, "round_review")


async def run_card_answer_agent(
    prompt: str, models_cfg: RuntimeModels
) -> tuple[CardAnswerResponse, dict[str, Any]]:
    model_name = models_cfg.director_model
    model = build_chat_model(model_name, models_cfg, role_hint="card_answer")
    agent = Agent(
        model,
        name="director_card_answer",
        system_prompt=CARD_ANSWER_PROMPT,
        output_type=structured_output(CardAnswerResponse, model),
        model_settings=build_model_settings(effort="low", max_tokens=2048),
        retries=2,
    )
    try:
        res = await agent.run(prompt)
    except UnexpectedModelBehavior as exc:
        raise ModelRepairFailed("Could not process card answer after two repairs.") from exc
    return res.output, extract_usage(res, model_name, "card_answer")
