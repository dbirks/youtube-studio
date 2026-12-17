"""Pydantic AI agent runners for child tasks, brief synthesis, and treatment judging."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import random
import time
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry, RunContext, UnexpectedModelBehavior, UsageLimits
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.usage import RunUsage
from sqlalchemy import text

from studio.director.agents import (
    ModelConnectionStalled,
    ModelRepairFailed,
    extract_usage,
    log_and_record_model_failure,
    read_model_stream,
    run_agent_timed,
)
from studio.director.claims import _format_locator, verify_quote_in_sources
from studio.director.config import (
    RuntimeModels,
    build_chat_model,
    build_model_settings,
    structured_output,
)
from studio.director.db import det_uuid, get_sync_engine
from studio.director.db_ops import save_artifact
from studio.director.policy import find_meta_work_text, plain_style, verify_calculation
from studio.director.prompts import (
    CHILD_TASK_SYSTEM_PROMPT,
    DISTINCTNESS_JUDGE_PROMPT,
    LIMIT_FALLBACK_PROMPT,
    MO_GRADER_PROMPT,
    MO_READER_PROMPT,
    MO_REWRITE_PROMPT,
    REPAIR_GROUNDING_PROMPT,
    REPLACE_TREATMENT_PROMPT,
    SYNTHESIS_SYSTEM_PROMPT,
)
from studio.director.schemas import (
    ClaimProposal,
    DistinctnessJudgment,
    EngineerComprehension,
    FallbackExtractionOut,
    GroundingRepairOut,
    MentalObjectGrade,
    MentalObjectRewrite,
    MentalObjectSpec,
    PlanTask,
    TreatmentReplacement,
    TreatmentSpec,
)
from studio.director.tools import ChildToolDeps, _excerpt_matching_lines, register_granted_tools
from studio.research import wrap_untrusted

logger = logging.getLogger("studio.director.agents_explore")


def _is_transient_model_error(exc: BaseException) -> bool:
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    return (
        "connection" in name
        or "ratelimit" in name
        or "429" in msg
        or "at capacity" in msg
        or "connection error" in msg
        or "readerror" in name
        or "remoteprotocolerror" in name
    )


async def _run_agent_timed_with_retry(
    agent: Agent[Any, Any],
    prompt: str,
    *,
    step_name: str,
    model_name: str,
    repair_message: str,
    failure_ctx: dict[str, Any] | None = None,
    max_retries: int = 2,
    **run_kwargs: Any,
) -> tuple[Any, dict[str, Any]]:
    for attempt in range(max_retries + 1):
        try:
            return await run_agent_timed(
                agent,
                prompt,
                step_name=step_name,
                model_name=model_name,
                repair_message=repair_message,
                failure_ctx=failure_ctx if attempt == max_retries else None,
                **run_kwargs,
            )
        except Exception as exc:
            if _is_transient_model_error(exc) and attempt < max_retries:
                delay_s = 4.0 * (attempt + 1) + random.uniform(0.5, 2.5)
                logger.warning(
                    "Transient error on %s (%s): %s; retrying in %.1fs (%d/%d)",
                    step_name,
                    model_name,
                    type(exc).__name__,
                    delay_s,
                    attempt + 1,
                    max_retries,
                )
                await asyncio.sleep(delay_s)
                continue
            raise
    raise RuntimeError("unreachable")  # pragma: no cover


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


_PAGE_READ_TOOLS = frozenset({"fetch_url", "read_source_lines"})


def _prune_noted_page_text(messages: list[ModelMessage]) -> None:
    """Keep older fetch_url/read_source_lines text out of history once save_note ran."""
    last_note_idx = -1
    for idx, msg in enumerate(messages):
        for part in getattr(msg, "parts", ()):
            if isinstance(part, (ToolCallPart, ToolReturnPart)) and part.tool_name == "save_note":
                last_note_idx = idx
    if last_note_idx <= 0:
        return
    for idx in range(last_note_idx):
        msg = messages[idx]
        if not isinstance(msg, ModelRequest):
            continue
        new_parts = []
        changed = False
        for part in msg.parts:
            if (
                isinstance(part, ToolReturnPart)
                and part.tool_name in _PAGE_READ_TOOLS
                and len(str(part.content)) > 450
            ):
                stub = (
                    f"[Earlier {part.tool_name} page text omitted from history after notes were "
                    "saved; call read_source_lines(source_url=...) if you need exact lines again.]"
                )
                new_parts.append(dataclasses.replace(part, content=stub))
                changed = True
            else:
                new_parts.append(part)
        if changed:
            messages[idx] = dataclasses.replace(msg, parts=new_parts)


def _inject_budget_warning(messages: list[ModelMessage], remaining: int) -> None:
    """Tell the model once before the limit to stop reading and write its findings."""
    notice = (
        f"Budget notice: only {remaining} model steps left. Stop searching or fetching new "
        "pages right now. Call save_note and propose_claim with your findings and exact "
        "verbatim quotes from what you already read, then write your final summary."
    )
    for msg in reversed(messages):
        if isinstance(msg, ModelRequest):
            parts = list(msg.parts)
            parts.append(UserPromptPart(content=notice))
            idx = messages.index(msg)
            messages[idx] = dataclasses.replace(msg, parts=parts)
            return
    messages.append(ModelRequest(parts=[UserPromptPart(content=notice)]))


def _load_fetched_source_excerpts(spec: PlanTask, deps: ChildToolDeps) -> list[str]:
    """Load stored source texts for *deps.fetched_sources*, choosing parts by goal words."""
    urls = list(
        dict.fromkeys(str(s.get("url") or "") for s in deps.fetched_sources if s.get("url"))
    )
    if not urls:
        return []
    rows_by_url: dict[str, tuple[str, str]] = {}
    if deps.project_id is not None:
        eng = get_sync_engine(deps.database_url)
        with eng.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT title, url, content_text FROM source "
                        "WHERE project_id = :pid ORDER BY created_at ASC"
                    ),
                    {"pid": deps.project_id},
                )
                .mappings()
                .all()
            )
        for r in rows:
            rows_by_url[str(r["url"])] = (str(r["title"] or r["url"]), str(r["content_text"] or ""))
    for u, txt in deps.fetched_source_texts.items():
        if u not in rows_by_url:
            rows_by_url[u] = (u, txt)

    query = f"{spec.title} {spec.goal} {spec.instructions}"
    blocks: list[str] = []
    for url in urls[:8]:
        title, full = rows_by_url.get(url, (url, ""))
        if not full:
            continue
        is_small_cfg = url.lower().endswith(".json") and len(full) <= 16000
        if len(full) <= 8000 or is_small_cfg:
            excerpt = full
        else:
            head = full[:900]
            matched = _excerpt_matching_lines(
                full, query, max_chars=4800, include_line_numbers=False
            )
            excerpt = f"{head}\n...\n{matched}"
        wrapped, _ = wrap_untrusted(excerpt, source=url)
        blocks.append(f"Source: {title} ({url})\n{wrapped}")
    return blocks


async def _run_limit_fallback_extraction(
    spec: PlanTask,
    deps: ChildToolDeps,
    model_name: str,
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[FallbackExtractionOut, dict[str, Any]]:
    """One separate tool-less call that writes findings with exact quotes from fetched pages."""
    source_blocks = await asyncio.to_thread(_load_fetched_source_excerpts, spec, deps)
    if not source_blocks:
        raise RuntimeError("No fetched source text available for fallback extraction")

    model = build_chat_model(model_name, models_cfg, role_hint=f"child_fallback:{spec.title}")
    agent: Agent[None, FallbackExtractionOut] = Agent(
        model,
        name="director_child_fallback",
        system_prompt=LIMIT_FALLBACK_PROMPT,
        output_type=structured_output(FallbackExtractionOut, model),
        model_settings=build_model_settings(effort="low", max_tokens=24576, timeout_s=300.0),
        retries=1,
    )
    prior_notes = (
        "Notes already saved earlier in this task:\n" + json.dumps(deps.notes, indent=1) + "\n\n"
        if deps.notes
        else ""
    )
    prompt = (
        f"Task title: {spec.title}\n"
        f"Goal: {spec.goal}\n"
        f"Instructions: {spec.instructions}\n\n"
        f"{prior_notes}"
        "Fetched source texts (copy exact verbatim quotes from here):\n\n"
        + "\n\n".join(source_blocks)
    )
    res, usage = await run_agent_timed(
        agent,
        prompt,
        step_name=f"task_fallback:{spec.title}",
        model_name=model_name,
        repair_message=f"Could not extract fallback findings for '{spec.title}'.",
        failure_ctx=failure_ctx,
    )
    return res.output, usage


async def _record_fallback_outputs(deps: ChildToolDeps, out: FallbackExtractionOut) -> None:
    if "note.write" in deps.capabilities or not deps.notes:
        note_idx = len(deps.notes)
        note_obj = {
            "title": plain_style(deps.task_title, max_len=200),
            "summary": plain_style(out.summary),
            "findings": list(out.findings),
            "calculations": [],
        }
        deps.notes.append(note_obj)
        art_id = det_uuid(f"task-fallback-note:{deps.task_id}:{note_idx}")
        await asyncio.to_thread(
            save_artifact,
            deps.database_url,
            effect_key=f"task-fallback-note:{deps.task_id}:{note_idx}",
            artifact_id=art_id,
            project_id=deps.project_id,
            run_id=deps.run_id,
            task_id=deps.task_id,
            kind="task_note",
            title=note_obj["title"] or deps.task_title,
            content=note_obj,
            search_text=f"{note_obj['title']} {note_obj['summary']} {' '.join(out.findings)}",
        )
    for prop in out.claims:
        entry: dict[str, Any] = {
            "text": prop.text,
            "source_url": prop.source_url,
            "quote": prop.quote,
            "quote_verified": False,
        }
        if prop.calculation is not None:
            ok, _ = verify_calculation(prop.calculation)
            entry["calculation"] = prop.calculation.model_dump()
            entry["calc_verified"] = ok
        if prop.quote and deps.project_id is not None:
            matched_src, loc = await asyncio.to_thread(
                verify_quote_in_sources,
                deps.database_url,
                deps.project_id,
                prop.source_url,
                prop.quote,
            )
            if matched_src is not None and loc is not None:
                entry["quote_verified"] = True
                entry["quote"] = loc.quote
                entry["source_url"] = str(matched_src["url"])
                entry["locator"] = _format_locator(loc)
        deps.proposed_claims.append(entry)


async def run_child_task_agent(
    spec: PlanTask,
    deps: ChildToolDeps,
    model_name: str,
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    deps.task_goal = spec.goal
    if deps.request_limit <= 0:
        deps.request_limit = 14
    model = build_chat_model(model_name, models_cfg, role_hint=f"child:{spec.title}")
    agent: Agent[ChildToolDeps, str] = Agent(
        model,
        name="director_child_task",
        deps_type=ChildToolDeps,
        system_prompt=CHILD_TASK_SYSTEM_PROMPT,
        output_type=str,
        model_settings=build_model_settings(effort="low", max_tokens=12288, timeout_s=240.0),
        retries=2,
    )
    register_granted_tools(agent, deps.capabilities)

    @agent.output_validator
    def _require_notes_if_fetched(ctx: RunContext[ChildToolDeps], output: str) -> str:
        if (
            ctx.deps.fetched_sources
            and "note.write" in ctx.deps.capabilities
            and not ctx.deps.notes
        ):
            ctx.deps.note_nudges += 1
            urls = ", ".join(s["url"] for s in ctx.deps.fetched_sources[:5])
            raise ModelRetry(
                f"You fetched pages ({urls}) but saved 0 notes. Call save_note right now "
                "with your findings and exact verbatim quotes (and propose_claim if granted) "
                "before finishing."
            )
        return output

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
    budget_warned = False

    def _is_capacity_429(exc: BaseException) -> bool:
        msg = f"{type(exc).__name__} {exc}".lower()
        return (
            "429" in msg
            or "at capacity" in msg
            or "ratelimit" in msg
            or "rate_limit" in msg
            or "rate limit" in msg
        )

    try:
        res = None
        for attempt in range(4):
            try:
                async with agent.iter(
                    prompt,
                    usage=run_usage,
                    deps=deps,
                    usage_limits=UsageLimits(request_limit=deps.request_limit),
                ) as agent_run:
                    async for node in agent_run:
                        if Agent.is_model_request_node(node):
                            _prune_noted_page_text(agent_run.ctx.state.message_history)
                            rem = deps.request_limit - int(run_usage.requests or 0)
                            if rem <= 3 and not budget_warned:
                                budget_warned = True
                                _inject_budget_warning(agent_run.ctx.state.message_history, rem)
                            if isinstance(agent.model, OpenAIChatModel):
                                await read_model_stream(node, agent_run.ctx)
                res = agent_run.result
                break
            except Exception as exc:
                again = _is_capacity_429(exc) or (
                    isinstance(exc, ModelConnectionStalled) and not deps.fetched_sources
                )
                if again and attempt < 3 and not deps.notes:
                    delay_s = (5.0 * (attempt + 1)) + random.uniform(0.5, 3.0)
                    logger.warning(
                        "Model busy or silent on %s (%s); retrying in %.1fs (attempt %d/3)",
                        step_name,
                        model_name,
                        delay_s,
                        attempt + 1,
                    )
                    await asyncio.sleep(delay_s)
                    continue
                raise
        assert res is not None
    except asyncio.CancelledError:
        elapsed_s = time.monotonic() - t0
        logger.info(
            "Child task cancelled: step=%s model=%s elapsed=%.2fs",
            step_name,
            model_name,
            elapsed_s,
        )
        raise
    except (UsageLimitExceeded, ModelConnectionStalled) as limit_exc:
        # Either way the task stops here and writes up what it has already read.
        stalled = isinstance(limit_exc, ModelConnectionStalled)
        elapsed_s = time.monotonic() - t0
        in_tok = int(run_usage.input_tokens or 0)
        out_tok = int(run_usage.output_tokens or 0)
        reqs = int(run_usage.requests or deps.request_limit)
        logger.warning(
            "Child task %s: step=%s model=%s elapsed=%.2fs in=%d out=%d",
            "got no more answer" if stalled else "reached request limit",
            step_name,
            model_name,
            elapsed_s,
            in_tok,
            out_tok,
        )
        if deps.fetched_sources:
            try:
                fb_out, fb_usage = await _run_limit_fallback_extraction(
                    spec, deps, model_name, models_cfg, failure_ctx=failure_ctx
                )
                in_tok += int(fb_usage.get("input_tokens", 0))
                out_tok += int(fb_usage.get("output_tokens", 0))
                reqs += int(fb_usage.get("requests", 1))
                elapsed_s = time.monotonic() - t0
                if fb_out.findings or fb_out.claims:
                    await _record_fallback_outputs(deps, fb_out)
                    if fb_out.coverage_complete:
                        deps.final_status = "done"
                        deps.final_reason = None
                    else:
                        deps.final_status = "partial"
                        deps.final_reason = (
                            plain_style(fb_out.gaps_reason)
                            or "Hit step limit; extracted partial findings from fetched pages."
                        )
                    return fb_out.summary, {
                        "step": step_name,
                        "model": model_name,
                        "requests": reqs,
                        "input_tokens": in_tok,
                        "output_tokens": out_tok,
                        "elapsed_s": round(elapsed_s, 3),
                    }
            except Exception as fb_exc:
                logger.warning("Limit fallback extraction failed for %s: %s", step_name, fb_exc)

        if deps.notes:
            deps.final_status = "partial"
            deps.final_reason = (
                "The model stopped answering before all sources were read; kept saved notes."
                if stalled
                else "Reached tool-step budget before finishing all sources; kept saved notes."
            )
            summary = " ".join(f"{n.get('title')}: {n.get('summary')}" for n in deps.notes)
        else:
            deps.final_status = "failed"
            deps.final_reason = (
                "The model stopped answering before anything was recorded."
                if stalled
                else "Reached tool-step budget before recording findings."
            )
            summary = deps.final_reason
        return summary, {
            "step": step_name,
            "model": model_name,
            "requests": reqs,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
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
    deps.final_status = "done"
    deps.final_reason = None
    return res.output, extract_usage(
        res, model_name, step_name, elapsed_s=elapsed_s, run_usage=run_usage
    )


class SynthesisClaims(BaseModel):
    """Synthesis output: the claim ledger and nothing else.

    The teaching fields are optional legacy: older scripted payloads still
    carry them, and the explain pipeline falls back to them when its own calls
    fail. The claims-only prompt asks the model to leave them null.
    """

    claims: list[ClaimProposal] = Field(min_length=1)
    mental_object: MentalObjectSpec | None = None
    treatments: list[TreatmentSpec] | None = None
    summary_reply: str | None = None


async def run_explore_synthesis(
    prompt: str,
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[SynthesisClaims, dict[str, Any]]:
    model_name = models_cfg.director_model
    model = build_chat_model(model_name, models_cfg, role_hint="synthesize")
    agent: Agent[None, SynthesisClaims] = Agent(
        model,
        name="director_synthesize",
        system_prompt=SYNTHESIS_SYSTEM_PROMPT,
        output_type=structured_output(SynthesisClaims, model),
        model_settings=build_model_settings(effort="low", max_tokens=24576, timeout_s=480.0),
        retries=2,
    )

    @agent.output_validator
    def _check_brief(ctx: RunContext[None], out: SynthesisClaims) -> SynthesisClaims:
        texts: list[str] = []
        if out.summary_reply is not None:
            reply_words = len(out.summary_reply.split())
            if reply_words > 120:
                raise ModelRetry(
                    f"summary_reply has {reply_words} words; keep it to at most 120 plain words."
                )
            texts.append(out.summary_reply)
        if out.mental_object is not None:
            texts.extend(_mental_object_texts(out.mental_object))
        if out.treatments is not None:
            if len(out.treatments) != 4:
                raise ModelRetry("Exactly 4 treatments are required.")
            for tr in out.treatments:
                texts.extend(_treatment_texts(tr))
        meta = find_meta_work_text(texts)
        if meta:
            raise ModelRetry(
                "Remove meta-work/planning text and describe only the subject: " + "; ".join(meta)
            )
        return out

    res, usage = await _run_agent_timed_with_retry(
        agent,
        prompt,
        step_name="synthesize",
        model_name=model_name,
        repair_message="Could not build a valid research brief and 4 treatments after two repairs.",
        failure_ctx=failure_ctx,
    )
    return res.output, usage


class StatementClaimEntry(BaseModel):
    section: Literal[
        "message", "mental_object", "treatment_1", "treatment_2", "treatment_3", "treatment_4"
    ]
    field: str = ""
    statement: str = Field(min_length=1)
    is_factual: bool = True
    claim_ids: list[str] = Field(default_factory=list)
    supported: bool = True
    is_explicit_assumption: bool = False
    reason: str = ""


class ClaimRelevanceEntry(BaseModel):
    claim_id: str = Field(min_length=1)
    role: Literal["direct", "background"] = "direct"
    helpfulness_rank: int = Field(ge=1)
    reason: str = ""


class StatementClaimCheckOut(BaseModel):
    statements: list[StatementClaimEntry] = Field(default_factory=list)
    claim_assessments: list[ClaimRelevanceEntry] = Field(default_factory=list)


STATEMENT_CLAIM_CHECK_PROMPT = (
    "You are a strict fact-grounding auditor checking texts against a numbered claim ledger "
    "(C1, C2, ...).\n"
    "Keep reasoning very brief and JSON compact (leave reason='' when supported=True).\n"
    "Tasks (do ONLY the requested slice):\n"
    "1) For each sentence or bullet in the requested section(s), output one StatementClaimEntry:\n"
    "   - is_factual=True for any assertion about how a real system works, what it stores, "
    "numbers, layer/step positions, comparisons, or trade-offs (including facts inside an "
    "analogy). is_factual=False ONLY for pure questions, workflow next-step notes, or pure "
    "visual staging with no factual assertion.\n"
    "   - claim_ids: exact IDs (e.g. ['C1']) from the ledger supporting EVERY factual detail. "
    "Never invent IDs or stretch a claim to cover unmentioned modules, layers, or numbers.\n"
    "   - supported=True ONLY if cited claim(s) prove the stated facts (valid summary or "
    "comparison paraphrases stay supported=True when facts match); set supported=False if "
    "citing an [assumed] claim or asserting an unmentioned module, layer, or number.\n"
    "   - is_explicit_assumption=True ONLY if the text explicitly marks it as an assumption.\n"
    "2) When asked for claim_assessments, rate EVERY claim C1..Cn:\n"
    "   - role='direct' if it directly answers one or more owner questions; 'background' if it "
    "only gives baseline setup the owner did not ask about.\n"
    "   - helpfulness_rank: 1..N (1 = most helpful for answering the owner's questions)."
)


async def run_statement_claim_check(
    goal: str,
    owner_questions: list[str],
    claims_with_meta: list[dict[str, Any]],
    summary_reply: str,
    mental_object: MentalObjectSpec,
    treatments: list[TreatmentSpec],
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[StatementClaimCheckOut, dict[str, Any]]:
    """Second-model audit mapping statements to claim IDs and ranking claims in parallel slices."""
    model_name = models_cfg.task_model
    claims_lines = []
    for c in claims_with_meta:
        q_part = f" | quote: {str(c['quote'])[:200]}" if c.get("quote") else ""
        loc_part = f" | locator: {c['locator']}" if c.get("locator") else ""
        src_part = f" | source: {c['source_url']}" if c.get("source_url") else ""
        claims_lines.append(f"- {c['id']} [{c['status']}]: {c['text']}{q_part}{loc_part}{src_part}")
    claims_block = "\n".join(claims_lines) or "(none)"
    q_block = "\n".join(f"- {q}" for q in owner_questions) or f"- {goal}"

    def _format_tr(idx: int, t: TreatmentSpec) -> str:
        return (
            f"treatment_{idx}:\n"
            f"  title: {t.title}\n"
            f"  mental_model: {t.mental_model}\n"
            f"  spatial_representation: {t.spatial_representation}\n"
            f"  what_moves_and_why: {t.what_moves_and_why}\n"
            f"  where_it_breaks: {t.where_it_breaks}\n"
            f"  viewer_can_predict: {t.viewer_can_predict}"
        )

    async def _check_slice(
        step_label: str,
        target_sections: set[str],
        body_prompt: str,
        *,
        include_assessments: bool,
    ) -> tuple[StatementClaimCheckOut, dict[str, Any]]:
        model = build_chat_model(model_name, models_cfg, role_hint="statement_claim_check")
        agent: Agent[None, StatementClaimCheckOut] = Agent(
            model,
            name="statement_claim_checker",
            system_prompt=STATEMENT_CLAIM_CHECK_PROMPT,
            output_type=structured_output(StatementClaimCheckOut, model),
            model_settings=build_model_settings(effort="low", max_tokens=24576, timeout_s=300.0),
            retries=2,
        )
        if include_assessments and not target_sections:
            task_note = (
                "Return statements=[] and ONLY output claim_assessments for every claim C1..Cn."
            )
        elif include_assessments:
            task_note = (
                f"Audit ONLY sections {sorted(target_sections)} and output claim_assessments."
            )
        else:
            task_note = (
                f"Audit ONLY sections {sorted(target_sections)} (return claim_assessments=[])."
            )
        prompt = (
            f"Owner questions:\n{q_block}\n\n"
            f"Claim ledger:\n{claims_block}\n\n"
            f"{task_note}\n\n"
            f"{body_prompt}"
        )
        res, usage = await _run_agent_timed_with_retry(
            agent,
            prompt,
            step_name=step_label,
            model_name=model_name,
            repair_message="Could not complete statement-to-claim check.",
            failure_ctx=failure_ctx,
        )
        filtered = [s for s in res.output.statements if s.section in target_sections]
        assessments = res.output.claim_assessments if include_assessments else []
        return StatementClaimCheckOut(statements=filtered, claim_assessments=assessments), usage

    slice_msg = _check_slice(
        "statement_claim_check:msg",
        {"message"},
        f"message (summary_reply):\n{summary_reply}",
        include_assessments=False,
    )
    slice_mo = _check_slice(
        "statement_claim_check:mo",
        {"mental_object"},
        f"mental_object:\n{_format_mental_object_text(mental_object)}",
        include_assessments=False,
    )
    slice_tr12 = _check_slice(
        "statement_claim_check:tr1_2",
        {"treatment_1", "treatment_2"},
        "\n\n".join(_format_tr(i + 1, treatments[i]) for i in (0, 1) if i < len(treatments)),
        include_assessments=False,
    )
    slice_tr34 = _check_slice(
        "statement_claim_check:tr3_4",
        {"treatment_3", "treatment_4"},
        "\n\n".join(_format_tr(i + 1, treatments[i]) for i in (2, 3) if i < len(treatments)),
        include_assessments=False,
    )
    slice_rank = _check_slice(
        "statement_claim_check:rank",
        set(),
        "Classify each claim C1..Cn as direct vs background and rank by helpfulness.",
        include_assessments=True,
    )
    results = await asyncio.gather(slice_msg, slice_mo, slice_tr12, slice_tr34, slice_rank)
    merged = StatementClaimCheckOut(
        statements=[s for out, _ in results for s in out.statements],
        claim_assessments=results[4][0].claim_assessments,
    )
    usages = [u for _, u in results]
    combined_usage = {
        "step": "statement_claim_check",
        "model": model_name,
        "requests": sum(int(u.get("requests", 0)) for u in usages),
        "input_tokens": sum(int(u.get("input_tokens", 0)) for u in usages),
        "output_tokens": sum(int(u.get("output_tokens", 0)) for u in usages),
        "elapsed_s": round(max(float(u.get("elapsed_s") or 0.0) for u in usages), 3),
    }
    return merged, combined_usage


async def run_distinctness_judge(
    treatments: list[TreatmentSpec],
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[DistinctnessJudgment, dict[str, Any]]:
    """Separate model call that sees ONLY the 4 treatments."""
    model_name = models_cfg.task_model
    model = build_chat_model(model_name, models_cfg, role_hint="distinctness_judge")
    agent = Agent(
        model,
        name="treatment_distinctness_judge",
        system_prompt=DISTINCTNESS_JUDGE_PROMPT,
        output_type=structured_output(DistinctnessJudgment, model),
        model_settings=build_model_settings(effort="low", max_tokens=6144),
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
    res, usage = await _run_agent_timed_with_retry(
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
    model_name = models_cfg.task_model
    model = build_chat_model(model_name, models_cfg, role_hint="replace_treatment")
    agent: Agent[int, TreatmentReplacement] = Agent(
        model,
        name="director_replace_treatment",
        deps_type=int,
        system_prompt=REPLACE_TREATMENT_PROMPT.format(replace_index=replace_index),
        output_type=structured_output(TreatmentReplacement, model),
        model_settings=build_model_settings(effort="low", max_tokens=6144, timeout_s=180.0),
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
        f"Evidence from tasks and sources:\n{evidence_context[:5000]}\n\n"
        if evidence_context
        else ""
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
    res, usage = await _run_agent_timed_with_retry(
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
    model_name = models_cfg.task_model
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
        if out.summary_reply:
            texts.append(out.summary_reply)
            reply_words = len(out.summary_reply.split())
            if reply_words > 120:
                raise ModelRetry(
                    f"summary_reply has {reply_words} words; keep it to at most 120 plain words."
                )
        for tr in out.treatments:
            texts.extend(_treatment_texts(tr))
        meta = find_meta_work_text(texts)
        if meta:
            raise ModelRetry("Remove meta-work/planning text: " + "; ".join(meta))
        return out

    res, usage = await _run_agent_timed_with_retry(
        agent,
        prompt,
        step_name="repair_grounding",
        model_name=model_name,
        repair_message="Could not repair ungrounded details after one attempt.",
        failure_ctx=failure_ctx,
    )
    return res.output, usage


def _format_mental_object_text(mo: MentalObjectSpec) -> str:
    return (
        f"Summary: {mo.summary}\n"
        f"Mechanism: {mo.mechanism}\n"
        f"Picture: {mo.picture}\n"
        f"Maps to: {'; '.join(mo.maps_to)}\n"
        f"Breaks at: {'; '.join(mo.breaks_at)}\n"
        f"Viewer can predict: {'; '.join(mo.viewer_can_predict)}"
    )


async def run_mental_object_reader_test(
    mo: MentalObjectSpec,
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[EngineerComprehension, dict[str, Any]]:
    """Separate call playing a curious software engineer who sees ONLY the mental object."""
    model_name = models_cfg.task_model
    model = build_chat_model(model_name, models_cfg, role_hint="mo_reader")
    agent = Agent(
        model,
        name="mental_object_reader",
        system_prompt=MO_READER_PROMPT,
        output_type=structured_output(EngineerComprehension, model),
        model_settings=build_model_settings(effort="low", max_tokens=6144),
        retries=1,
    )
    prompt_body = (
        "Read ONLY this explanation and explain it back in your own words:\n\n"
        f"{_format_mental_object_text(mo)}"
    )
    res, usage = await _run_agent_timed_with_retry(
        agent,
        prompt_body,
        step_name="mo_reader",
        model_name=model_name,
        repair_message="Could not run mental-object reader check.",
        failure_ctx=failure_ctx,
    )
    return res.output, usage


async def run_mental_object_grader(
    goal: str,
    owner_questions: list[str],
    claims: list[ClaimProposal],
    mo: MentalObjectSpec,
    comprehension: EngineerComprehension,
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[MentalObjectGrade, dict[str, Any]]:
    """Grade the engineer's understanding against the claims and teaching criteria."""
    model_name = models_cfg.task_model
    model = build_chat_model(model_name, models_cfg, role_hint="mo_grader")
    agent = Agent(
        model,
        name="mental_object_grader",
        system_prompt=MO_GRADER_PROMPT,
        output_type=structured_output(MentalObjectGrade, model),
        model_settings=build_model_settings(effort="low", max_tokens=6144),
        retries=1,
    )
    claims_txt = "\n".join(f"- {c.text}" for c in claims)
    q_txt = "\n".join(f"- {q}" for q in owner_questions)
    prompt = (
        f"Goal: {goal}\n\n"
        f"Owner questions:\n{q_txt}\n\n"
        f"Verified/candidate claims:\n{claims_txt}\n\n"
        f"Mental object shown to engineer:\n{_format_mental_object_text(mo)}\n\n"
        f"Curious engineer's own-words explanation:\n"
        f"- What is stored or happening: {comprehension.what_is_stored_or_happening}\n"
        f"- Why it helps: {comprehension.why_it_helps}\n"
        f"- Unseen example prediction: {comprehension.unseen_example_prediction}\n"
        f"- Unclear or unexplained terms: {comprehension.unclear_or_jargon}"
    )
    res, usage = await _run_agent_timed_with_retry(
        agent,
        prompt,
        step_name="mo_grader",
        model_name=model_name,
        repair_message="Could not grade mental-object comprehension.",
        failure_ctx=failure_ctx,
    )
    return res.output, usage


