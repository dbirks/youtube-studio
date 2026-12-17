"""Pydantic AI agent runners for child tasks, brief synthesis, and treatment judging."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import time
from typing import Any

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
    ModelRepairFailed,
    extract_usage,
    log_and_record_model_failure,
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
    ExploreBrief,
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
        model_settings=build_model_settings(effort="low", max_tokens=8192, timeout_s=180.0),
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
        model_settings=build_model_settings(effort="low", max_tokens=8192, timeout_s=180.0),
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
                        async with node.stream(agent_run.ctx) as stream:
                            async for _ev in stream:
                                pass
        res = agent_run.result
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
        in_tok = int(run_usage.input_tokens or 0)
        out_tok = int(run_usage.output_tokens or 0)
        reqs = int(run_usage.requests or deps.request_limit)
        logger.warning(
            "Child task reached request limit: step=%s model=%s elapsed=%.2fs in=%d out=%d",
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
                "Reached tool-step budget before finishing all sources; kept saved notes."
            )
            summary = " ".join(f"{n.get('title')}: {n.get('summary')}" for n in deps.notes)
        else:
            deps.final_status = "failed"
            deps.final_reason = "Reached tool-step budget before recording findings."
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
        reply_words = len((out.summary_reply or "").split())
        if reply_words > 120:
            raise ModelRetry(
                f"summary_reply has {reply_words} words; keep it to at most 120 plain words "
                "answering each owner question, noting what is unsure, and next steps."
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
    res, usage = await run_agent_timed(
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
    model_name = models_cfg.director_model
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
    res, usage = await run_agent_timed(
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
    model_name = models_cfg.director_model
    model = build_chat_model(model_name, models_cfg, role_hint="mo_rewrite")
    agent: Agent[None, MentalObjectRewrite] = Agent(
        model,
        name="mental_object_rewriter",
        system_prompt=MO_REWRITE_PROMPT,
        output_type=structured_output(MentalObjectRewrite, model),
        model_settings=build_model_settings(effort="low", max_tokens=12288),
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
    res, usage = await run_agent_timed(
        agent,
        prompt,
        step_name="mo_rewrite",
        model_name=model_name,
        repair_message="Could not rewrite mental object.",
        failure_ctx=failure_ctx,
    )
    return res.output, usage
