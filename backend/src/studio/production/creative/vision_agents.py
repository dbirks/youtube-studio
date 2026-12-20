"""Vision model calls: the scene sheet judge, revision comparison, pick first.

Frames are sent as PNG BinaryContent through Pydantic AI (OpenAI-compatible
multimodal content). Sheet answers, filenames and request order are validated
by code with bounded model-output repairs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic_ai import Agent, BinaryContent, ModelRetry, RunContext, UnexpectedModelBehavior

from studio.director.config import (
    RuntimeModels,
    build_chat_model,
    build_model_settings,
    structured_output,
)
from studio.production.creative.agents import ModelRepairFailed, _usage
from studio.production.creative.config import (
    MODEL_RETRIES,
    REVIEW_MAX_TOKENS,
    vision_model_name,
)
from studio.production.creative.prompts import (
    pick_first_prompt,
    revision_compare_prompt,
    scene_judge_prompt,
)
from studio.production.creative.scene import SceneJudge
from studio.production.creative.schemas import PickFirst, RevisionComparison, Usage
from studio.production.creative.scripting.retry import retry_call


def _png(path: str | Path) -> BinaryContent:
    return BinaryContent(data=Path(path).read_bytes(), media_type="image/png")


async def run_scene_judge(
    sheets: list[dict[str, Any]], models_cfg: RuntimeModels
) -> tuple[SceneJudge, Usage]:
    """Judge all finished sheets at once; pick one and name at most three misses."""
    model_name = vision_model_name()
    model = build_chat_model(model_name, models_cfg, role_hint="creative_scene_judge")
    expected = {str(sheet["id"]): list(sheet["sentences"]) for sheet in sheets}
    order = list(expected)

    agent: Agent[dict[str, list[dict[str, Any]]], SceneJudge] = Agent(
        model,
        name="scene_judge",
        deps_type=dict,
        system_prompt=scene_judge_prompt(),
        output_type=structured_output(SceneJudge, model),
        model_settings=build_model_settings(
            effort="none", max_tokens=max(8192, REVIEW_MAX_TOKENS), timeout_s=300.0
        ),
        retries=MODEL_RETRIES,
    )
    last_bad: list[str] = []

    @agent.output_validator
    def _check(ctx: RunContext[dict[str, list[dict[str, Any]]]], out: SceneJudge) -> SceneJudge:
        answered = [item.scene for item in out.scene_answers]
        if answered != order:
            last_bad.append(f"scene_answers {answered} instead of {order}")
            raise ModelRetry(
                "Answer 'with the sound off and ignoring name tags, would you know what "
                f"happens?' for every sheet in this order: {order}"
            )
        if out.best not in ctx.deps:
            last_bad.append(f"best {out.best!r} not in sheets")
            raise ModelRetry(f"best must be one of the sheet ids: {order}")
        allowed = {str(item["line_id"]) for item in ctx.deps[out.best]}
        seen: set[str] = set()
        for miss in out.misses:
            if miss.line_id not in allowed:
                last_bad.append(f"miss {miss.line_id!r} not in winner {out.best}")
                raise ModelRetry(
                    f"misses must name sentences of the winner {out.best}: {sorted(allowed)}"
                )
            if miss.line_id in seen:
                last_bad.append(f"duplicate miss {miss.line_id!r}")
                raise ModelRetry("each miss sentence must be named once")
            seen.add(miss.line_id)
        if len(out.misses) > 3:
            raise ModelRetry("name at most three sentences")
        return out

    parts: list[Any] = [
        f"One sheet per candidate scene ({len(sheets)} sheets). Each sheet has three pictures "
        "per spoken sentence, in order (after the start, the middle, before the end), with "
        "the sentence printed under each picture."
    ]
    for sheet in sheets:
        parts.append(f'SCENE "{sheet["id"]}" sheet:')
        parts.append(_png(sheet["path"]))
        parts.append("Sentences on this sheet, in order:")
        for entry in sheet["sentences"]:
            parts.append(f'- {entry["line_id"]}: "{entry["text"]}"')
    parts.append(
        "First, for every sheet in order, answer: with the sound off and ignoring every name "
        "tag, heading or label that only names a thing, would you know what happens? (would_know "
        "and a short why). Words the things hold (the word or value looked up, a count that "
        "changes) do count. Then pick ONE sheet id as best: which one shows what happens by what "
        "moves, lights up, joins or goes away, not by which tags appear? A sentence whose pictures "
        "differ only in tags does not show what it says. Say briefly why, and name at most three "
        "sentences of the winner that do not show what they say. Return SceneJudge."
    )

    async def call():
        try:
            return await agent.run(parts, deps=expected)
        except UnexpectedModelBehavior as exc:
            detail = f"; last problem: {last_bad[-1]}" if last_bad else ""
            raise ModelRepairFailed(
                "The scene sheet judge returned invalid answers" + detail + "."
            ) from exc

    result = await retry_call(call, label="scene_judge")
    return result.output, _usage(result, model_name, "scene_judge")


async def run_revision_compare(
    requests: list[dict[str, Any]], frames: list[dict[str, Any]], models_cfg: RuntimeModels
) -> tuple[RevisionComparison, Usage]:
    """Compare before and after frames at the times each remark names: the
    sentences the remark's quote points at, or the whole video when it names no
    single sentence; one outcome per request (ADR 0020 follow-up)."""
    model_name = vision_model_name()
    model = build_chat_model(model_name, models_cfg, role_hint="creative_compare")
    allowed = {str(frame["filename"]) for frame in frames}
    expected_ids = [str(request["id"]) for request in requests]
    agent: Agent[tuple[list[str], set[str]], RevisionComparison] = Agent(
        model,
        name="revision_compare",
        deps_type=tuple,
        system_prompt=revision_compare_prompt(),
        output_type=structured_output(RevisionComparison, model),
        model_settings=build_model_settings(effort="low", max_tokens=REVIEW_MAX_TOKENS),
        retries=MODEL_RETRIES,
    )

    @agent.output_validator
    def _check(
        ctx: RunContext[tuple[list[str], set[str]]], out: RevisionComparison
    ) -> RevisionComparison:
        ids, filenames = ctx.deps
        got = [outcome.request_id for outcome in out.outcomes]
        if got != ids:
            raise ModelRetry(
                f"Return exactly one outcome per request in this order: {ids}; got {got}"
            )
        for outcome in out.outcomes:
            if outcome.after_frame not in filenames or outcome.before_frame not in filenames:
                raise ModelRetry(
                    "before_frame and after_frame must be supplied frame filenames: "
                    f"{sorted(filenames)}"
                )
            # The quote is known from the request id: take it from there instead of asking the
            # model to echo it exactly (seen live: a quote with odd punctuation, "Only show
            # numbers. The narration says.", was retyped every retry and failed the revision).
            outcome.quote = next(
                request["quote"] for request in requests if str(request["id"]) == outcome.request_id
            )
        return out

    parts: list[Any] = [
        "Before and after frames at the times each remark names: the sentence "
        "the remark's quote points at (its own time in each video), or the "
        "whole video when it names no single sentence."
    ]
    for request in requests:
        line = (
            f"REQUEST id={request['id']} at {request['at_ms']} ms in scene "
            f"'{request.get('scene_title', '')}', the owner's quote: \"{request['quote']}\""
        )
        named = request.get("named_sentences") or []
        if named:
            line += " The remark names the sentence(s): " + "; ".join(
                f'{entry.get("line_id", "")}: "{entry.get("text", "")}"' for entry in named
            )
        parts.append(line)
    before_map: dict[str, dict[str, Any]] = {}
    after_map: dict[str, dict[str, Any]] = {}
    for frame in frames:
        request_id = str(frame["request_id"])
        side = str(frame["side"])
        target = before_map if side == "before" else after_map
        target.setdefault(request_id, frame)
        frame_line = (
            f"{side.upper()} frame {frame['filename']} for request {request_id} at "
            f"{frame['at_ms']} ms"
        )
        if frame.get("line_id"):
            frame_line += f" (sentence {frame['line_id']}"
            if frame.get("sentence"):
                frame_line += f': "{frame["sentence"]}"'
            frame_line += ")"
        parts.append(frame_line)
        parts.append(_png(frame["path"]))
    parts.append(
        "Return RevisionComparison with outcomes in request order, exact quote, status "
        "done/partly/not_done, before_frame and after_frame filenames, and concrete detail."
    )
    try:
        result = await agent.run(parts, deps=(expected_ids, allowed))
    except UnexpectedModelBehavior as exc:
        raise ModelRepairFailed(
            "The after-render vision comparison returned invalid outcomes."
        ) from exc
    return result.output, _usage(result, model_name, "revision_compare")


async def run_pick_first(
    candidates: list[dict[str, Any]], models_cfg: RuntimeModels
) -> tuple[PickFirst, Usage]:
    """One sentence choosing which candidate to watch first from its frames."""
    model_name = vision_model_name()
    model = build_chat_model(model_name, models_cfg, role_hint="creative_pick")
    allowed = {str(candidate["revision_id"]) for candidate in candidates}
    agent: Agent[set[str], PickFirst] = Agent(
        model,
        name="pick_first",
        deps_type=set,
        system_prompt=pick_first_prompt(),
        output_type=structured_output(PickFirst, model),
        model_settings=build_model_settings(effort="low", max_tokens=2048),
        retries=MODEL_RETRIES,
    )

    @agent.output_validator
    def _check(ctx: RunContext[set[str]], out: PickFirst) -> PickFirst:
        if out.revision_id not in ctx.deps:
            raise ModelRetry(f"revision_id must be one of the candidates: {sorted(ctx.deps)}")
        if "\n" in out.sentence:
            raise ModelRetry("sentence must be one plain line")
        return out

    parts: list[Any] = ["Final frames from each candidate revision."]
    for candidate in candidates:
        parts.append(f"Candidate revision_id={candidate['revision_id']}: {candidate['title']}")
        for frame in candidate["frames"]:
            parts.append(f"frame {frame['filename']}")
            parts.append(_png(frame["path"]))
    parts.append("Return PickFirst with the revision id to watch first and one sentence why.")
    try:
        result = await agent.run(parts, deps=allowed)
    except UnexpectedModelBehavior as exc:
        raise ModelRepairFailed("The pick-first vision model returned invalid output.") from exc
    return result.output, _usage(result, model_name, "pick_first")
