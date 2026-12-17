"""Explain-first pipeline: the claim ledger becomes a teaching explanation.

Synthesis produces the claims and nothing else. This module turns those
claims into the mental object, the owner reply, and the four treatments with
the method that worked for scripts: free text first (two drafts at the same
time, the owner's own words and the facts, one good example about ANOTHER
subject), one pick that lists real faults against the facts, one rewrite, one
typed turn into the stored fields, then a divide into four ideas and the four
treatments written at the same time. Nothing here names any topic: the subject
enters only through the owner's words and the claim facts.

Every model call is its own DBOS step, so a crash repeats only one call.
Outside a workflow (tests, measurement scripts) the step wrappers run as
normal function calls.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from dbos import DBOS
from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry, RunContext, UnexpectedModelBehavior
from pydantic_ai.models.openai import OpenAIChatModelSettings

from studio.director.config import (
    MIN_TOKENS_PER_S,
    RuntimeModels,
    build_chat_model,
    structured_output,
)
from studio.director.policy import find_meta_work_text
from studio.director.schemas import MentalObjectSpec, TreatmentSpec

logger = logging.getLogger("studio.director.explain")


class ExplainFault(BaseModel):
    """One real fault a checker found against the facts.

    ``untrue``: says something the facts do not say, or says it too strongly.
    ``crossed``: gives a fact of one system/model to both or to the wrong one.
    ``unexplained``: a word or idea the listener has not been given yet.
    ``unanswered``: a question of the owner that the text does not answer.
    """

    kind: Literal["untrue", "crossed", "unexplained", "unanswered"]
    quote: str = Field(min_length=1)
    correction: str = ""


class ExplainPickOut(BaseModel):
    """The better draft plus its real faults."""

    chosen: int = Field(ge=0, le=1)
    faults: list[ExplainFault] = Field(default_factory=list)


class ExplainSpecOut(BaseModel):
    """The finished text turned into the stored fields."""

    mental_object: MentalObjectSpec
    summary_reply: str = Field(min_length=1)


class ExplainIdea(BaseModel):
    """One of the four teaching ideas, with the facts it needs."""

    idea: str = Field(min_length=1)
    claim_ids: list[str] = Field(default_factory=list)
    question: str = ""


class ExplainDivideOut(BaseModel):
    ideas: list[ExplainIdea] = Field(min_length=4, max_length=4)


class ExplainTreatmentOut(BaseModel):
    treatment: TreatmentSpec


@dataclass
class LegacyTeaching:
    """Optional teaching fields a synthesis payload may still carry.

    The claims-only prompt asks for none of them, but older payloads and the
    deterministic fallback path use them when the explain calls fail.
    """

    mental_object: MentalObjectSpec | None = None
    treatments: list[TreatmentSpec] | None = None
    summary_reply: str | None = None


@dataclass
class ExplainResult:
    explanation: str
    mental_object: MentalObjectSpec
    summary_reply: str
    treatments: list[TreatmentSpec]
    usages: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    fallback: bool = False


#: One example of a very good explanation, on another subject (a database
#: index). Concrete case, step by step, why it is worth it, where it stops
#: helping. Do not reuse its words.
EXAMPLE_EXPLANATION = (
    "A hospital keeps ten million patient records, one card per patient, in "
    "the order the cards arrived. A nurse asks for the record of patient "
    "7342901. Without help, the computer reads every card from the first to "
    "find that one: ten million reads for one answer, and the same search "
    "again tomorrow. So the hospital keeps one extra list: every patient "
    "number in numeric order, each with a note saying which shelf the card is "
    "on. To find 7342901 it opens the list in the middle. The number is above "
    "that point, so it skips ahead half the remaining list; below, so it skips "
    "back a quarter of what is left. A couple of dozen opens and it holds the "
    "shelf number, then reads exactly one card. This is worth it because the "
    "answer never moves and the search repeats: the list is written once and "
    "read thousands of times. It stops helping when the records change all day "
    "long: every new patient must be written into the list too, and a list "
    "read once a year is not worth that daily cost."
)

DRAFT_SYSTEM_PROMPT = (
    "You explain how systems work to one person, the way you would at a table, "
    "in 150 to 220 words. Start with one concrete case and follow it: every "
    "sentence follows from the one before. The concrete case illustrates the "
    "facts; it never adds behavior the facts do not give. Short words. A new "
    "term only when "
    "the listener already has the idea it names. At most three numbers. Never "
    "state a reason the facts do not give. Some facts say which model, "
    "version, or document they describe: use a fact only for what it is "
    "described for, and never say about one model what a fact describes "
    "another, even when another model's page cites it. A fact marked "
    "'described for X' is about X only. Write plain prose: no "
    "headings, no bold, no lists. Write only the explanation, nothing "
    "else.\n"
    "\n"
    "An example of the tone, on another subject (do not reuse it):\n"
    f'"{EXAMPLE_EXPLANATION}"'
)

PICK_SYSTEM_PROMPT = (
    "You choose the explanation that would make it click best for the listener: "
    "one picture carried through, every sentence following from the last, true "
    "to the facts. Then you list only real faults of the chosen text against "
    "the facts, each with the exact words and a short correction:\n"
    "- untrue: says something the facts do not say, or says it too strongly; "
    "an added claim, prediction, or embellishment the facts do not support is "
    "untrue too;\n"
    "- crossed: gives a fact to a system or model other than the one the fact "
    "is described for, including when another model's page cites it;\n"
    "- unexplained: a word or idea the listener has not been given yet;\n"
    "- unanswered: a question of the owner that the text does not answer.\n"
    "Check every sentence against the fact it leans on, including which model, "
    "version, or document that fact is described for. A fact marked "
    "'described for X' is about X only. "
    "No praise. If there is no fault of a kind, leave it out."
)

REWRITE_SYSTEM_PROMPT = (
    "You rewrite an explanation to repair its faults and keep what works. "
    "Short words, one picture carried through, every sentence following from "
    "the last, true to the facts. Do not add claims, examples, or color the "
    "facts do not give; a sentence that only adds something the facts do not "
    "say comes out. A fact "
    "described for one model or document must not be said about another; drop "
    "any sentence that does. A fact marked 'described for X' is about X only. "
    "Write plain prose: no headings, no bold, no "
    "lists. "
    "Stay within 150 to 220 words. "
    "Keep every fact with the model, version, or "
    "document it is described for. Write only the explanation, nothing else."
)

SPEC_SYSTEM_PROMPT = (
    "You turn a finished explanation into the fields a studio stores, in the "
    "same plain language:\n"
    "- summary: the explanation itself, slightly shortened if necessary;\n"
    "- mechanism, picture: the same causal idea in plain words, not lists of "
    "configuration values;\n"
    "- maps_to, breaks_at, viewer_can_predict: concise, concrete, causal;\n"
    "- summary_reply: at most 80 words; answers each question the owner asked, "
    "says what is not certain, and never repeats the owner's sentences back.\n"
    "Keep each fact with the model, version, or document it is described for; "
    "a fact marked 'described for X' is about X only. "
    "viewer_can_predict holds only predictions the facts support; never "
    "predict behavior the facts do not describe. "
    "Use only numbers and proper names the facts give. Never write meta-talk "
    "about the research or the workflow."
)

DIVIDE_SYSTEM_PROMPT = (
    "You divide one short video into four ideas so that every idea teaches one "
    "thing and no two tell the same thing. For each idea, give it in one "
    "sentence: 'After this the viewer understands why ...', the fact ids it "
    "needs (at most four), and the owner question it answers. Every question "
    "of the owner is answered by one idea. A comparison the owner asked for "
    "has an idea of its own whose fact ids include the facts about both sides. "
    "Use a fact id only in ideas about what that fact is described for; a "
    "fact marked 'described for X' is about X only. "
    "Give each fact id to one idea; give a fact to two ideas only if both "
    "fail without it."
)

TREATMENT_SYSTEM_PROMPT = (
    "You write one of the four treatments of a short vertical video. One idea "
    "is written; write only what that idea needs, in plain language. Each "
    "field is 1-3 plain sentences, never a list of configuration values. The "
    "title is a plain, inviting phrase of 3-8 ordinary words. Use only numbers "
    "and proper names the facts give. Keep every fact with the model or "
    "version it is described for. Ideas told in the other treatments stay "
    "out. Never write meta-talk about the research or the workflow."
)

_MODELS_CFG_OVERRIDE: RuntimeModels | None = None


def set_explain_models_cfg(cfg: RuntimeModels | None) -> None:
    """Test/measurement hook: run the explain calls against a fixed config."""
    global _MODELS_CFG_OVERRIDE
    _MODELS_CFG_OVERRIDE = cfg


def _models_cfg() -> RuntimeModels:
    if _MODELS_CFG_OVERRIDE is not None:
        return _MODELS_CFG_OVERRIDE
    from studio.director.config import load_runtime_config
    from studio.director.explore_steps import get_runtime_settings

    models_cfg, _ = load_runtime_config(get_runtime_settings())
    return models_cfg


def _failure_ctx(run_id: str, project_id: str) -> dict[str, Any] | None:
    """Failure-logging context; None when no runtime settings are configured."""
    if not run_id:
        return None
    try:
        from studio.director.db import det_uuid
        from studio.director.explore_steps import get_runtime_settings

        cfg = get_runtime_settings()
        return {
            "database_url": cfg.database_url,
            "run_id": det_uuid(run_id),
            "project_id": det_uuid(project_id) if project_id else None,
        }
    except Exception:
        return None


def _settings(*, effort: str, temperature: float, max_tokens: int, timeout_s: float) -> Any:
    timeout_s = max(timeout_s, 60.0 + max_tokens / MIN_TOKENS_PER_S)
    return OpenAIChatModelSettings(
        temperature=temperature,
        openai_reasoning_effort=effort,  # type: ignore[typeddict-item]
        max_tokens=max_tokens,
        timeout=timeout_s,
    )


def _is_transient_model_error(exc: BaseException) -> bool:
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


def _usage_dict(result: Any, model_name: str, step: str, elapsed_s: float) -> dict[str, Any]:
    usage = getattr(result, "usage", None)
    return {
        "step": step,
        "model": model_name,
        "requests": int(getattr(usage, "requests", 0) or 0),
        "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
        "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
        "elapsed_s": round(elapsed_s, 3),
    }


async def _run_text(
    *,
    agent_name: str,
    role_hint: str,
    system_prompt: str,
    user_prompt: str,
    effort: str,
    temperature: float,
    max_tokens: int,
    timeout_s: float,
    failure_ctx: dict[str, Any] | None,
) -> tuple[str, dict[str, Any]]:
    """One free-text call with bounded retries on transient backend errors."""
    models_cfg = _models_cfg()
    model_name = models_cfg.task_model
    for attempt in range(3):
        model = build_chat_model(model_name, models_cfg, role_hint=role_hint)
        agent: Agent[None, str] = Agent(
            model,
            name=agent_name,
            system_prompt=system_prompt,
            output_type=str,
            model_settings=_settings(
                effort=effort,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout_s=timeout_s,
            ),
            retries=0,
        )
        t0 = time.monotonic()
        try:
            result = await agent.run(user_prompt)
            text = str(result.output).strip()
            if not text:
                raise RuntimeError(f"explain step '{agent_name}' returned an empty completion")
            return text, _usage_dict(result, model_name, role_hint, time.monotonic() - t0)
        except Exception as exc:
            elapsed = time.monotonic() - t0
            if _is_transient_model_error(exc) and attempt < 2:
                delay = 4.0 * (attempt + 1) + random.uniform(0.5, 2.5)
                logger.warning(
                    "Transient error on %s (%s): %s; retrying in %.1fs (%d/2)",
                    role_hint,
                    model_name,
                    type(exc).__name__,
                    delay,
                    attempt + 1,
                )
                await asyncio.sleep(delay)
                continue
            from studio.director.agents import log_and_record_model_failure

            await log_and_record_model_failure(
                step_name=role_hint,
                model_name=model_name,
                elapsed_s=elapsed,
                exc=exc,
                failure_ctx=failure_ctx,
            )
            raise
    raise RuntimeError("unreachable")  # pragma: no cover


async def _run_struct(
    *,
    agent_name: str,
    role_hint: str,
    system_prompt: str,
    user_prompt: str,
    schema: type[BaseModel],
    validate: Callable[[Any], None] | None = None,
    effort: str = "low",
    temperature: float = 0.2,
    max_tokens: int = 8192,
    timeout_s: float = 240.0,
    retries: int = 2,
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[BaseModel, dict[str, Any]]:
    """One typed call; ``validate`` raises ModelRetry to make the model fix itself."""
    models_cfg = _models_cfg()
    model_name = models_cfg.task_model
    model = build_chat_model(model_name, models_cfg, role_hint=role_hint)
    agent: Agent[Any, BaseModel] = Agent(
        model,
        name=agent_name,
        deps_type=Any,
        system_prompt=system_prompt,
        output_type=structured_output(schema, model),
        model_settings=_settings(
            effort=effort, temperature=temperature, max_tokens=max_tokens, timeout_s=timeout_s
        ),
        retries=retries,
    )

    @agent.output_validator
    def _check(ctx: RunContext[Any], out: BaseModel) -> BaseModel:
        if validate is not None:
            validate(out)
        return out

    for attempt in range(3):
        t0 = time.monotonic()
        try:
            result = await agent.run(user_prompt, deps=None)
            return result.output, _usage_dict(result, model_name, role_hint, time.monotonic() - t0)
        except Exception as exc:
            elapsed = time.monotonic() - t0
            if _is_transient_model_error(exc) and attempt < 2:
                delay = 4.0 * (attempt + 1) + random.uniform(0.5, 2.5)
                logger.warning(
                    "Transient error on %s (%s): %s; retrying in %.1fs (%d/2)",
                    role_hint,
                    model_name,
                    type(exc).__name__,
                    delay,
                    attempt + 1,
                )
                await asyncio.sleep(delay)
                continue
            if isinstance(exc, UnexpectedModelBehavior):
                from studio.director.agents import ModelRepairFailed

                raise ModelRepairFailed(
                    f"Explain step '{role_hint}' could not produce valid output: {exc}"
                ) from exc
            from studio.director.agents import log_and_record_model_failure

            await log_and_record_model_failure(
                step_name=role_hint,
                model_name=model_name,
                elapsed_s=elapsed,
                exc=exc,
                failure_ctx=failure_ctx,
            )
            raise
    raise RuntimeError("unreachable")  # pragma: no cover


_DESCRIBED_FOR_RE = re.compile(r"^described for\s+([^,]+),\s*", re.IGNORECASE)


def _facts_block(facts: list[dict[str, Any]]) -> str:
    """The claims as plain facts with their ids.

    A fact that begins with the ledger's "Described for X," convention is
    rendered so the model cannot attribute it to the model that cites it.
    """
    lines: list[str] = []
    for f in facts:
        cid = str(f.get("id") or "")
        text = str(f.get("text") or "")
        tag = "" if f.get("status") in ("sourced", "derived", "disputed") else " (not verified)"
        m = _DESCRIBED_FOR_RE.match(text)
        if m:
            target = m.group(1).strip()
            rest = text[m.end() :]
            lines.append(f"- [{cid}]{tag} described for {target}: {rest}")
        else:
            lines.append(f"- [{cid}]{tag} {text}")
    return "\n".join(lines) or "(none)"


def _questions_block(owner_questions: list[str], goal: str) -> str:
    return "\n".join(f"- {q}" for q in owner_questions) or f"- {goal}"


def build_draft_user_prompt(
    *,
    owner_words: str,
    goal: str,
    facts: list[dict[str, Any]],
    owner_questions: list[str],
) -> str:
    return (
        f"What the owner asked, in their own words:\n{owner_words}\n\n"
        f"Their questions:\n{_questions_block(owner_questions, goal)}\n\n"
        f"Checked facts (the only facts you may use, pick few):\n"
        f"{_facts_block(facts)}\n\n"
        "Explain it to this person, as you would at a table, 150 to 220 words. "
        "Start with one concrete case and follow it."
    )


def build_pick_user_prompt(
    *,
    owner_words: str,
    goal: str,
    facts: list[dict[str, Any]],
    owner_questions: list[str],
    drafts: list[str],
) -> str:
    blocks = "\n\n".join(f"[Draft {i + 1}]\n{d}" for i, d in enumerate(drafts))
    return (
        f"What the owner asked, in their own words:\n{owner_words}\n\n"
        f"Their questions:\n{_questions_block(owner_questions, goal)}\n\n"
        f"Checked facts:\n{_facts_block(facts)}\n\n"
        f"{blocks}\n\n"
        "Choose the draft (answer its number, 1 or 2) and list its real faults "
        "against the facts."
    )


def build_rewrite_user_prompt(
    *,
    owner_words: str,
    goal: str,
    facts: list[dict[str, Any]],
    owner_questions: list[str],
    draft: str,
    faults: list[ExplainFault],
) -> str:
    fault_lines = (
        "\n".join(f'- {f.kind}: "{f.quote}" -> {f.correction}' for f in faults)
        or "(no faults found; keep everything that works)"
    )
    words = len(draft.split())
    return (
        f"What the owner asked, in their own words:\n{owner_words}\n\n"
        f"Their questions:\n{_questions_block(owner_questions, goal)}\n\n"
        f"Checked facts:\n{_facts_block(facts)}\n\n"
        f"The draft:\n{draft}\n\n"
        f"Faults a checker found:\n{fault_lines}\n\n"
        f"Write it again. Repair these faults, keep what works, and keep it to "
        f"150 to 220 words (it has {words}). Only the explanation."
    )


def build_spec_user_prompt(
    *,
    owner_words: str,
    goal: str,
    facts: list[dict[str, Any]],
    owner_questions: list[str],
    text: str,
) -> str:
    return (
        f"What the owner asked, in their own words:\n{owner_words}\n\n"
        f"Their questions:\n{_questions_block(owner_questions, goal)}\n\n"
        f"Checked facts:\n{_facts_block(facts)}\n\n"
        f"The finished explanation:\n{text}\n\n"
        "Turn it into the stored fields. summary_reply: at most 80 words, "
        "answers each question, says what is not certain, never repeats the "
        "owner's sentences back."
    )


def build_divide_user_prompt(
    *,
    owner_words: str,
    goal: str,
    facts: list[dict[str, Any]],
    owner_questions: list[str],
) -> str:
    return (
        f"What the owner asked, in their own words:\n{owner_words}\n\n"
        f"Their questions:\n{_questions_block(owner_questions, goal)}\n\n"
        f"Checked facts:\n{_facts_block(facts)}\n\n"
        "Divide them: for each of the four ideas, in the same order, give its "
        "one idea in one sentence, the fact ids it needs (at most four), and "
        "the owner question it answers."
    )


def build_treatment_user_prompt(
    *,
    owner_words: str,
    goal: str,
    facts: list[dict[str, Any]],
    idea: ExplainIdea,
    other_ideas: list[str],
) -> str:
    allowed = {cid for cid in idea.claim_ids}
    own_facts = [f for f in facts if str(f.get("id")) in allowed] or facts
    parts = [
        f"What the owner asked: {owner_words}",
        f"This video's one idea: {idea.idea}",
        f"Checked facts this video may use (pick few):\n{_facts_block(own_facts)}",
    ]
    if other_ideas:
        parts.append(
            "The other videos already tell these ideas; do not tell them here:\n"
            + "\n".join(f"- {s}" for s in other_ideas)
        )
    parts.append(
        "Write the four treatment fields for this idea. Open with something "
        "concrete, never a statement about models in general."
    )
    return "\n\n".join(parts)


async def run_explain_draft(
    *, user_prompt: str, run_id: str = "", project_id: str = ""
) -> tuple[str, dict[str, Any]]:
    return await _run_text(
        agent_name="explain_draft",
        role_hint="explain_draft",
        system_prompt=DRAFT_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        effort="none",
        temperature=0.9,
        max_tokens=4096,
        timeout_s=240.0,
        failure_ctx=_failure_ctx(run_id, project_id),
    )


async def run_explain_pick(
    *, user_prompt: str, run_id: str = "", project_id: str = ""
) -> tuple[ExplainPickOut, dict[str, Any]]:
    def validate(out: ExplainPickOut) -> None:
        for fault in out.faults:
            if len(fault.quote) < 3:
                raise ModelRetry("Each fault needs the exact quoted words.")

    return await _run_struct(
        agent_name="explain_pick",
        role_hint="explain_pick",
        system_prompt=PICK_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        schema=ExplainPickOut,
        validate=validate,
        effort="low",
        temperature=0.2,
        max_tokens=8192,
        failure_ctx=_failure_ctx(run_id, project_id),
    )


async def run_explain_rewrite(
    *, user_prompt: str, run_id: str = "", project_id: str = ""
) -> tuple[str, dict[str, Any]]:
    return await _run_text(
        agent_name="explain_rewrite",
        role_hint="explain_rewrite",
        system_prompt=REWRITE_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        effort="none",
        temperature=0.5,
        max_tokens=4096,
        timeout_s=240.0,
        failure_ctx=_failure_ctx(run_id, project_id),
    )


def _validate_spec(out: ExplainSpecOut) -> None:
    words = len(out.summary_reply.split())
    if words > 80:
        raise ModelRetry(
            f"summary_reply has {words} words; keep it to at most 80 plain words "
            "answering each owner question and saying what is not certain."
        )
    meta = find_meta_work_text(
        [
            out.mental_object.summary,
            out.mental_object.mechanism,
            out.mental_object.picture,
            *out.mental_object.maps_to,
            *out.mental_object.breaks_at,
            *out.mental_object.viewer_can_predict,
            out.summary_reply,
        ]
    )
    if meta:
        raise ModelRetry("Remove meta-work/planning text: " + "; ".join(meta))


async def run_explain_spec(
    *, user_prompt: str, run_id: str = "", project_id: str = ""
) -> tuple[ExplainSpecOut, dict[str, Any]]:
    return await _run_struct(
        agent_name="explain_spec",
        role_hint="explain_spec",
        system_prompt=SPEC_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        schema=ExplainSpecOut,
        validate=_validate_spec,
        effort="low",
        temperature=0.2,
        max_tokens=8192,
        failure_ctx=_failure_ctx(run_id, project_id),
    )


async def run_explain_divide(
    *, user_prompt: str, run_id: str = "", project_id: str = ""
) -> tuple[ExplainDivideOut, dict[str, Any]]:
    def validate(out: ExplainDivideOut) -> None:
        if len(out.ideas) != 4:
            raise ModelRetry("Exactly four ideas are required.")

    return await _run_struct(
        agent_name="explain_divide",
        role_hint="explain_divide",
        system_prompt=DIVIDE_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        schema=ExplainDivideOut,
        validate=validate,
        effort="low",
        temperature=0.2,
        max_tokens=2048,
        failure_ctx=_failure_ctx(run_id, project_id),
    )


async def run_explain_treatment(
    *, user_prompt: str, run_id: str = "", project_id: str = ""
) -> tuple[ExplainTreatmentOut, dict[str, Any]]:
    def validate(out: ExplainTreatmentOut) -> None:
        texts = [
            out.treatment.title,
            out.treatment.mental_model,
            out.treatment.spatial_representation,
            out.treatment.what_moves_and_why,
            out.treatment.where_it_breaks,
            out.treatment.viewer_can_predict,
        ]
        meta = find_meta_work_text(texts)
        if meta:
            raise ModelRetry("Remove meta-work/planning text: " + "; ".join(meta))

    return await _run_struct(
        agent_name="explain_treatment",
        role_hint="explain_treatment",
        system_prompt=TREATMENT_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        schema=ExplainTreatmentOut,
        validate=validate,
        effort="none",
        temperature=0.5,
        max_tokens=2048,
        failure_ctx=_failure_ctx(run_id, project_id),
    )


@DBOS.step(name="director.explain.draft", preemptible=True)
async def _step_explain_draft(payload_json: str) -> str:
    p = json.loads(payload_json)
    text, usage = await run_explain_draft(
        user_prompt=p["user_prompt"],
        run_id=p.get("run_id", ""),
        project_id=p.get("project_id", ""),
    )
    return json.dumps({"text": text, "usage": usage})


@DBOS.step(name="director.explain.pick", preemptible=True)
async def _step_explain_pick(payload_json: str) -> str:
    p = json.loads(payload_json)
    out, usage = await run_explain_pick(
        user_prompt=p["user_prompt"],
        run_id=p.get("run_id", ""),
        project_id=p.get("project_id", ""),
    )
    return json.dumps({"output": out.model_dump(), "usage": usage})


@DBOS.step(name="director.explain.rewrite", preemptible=True)
async def _step_explain_rewrite(payload_json: str) -> str:
    p = json.loads(payload_json)
    text, usage = await run_explain_rewrite(
        user_prompt=p["user_prompt"],
        run_id=p.get("run_id", ""),
        project_id=p.get("project_id", ""),
    )
    return json.dumps({"text": text, "usage": usage})


@DBOS.step(name="director.explain.spec", preemptible=True)
async def _step_explain_spec(payload_json: str) -> str:
    p = json.loads(payload_json)
    out, usage = await run_explain_spec(
        user_prompt=p["user_prompt"],
        run_id=p.get("run_id", ""),
        project_id=p.get("project_id", ""),
    )
    return json.dumps({"output": out.model_dump(), "usage": usage})


@DBOS.step(name="director.explain.divide", preemptible=True)
async def _step_explain_divide(payload_json: str) -> str:
    p = json.loads(payload_json)
    out, usage = await run_explain_divide(
        user_prompt=p["user_prompt"],
        run_id=p.get("run_id", ""),
        project_id=p.get("project_id", ""),
    )
    return json.dumps({"output": out.model_dump(), "usage": usage})


@DBOS.step(name="director.explain.treatment", preemptible=True)
async def _step_explain_treatment(payload_json: str) -> str:
    p = json.loads(payload_json)
    out, usage = await run_explain_treatment(
        user_prompt=p["user_prompt"],
        run_id=p.get("run_id", ""),
        project_id=p.get("project_id", ""),
    )
    return json.dumps({"output": out.model_dump(), "usage": usage})


def _fallback_mental_object(facts: list[dict[str, Any]], text: str) -> MentalObjectSpec:
    """Deterministic last resort when the typed spec call fails and no legacy exists."""
    first = str(facts[0].get("text", "")) if facts else "The mechanism."
    return MentalObjectSpec(
        summary=text[:900] or first,
        mechanism=text[:900] or first,
        picture=text[:400] or first,
        maps_to=[first],
        breaks_at=["Not established by the claims."],
        viewer_can_predict=[first],
    )


def _fallback_treatments(
    facts: list[dict[str, Any]], ideas: list[ExplainIdea]
) -> list[TreatmentSpec]:
    """Deterministic last resort: one minimal treatment per idea."""
    out: list[TreatmentSpec] = []
    for i, idea in enumerate(ideas[:4]):
        allowed = {cid for cid in idea.claim_ids}
        own = [f for f in facts if str(f.get("id")) in allowed] or facts[:2]
        fact_text = " ".join(str(f.get("text", "")) for f in own[:2]) or "The facts."
        out.append(
            TreatmentSpec(
                title=f"Idea {i + 1}",
                mental_model=idea.idea,
                spatial_representation=fact_text[:400],
                what_moves_and_why=fact_text[:400],
                where_it_breaks="Not established by the claims.",
                viewer_can_predict=fact_text[:300],
            )
        )
    return out


def _short_fact_reply(facts: list[dict[str, Any]], text: str) -> str:
    """At-most-80-word reply built from the first facts; last resort only."""
    words: list[str] = []
    for f in facts[:4]:
        words.extend(str(f.get("text", "")).split())
        if len(words) >= 60:
            break
    return " ".join(words[:60]) or text[:200]


def _ideas_from_facts(facts: list[dict[str, Any]]) -> list[ExplainIdea]:
    ideas = [
        ExplainIdea(
            idea=(f"After this the viewer understands why the system works (fact {f.get('id')})."),
            claim_ids=[str(f.get("id"))],
        )
        for f in facts[:4]
    ]
    while len(ideas) < 4:
        ideas.append(ExplainIdea(idea="After this the viewer understands why the system works."))
    return ideas


def _fallback_stored_fields(
    facts: list[dict[str, Any]],
    text: str,
    legacy: LegacyTeaching | None,
) -> tuple[MentalObjectSpec, str]:
    """Use legacy synthesis fields when present; else build minimal ones from facts."""
    mo = legacy.mental_object if legacy else None
    if mo is None:
        mo = _fallback_mental_object(facts, text)
    reply = (legacy.summary_reply if legacy else None) or ""
    if not reply.strip():
        reply = _short_fact_reply(facts, text)
    return mo, reply


async def _write_treatments(
    *,
    ideas: list[ExplainIdea],
    owner_words: str,
    goal: str,
    facts: list[dict[str, Any]],
    base: dict[str, str],
    usages: list[dict[str, Any]],
    warnings: list[str],
) -> list[TreatmentSpec]:
    """The four treatments at the same time; each failure costs only itself."""
    other_ideas_by_index = [
        [other.idea for j, other in enumerate(ideas) if j != i] for i in range(len(ideas))
    ]
    treatment_results = await asyncio.gather(
        *(
            _step_explain_treatment(
                json.dumps(
                    {
                        "user_prompt": build_treatment_user_prompt(
                            owner_words=owner_words,
                            goal=goal,
                            facts=facts,
                            idea=idea,
                            other_ideas=others,
                        ),
                        **base,
                    }
                )
            )
            for idea, others in zip(ideas[:4], other_ideas_by_index, strict=False)
        ),
        return_exceptions=True,
    )
    treatments: list[TreatmentSpec] = []
    for i, res in enumerate(treatment_results):
        if isinstance(res, BaseException):
            warnings.append(
                f"treatment {i + 1} failed ({str(res)[:160]}); used a minimal treatment"
            )
            treatments.append(
                TreatmentSpec(
                    title=f"Idea {i + 1}",
                    mental_model=ideas[i].idea,
                    spatial_representation="See the facts listed for this idea.",
                    what_moves_and_why="See the facts listed for this idea.",
                    where_it_breaks="Not established by the claims.",
                    viewer_can_predict="See the facts listed for this idea.",
                )
            )
            continue
        parsed = json.loads(res)
        usages.append(parsed["usage"])
        treatments.append(ExplainTreatmentOut.model_validate(parsed["output"]).treatment)
    return treatments


async def run_explain_pipeline(
    *,
    owner_words: str,
    goal: str,
    facts: list[dict[str, Any]],
    owner_questions: list[str],
    legacy: LegacyTeaching | None = None,
    run_id: str = "",
    project_id: str = "",
) -> ExplainResult:
    """The explain-first pipeline.

    Level 1: two free drafts at the same time. Level 2: one pick that lists
    real faults. Level 3: one rewrite. Level 4: the typed spec turn and the
    divide, at the same time. Level 5: the four treatments, at the same time.
    Every failure falls back to the best text that exists; nothing is lost.
    """
    warnings: list[str] = []
    usages: list[dict[str, Any]] = []
    base = {"run_id": run_id, "project_id": project_id}
    note_kwargs = {
        "owner_words": owner_words,
        "goal": goal,
        "facts": facts,
        "owner_questions": owner_questions,
    }

    # 1. Two free explanations at once; one that fails costs only itself.
    draft_prompts = build_draft_user_prompt(**note_kwargs)
    results = await asyncio.gather(
        _step_explain_draft(json.dumps({"user_prompt": draft_prompts, **base})),
        _step_explain_draft(json.dumps({"user_prompt": draft_prompts, **base})),
        return_exceptions=True,
    )
    drafts: list[str] = []
    for label, res in zip(("draft 1", "draft 2"), results, strict=False):
        if isinstance(res, BaseException):
            warnings.append(f"the {label} failed ({str(res)[:160]}); kept the other draft")
            continue
        parsed = json.loads(res)
        usages.append(parsed["usage"])
        drafts.append(parsed["text"])
    if not drafts:
        mo, reply = _fallback_stored_fields(facts, "", legacy)
        treatments = (
            list(legacy.treatments)
            if legacy and legacy.treatments
            else _fallback_treatments(facts, _ideas_from_facts(facts))
        )
        warnings.append("both drafts failed; stored minimal teaching text")
        return ExplainResult(
            explanation="",
            mental_object=mo,
            summary_reply=reply,
            treatments=treatments,
            usages=usages,
            warnings=warnings,
            fallback=True,
        )

    # 2. One call chooses the better one and lists real faults against the facts.
    chosen_text = drafts[0]
    faults: list[ExplainFault] = []
    if len(drafts) == 2:
        try:
            pick_raw = await _step_explain_pick(
                json.dumps(
                    {
                        "user_prompt": build_pick_user_prompt(**note_kwargs, drafts=drafts),
                        **base,
                    }
                )
            )
            parsed = json.loads(pick_raw)
            usages.append(parsed["usage"])
            pick = ExplainPickOut.model_validate(parsed["output"])
            chosen_text = drafts[pick.chosen]
            faults = pick.faults
        except Exception as exc:
            warnings.append(f"the pick and fault check failed ({str(exc)[:160]}); kept draft 1")

    # 3. One rewrite with those faults. A failed rewrite keeps the picked draft.
    try:
        rewrite_raw = await _step_explain_rewrite(
            json.dumps(
                {
                    "user_prompt": build_rewrite_user_prompt(
                        **note_kwargs, draft=chosen_text, faults=faults
                    ),
                    **base,
                }
            )
        )
        parsed = json.loads(rewrite_raw)
        usages.append(parsed["usage"])
        chosen_text = parsed["text"]
    except Exception as exc:
        warnings.append(f"the rewrite failed ({str(exc)[:160]}); kept the picked draft")

    # 4. The typed spec turn and the divide, at the same time.
    spec_res, divide_res = await asyncio.gather(
        _step_explain_spec(
            json.dumps(
                {
                    "user_prompt": build_spec_user_prompt(**note_kwargs, text=chosen_text),
                    **base,
                }
            )
        ),
        _step_explain_divide(
            json.dumps({"user_prompt": build_divide_user_prompt(**note_kwargs), **base})
        ),
        return_exceptions=True,
    )
    spec: ExplainSpecOut | None = None
    if isinstance(spec_res, BaseException):
        warnings.append(f"the spec turn failed ({str(spec_res)[:160]}); used the fallback fields")
    else:
        parsed = json.loads(spec_res)
        usages.append(parsed["usage"])
        spec = ExplainSpecOut.model_validate(parsed["output"])
    ideas: list[ExplainIdea] | None = None
    if isinstance(divide_res, BaseException):
        warnings.append(f"the divide failed ({str(divide_res)[:160]}); used fallback ideas")
    else:
        parsed = json.loads(divide_res)
        usages.append(parsed["usage"])
        ideas = ExplainDivideOut.model_validate(parsed["output"]).ideas

    # 5. The four treatments, written at the same time. When the divide
    # failed, legacy treatments are kept when they exist.
    treatments: list[TreatmentSpec] = []
    divide_used_legacy = False
    if ideas is None and legacy and legacy.treatments:
        treatments = list(legacy.treatments)
        divide_used_legacy = True
    if not treatments:
        if ideas is None:
            ideas = _ideas_from_facts(facts)
        treatments = await _write_treatments(
            ideas=ideas,
            owner_words=owner_words,
            goal=goal,
            facts=facts,
            base=base,
            usages=usages,
            warnings=warnings,
        )
    if spec is not None:
        mental_object = spec.mental_object
        summary_reply = spec.summary_reply
    else:
        mental_object, summary_reply = _fallback_stored_fields(facts, chosen_text, legacy)
    return ExplainResult(
        explanation=chosen_text,
        mental_object=mental_object,
        summary_reply=summary_reply,
        treatments=treatments,
        usages=usages,
        warnings=warnings,
        fallback=spec is None or divide_used_legacy,
    )
