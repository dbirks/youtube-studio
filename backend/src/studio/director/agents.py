"""Pydantic AI agent runners for transcript cleanup, triage, planning, and card answers."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Sequence
from typing import Any, cast

import httpx
from pydantic_ai import Agent, ModelRetry, RunContext, UnexpectedModelBehavior
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RunUsage

from studio.director.config import (
    RuntimeModels,
    build_chat_model,
    build_model_settings,
    min_timeout_for_budget,
    run_with_model_resilience,
    structured_output,
)
from studio.director.db_work import record_model_failure
from studio.director.policy import (
    GrantRefused,
    find_owner_name_refs,
    find_unmatched_quotes,
    owner_refs_in_plan,
    validate_plan_tasks,
)
from studio.director.prompts import (
    CARD_ANSWER_PROMPT,
    CLEAN_TRANSCRIPT_PROMPT,
    GUIDANCE_GROUPING_PROMPT,
    PLAN_SYSTEM_PROMPT,
    QUESTION_CHECK_PROMPT,
    TRIAGE_SYSTEM_PROMPT,
)
from studio.director.schemas import (
    CardAnswerResponse,
    CleanTranscriptOut,
    DirectorPlan,
    GuidanceGrouping,
    QuestionCheck,
    RoundReview,
    TriagePlan,
    TriageQuestion,
)
from studio.voice.glossary import Glossary

logger = logging.getLogger("studio.director.agents")


class ModelRepairFailed(RuntimeError):
    """Raised in plain words when model output stays invalid after repair attempts."""


_OWNER_NAME_RETRY = (
    "The owner's name appears in text the owner reads. "
    "Remove it from the reply and from every title, goal, "
    "assumption, and question field, and rewrite those sentences: speak to "
    "the owner as 'you' only about what they asked or should decide, and "
    "describe the subject itself plainly, never as the owner's."
)


def extract_usage(
    result: Any,
    model_name: str,
    step_name: str,
    *,
    elapsed_s: float | None = None,
    run_usage: RunUsage | None = None,
) -> dict[str, Any]:
    usage = getattr(result, "usage", None)
    if usage is None or (
        int(getattr(usage, "input_tokens", 0) or 0) == 0
        and int(getattr(usage, "output_tokens", 0) or 0) == 0
        and run_usage is not None
    ):
        usage = run_usage
    out: dict[str, Any] = {
        "step": step_name,
        "model": model_name,
        "requests": int(getattr(usage, "requests", 0) or 0),
        "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
        "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
    }
    if elapsed_s is not None:
        out["elapsed_s"] = round(elapsed_s, 3)
    return out


def _is_timeout_error(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException)):
        return True
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    return "timeout" in name or "timed out" in msg


def _is_transient_model_error(exc: BaseException) -> bool:
    """True when retrying the same call could plausibly succeed."""
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    return (
        "connection" in name
        or "ratelimit" in name
        or "429" in msg
        or "at capacity" in name
        or "token limit" in msg
        or "context length" in msg
        or "connection error" in msg
        or "readerror" in name
        or "remoteprotocolerror" in name
    )


async def log_and_record_model_failure(
    *,
    step_name: str,
    model_name: str,
    elapsed_s: float,
    exc: BaseException,
    failure_ctx: dict[str, Any] | None = None,
) -> None:
    timed_out = _is_timeout_error(exc)
    kind = "timed out" if timed_out else "failed"
    logger.error(
        "Model call %s: step=%s model=%s elapsed=%.2fs error=%s: %s",
        kind,
        step_name,
        model_name,
        elapsed_s,
        type(exc).__name__,
        exc,
    )
    if failure_ctx and failure_ctx.get("database_url") and failure_ctx.get("run_id"):
        await asyncio.to_thread(
            record_model_failure,
            failure_ctx["database_url"],
            run_id=failure_ctx["run_id"],
            project_id=failure_ctx.get("project_id"),
            task_id=failure_ctx.get("task_id"),
            step_name=step_name,
            model_name=model_name,
            elapsed_s=elapsed_s,
            error_type=type(exc).__name__,
            error=str(exc) or type(exc).__name__,
            timed_out=timed_out,
        )


#: A model answer that brings nothing new for this long is given up.
STREAM_SILENCE_S = 300.0


class ModelConnectionStalled(ConnectionError):
    """The answer stopped in the middle and nothing more came."""


async def read_model_stream(node: Any, run_ctx: Any) -> None:
    """Read one model answer to its end, and never wait for ever.

    Seen on 2026-12-17: the connection was gone while the library still waited for the rest of
    the answer. Its own time limit did not apply, and the project stayed "researching".
    """
    try:
        async with asyncio.timeout(STREAM_SILENCE_S) as limit:
            async with node.stream(run_ctx) as stream:
                async for _ev in stream:
                    limit.reschedule(asyncio.get_running_loop().time() + STREAM_SILENCE_S)
    except TimeoutError as exc:
        if not limit.expired():
            raise
        raise ModelConnectionStalled(
            f"connection error: the model sent nothing for {STREAM_SILENCE_S:.0f} s"
        ) from exc


async def run_agent_execute(
    agent: Agent[Any, Any],
    prompt: str,
    *,
    usage: RunUsage,
    **run_kwargs: Any,
) -> Any:
    """Stream OpenAIChatModel requests to avoid proxy idle 504s while keeping retries/tools."""
    if isinstance(agent.model, OpenAIChatModel):
        async with agent.iter(prompt, usage=usage, **run_kwargs) as agent_run:
            async for node in agent_run:
                if Agent.is_model_request_node(node):
                    await read_model_stream(node, agent_run.ctx)
        return agent_run.result
    return await agent.run(prompt, usage=usage, **run_kwargs)


def _model_settings_budget(agent: Agent[Any, Any]) -> int | None:
    """The completion budget the agent's model settings carry, if any."""
    settings = getattr(agent, "model_settings", None)
    if isinstance(settings, dict):
        value = settings.get("max_tokens")
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return None