async def run_rewrite_mental_object(
    goal: str,
    owner_questions: list[str],
    claims: list[ClaimProposal],
    mo: MentalObjectSpec,
    grade: MentalObjectGrade,
    evidence_context: str,
    models_cfg: RuntimeModels,
    *,
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[MentalObjectRewrite, dict[str, Any]]:
    """Rewrite the mental object to fix comprehension gaps, up to twice."""
    model_name = models_cfg.task_model
    model = build_chat_model(model_name, models_cfg, role_hint="mo_rewrite")
    agent: Agent[None, MentalObjectRewrite] = Agent(
        model,
        name="mental_object_rewriter",
        system_prompt=MO_REWRITE_PROMPT,
        output_type=structured_output(MentalObjectRewrite, model),
        model_settings=build_model_settings(effort="low", max_tokens=12288, timeout_s=240.0),
        retries=1,
    )

    @agent.output_validator
    def _check_mo(ctx: RunContext[None], out: MentalObjectRewrite) -> MentalObjectRewrite:
        meta = find_meta_work_text(_mental_object_texts(out.mental_object))
        if meta:
            raise ModelRetry("Remove meta-work/planning text: " + "; ".join(meta))
        return out

    claims_txt = "\n".join(f"- {c.text}" for c in claims)
    q_txt = "\n".join(f"- {q}" for q in owner_questions)
    prompt = (
        f"Goal: {goal}\n\n"
        f"Owner questions:\n{q_txt}\n\n"
        f"Claims (use ONLY numbers/proper names grounded here):\n{claims_txt}\n\n"
        f"Previous mental object:\n{_format_mental_object_text(mo)}\n\n"
        f"Grader gaps: {grade.gaps}\n"
        f"Grader feedback: {grade.feedback}\n\n"
        f"Evidence context:\n{evidence_context[:6000]}"
    )
    res, usage = await _run_agent_timed_with_retry(
        agent,
        prompt,
        step_name="mo_rewrite",
        model_name=model_name,
        repair_message="Could not rewrite mental object.",
        failure_ctx=failure_ctx,
    )
    return res.output, usage