def _apply_model_budget(agent: Agent[Any, Any], budget: int) -> None:
    """Point the agent's model settings at a new completion budget.

    The timeout must cover writing the larger budget too, or a healthy answer is
    cut off mid-write and the cut-off is paid for again on every retry.
    """
    current = agent.model_settings
    settings: ModelSettings = (
        cast(ModelSettings, dict(current)) if isinstance(current, dict) else {}
    )
    settings["max_tokens"] = budget
    timeout = settings.get("timeout")
    needed = min_timeout_for_budget(budget)
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout < needed:
        settings["timeout"] = needed
    agent.model_settings = settings


async def run_agent_timed(
    agent: Agent[Any, Any],
    prompt: str,
    *,
    step_name: str,
    model_name: str,
    repair_message: str,
    failure_ctx: dict[str, Any] | None = None,
    last_refusal: list[GrantRefused] | None = None,
    **run_kwargs: Any,
) -> tuple[Any, dict[str, Any]]:
    """Run *agent* with timing, RunUsage tracking, and failure/timeout logging to log and run.

    The one place every director model call goes through, so the resilience lives
    here and not per call site: a reasoning-starved answer (the whole budget spent
    thinking, no output) is retried with double the budget (x2, x4, capped), and a
    busy backend (429 "backend at capacity", 503/5xx) is waited out with exponential
    backoff honouring Retry-After. A failure is logged and recorded only when both
    defences give up, so a capacity wait is not counted as a model failure.
    """
    run_usage = RunUsage()
    t0 = time.monotonic()

    async def call(budget: int | None) -> Any:
        if budget is not None and _model_settings_budget(agent) != budget:
            _apply_model_budget(agent, budget)
        return await run_agent_execute(agent, prompt, usage=run_usage, **run_kwargs)

    try:
        res = await run_with_model_resilience(
            call, budget=_model_settings_budget(agent), step=step_name, logger=logger
        )
    except asyncio.CancelledError:
        elapsed_s = time.monotonic() - t0
        logger.info(
            "Model call cancelled: step=%s model=%s elapsed=%.2fs",
            step_name,
            model_name,
            elapsed_s,
        )
        raise
    except UnexpectedModelBehavior as exc:
        elapsed_s = time.monotonic() - t0
        await log_and_record_model_failure(
            step_name=step_name,
            model_name=model_name,
            elapsed_s=elapsed_s,
            exc=exc,
            failure_ctx=failure_ctx,
        )
        if last_refusal:
            raise last_refusal[-1] from exc
        raise ModelRepairFailed(
            f"{repair_message} (model={model_name}, elapsed={elapsed_s:.2f}s)"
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
    return res, extract_usage(res, model_name, step_name, elapsed_s=elapsed_s, run_usage=run_usage)


def apply_heard_as_replacements(text: str, glossary: Glossary | None) -> str:
    """Deterministically replace exact ``heard_as`` spellings with the written term.

    Runs before the cleanup model sees the transcript: an exact, whole-phrase,
    case-insensitive match of a reviewed mishearing (``'in graham'``) is that
    term (``'Engram'``), so the model cannot 'correct' it into a different
    known name. A heard_as phrase that is itself another term's written form
    (``'n-gram'`` is a real term, not a mishearing of Engram) is never
    replaced. Longer phrases are applied first so a longer hearing wins over
    one of its own prefixes.
    """
    if glossary is None or not text:
        return text
    written_forms = {entry.written.strip().casefold() for entry in glossary.entries}
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for entry in glossary.entries:
        own = entry.written.strip().casefold()
        for heard in entry.heard_as:
            phrase = " ".join(heard.split())
            if not phrase or phrase.casefold() in seen:
                continue
            # A heard_as that is another term's written form stays untouched;
            # the entry's own writing may appear lowercase (ASR writes 'engram').
            if phrase.casefold() in written_forms and phrase.casefold() != own:
                continue
            seen.add(phrase.casefold())
            pairs.append((phrase, entry.written))
    pairs.sort(key=lambda pair: (-len(pair[0]), pair[0]))
    for phrase, written in pairs:
        pattern = re.compile(
            r"(?<![\w'\u2019-])" + re.escape(phrase) + r"(?![\w'\u2019-])", re.IGNORECASE
        )
        text = pattern.sub(written, text)
    return text


def _clean_user_prompt(raw_text: str, glossary: Glossary | None, project_context: str) -> str:
    """User prompt for cleanup: vocabulary context first, transcript last."""
    parts: list[str] = []
    if glossary is not None and len(glossary):
        lines = []
        for entry in glossary.entries:
            heard = ", ".join(entry.heard_as)
            suffix = f" (also heard as: {heard})" if heard else ""
            lines.append(f"- {entry.written}{suffix}")
        parts.append("Project vocabulary, the terms in force:\n" + "\n".join(lines))
    context = project_context.strip()
    if context:
        parts.append("Context about what the note is about:\n" + context)
    parts.append(f"Raw voice transcript:\n{raw_text}")
    return "\n\n".join(parts)


async def run_clean_transcript(
    raw_text: str,
    models_cfg: RuntimeModels,
    *,
    glossary: Glossary | None = None,
    project_context: str = "",
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[CleanTranscriptOut, dict[str, Any]]:
    """Clean the transcript, keeping the project's words.

    *glossary* terms and *project_context* ride along so the model knows which
    words this project uses; exact ``heard_as`` mishearings are replaced
    deterministically before the model call (see :func:`apply_heard_as_replacements`).
    """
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
    raw_text = apply_heard_as_replacements(raw_text, glossary)
    res, usage = await run_agent_timed(
        agent,
        _clean_user_prompt(raw_text, glossary, project_context),
        step_name="clean_transcript",
        model_name=model_name,
        repair_message="Could not clean the transcript after two attempts.",
        failure_ctx=failure_ctx,
    )
    return res.output, usage


async def run_triage(
    transcripts: Sequence[str],
    context_prompt: str,
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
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
        owner_bad = owner_refs_in_plan(out)
        if owner_bad:
            raise ModelRetry(f"{_OWNER_NAME_RETRY} Offending fields: {owner_bad}")
        return out

    res, usage = await run_agent_timed(
        agent,
        context_prompt,
        step_name="triage",
        model_name=model_name,
        repair_message="Could not turn the note into valid triage items after two repairs.",
        failure_ctx=failure_ctx,
        deps=transcripts,
    )
    return res.output, usage


async def run_question_check(
    note_text: str,
    question: TriageQuestion,
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[QuestionCheck, dict[str, Any]]:
    """Second check with the note beside one proposed question: is it needed?"""
    model_name = models_cfg.task_model
    model = build_chat_model(model_name, models_cfg, role_hint="question_check")
    agent = Agent(
        model,
        name="question_check",
        system_prompt=QUESTION_CHECK_PROMPT,
        output_type=structured_output(QuestionCheck, model),
        model_settings=build_model_settings(effort="low", max_tokens=2048),
        retries=2,
    )
    prompt = f"Owner note:\n{note_text}\n\nProposed question:\n{question.model_dump_json(indent=2)}"
    res, usage = await run_agent_timed(
        agent,
        prompt,
        step_name="question_check",
        model_name=model_name,
        repair_message="Could not check the proposed question after two repairs.",
        failure_ctx=failure_ctx,
    )
    return res.output, usage


def _plan_tasks_owner_refs(tasks: Sequence[Any]) -> list[str]:
    bad: list[str] = []
    for task in tasks:
        for field in (task.title, task.goal, task.instructions, task.expected_artifact):
            if find_owner_name_refs(field or ""):
                bad.append(field)
    return bad


async def run_director_plan(
    prompt: str,
    parent_caps: frozenset[str],
    max_depth: int,
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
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
        owner_bad = _plan_tasks_owner_refs(out.tasks)
        if owner_bad:
            raise ModelRetry(f"{_OWNER_NAME_RETRY} Offending fields: {owner_bad}")
        return out

    res, usage = await run_agent_timed(
        agent,
        prompt,
        step_name="plan",
        model_name=model_name,
        repair_message="Could not build a valid research plan after two repairs.",
        failure_ctx=failure_ctx,
        last_refusal=last_refusal,
        deps=(parent_caps, max_depth),
    )
    return res.output, usage


async def run_round_review(
    prompt: str,
    parent_caps: frozenset[str],
    max_depth: int,
    models_cfg: RuntimeModels,
    *,
    require_gap_plan: bool = False,
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[RoundReview, dict[str, Any]]:
    model_name = models_cfg.director_model
    model = build_chat_model(model_name, models_cfg, role_hint="round_review")
    agent: Agent[tuple[frozenset[str], int, bool], RoundReview] = Agent(
        model,
        name="director_round_review",
        deps_type=tuple[frozenset[str], int, bool],
        system_prompt=PLAN_SYSTEM_PROMPT,
        output_type=structured_output(RoundReview, model),
        model_settings=build_model_settings(effort="low", max_tokens=12288, timeout_s=240.0),
        retries=2,
    )

    last_refusal: list[GrantRefused] = []

    @agent.output_validator
    def _check_round2(
        ctx: RunContext[tuple[frozenset[str], int, bool]], out: RoundReview
    ) -> RoundReview:
        caps, depth_limit, must_replan = ctx.deps
        if must_replan and (not out.needs_more_research or not out.tasks):
            raise ModelRetry(
                "One or more Round 1 tasks ended partial or failed. Set "
                "needs_more_research=True and propose at least one follow-up task for the gap."
            )
        if out.needs_more_research and out.tasks:
            try:
                validate_plan_tasks(out.tasks, caps, depth=1, max_depth=depth_limit)
            except GrantRefused as exc:
                last_refusal.append(exc)
                raise ModelRetry(str(exc)) from exc
            except Exception as exc:
                raise ModelRetry(str(exc)) from exc
            owner_bad = _plan_tasks_owner_refs(out.tasks)
            if owner_bad:
                raise ModelRetry(f"{_OWNER_NAME_RETRY} Offending fields: {owner_bad}")
        return out

    res, usage = await run_agent_timed(
        agent,
        prompt,
        step_name="round_review",
        model_name=model_name,
        repair_message="Could not validate follow-up research tasks after two repairs.",
        failure_ctx=failure_ctx,
        last_refusal=last_refusal,
        deps=(parent_caps, max_depth, require_gap_plan),
    )
    return res.output, usage


async def run_card_answer_agent(
    prompt: str,
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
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

    @agent.output_validator
    def _check_card_answer(out: CardAnswerResponse) -> CardAnswerResponse:
        owner_bad = [
            field
            for field in (out.reply_text, out.corrected_assumption, out.follow_up_goal or "")
            if find_owner_name_refs(field)
        ]
        if owner_bad:
            raise ModelRetry(f"{_OWNER_NAME_RETRY} Offending fields: {owner_bad}")
        return out

    res, usage = await run_agent_timed(
        agent,
        prompt,
        step_name="card_answer",
        model_name=model_name,
        repair_message="Could not process card answer after two repairs.",
        failure_ctx=failure_ctx,
    )
    return res.output, usage


async def run_guidance_grouping(
    remarks_prompt: str,
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[GuidanceGrouping, dict[str, Any]]:
    """Group stored remarks by repeated wish; the code verifies counts and quotes."""
    model_name = models_cfg.director_model
    model = build_chat_model(model_name, models_cfg, role_hint="guidance_grouping")
    agent: Agent[str, GuidanceGrouping] = Agent(
        model,
        name="guidance_grouping",
        system_prompt=GUIDANCE_GROUPING_PROMPT,
        output_type=structured_output(GuidanceGrouping, model),
        model_settings=build_model_settings(effort="low", max_tokens=8192, timeout_s=180.0),
        retries=2,
    )
    res, usage = await run_agent_timed(
        agent,
        remarks_prompt,
        step_name="guidance_grouping",
        model_name=model_name,
        repair_message="Could not group the remarks by repeated wish after two repairs.",
        failure_ctx=failure_ctx,
    )
    return res.output, usage
