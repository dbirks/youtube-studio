"""Vision model calls: preview review, revision before/after comparison, pick first.

Frames are sent as PNG BinaryContent through Pydantic AI (OpenAI-compatible
multimodal content). Every review/compare finding is tied by code to a supplied
frame filename; malformed model output gets bounded repairs.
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
    scene_review_prompt,
)
from studio.production.creative.schemas import (
    PickFirst,
    RevisionComparison,
    Usage,
    VisualReview,
)


def _png(path: str | Path) -> BinaryContent:
    return BinaryContent(data=Path(path).read_bytes(), media_type="image/png")


def review_content(frames: list[dict[str, Any]]) -> list[Any]:
    parts: list[Any] = [
        "Review every frame below. Each appears first at full preview size "
        "(540x960) and then at phone size (270x480)."
    ]
    for frame in frames:
        parts.append(
            f"FRAME {frame['filename']} at {frame['at_ms']} ms, scene "
            f"'{frame['scene_title']}'. Line spoken at that moment: "
            f"{frame['spoken_line']}"
        )
        parts.append(_png(frame["full_path"]))
        parts.append(_png(frame["phone_path"]))
    parts.append(
        "Return VisualReview findings with frame, at_ms, severity, kind, "
        "problem and concrete change."
    )
    return parts


async def run_visual_review(
    frames: list[dict[str, Any]], models_cfg: RuntimeModels
) -> tuple[VisualReview, Usage]:
    model_name = vision_model_name()
    model = build_chat_model(model_name, models_cfg, role_hint="creative_visual_review")
    allowed = {str(frame["filename"]) for frame in frames}
    agent: Agent[set[str], VisualReview] = Agent(
        model,
        name="visual_review",
        deps_type=set,
        system_prompt=scene_review_prompt(),
        output_type=structured_output(VisualReview, model),
        model_settings=build_model_settings(effort="low", max_tokens=REVIEW_MAX_TOKENS),
        retries=MODEL_RETRIES,
    )

    last_bad: list[list[str]] = []

    @agent.output_validator
    def _check(ctx: RunContext[set[str]], out: VisualReview) -> VisualReview:
        bad = [finding.frame for finding in out.findings if finding.frame not in ctx.deps]
        if bad:
            last_bad.append(bad)
            raise ModelRetry(
                f"Each finding.frame must be one of the supplied preview filenames "
                f"{sorted(ctx.deps)}; these were unknown: {sorted(set(bad))}"
            )
        return out

    try:
        result = await agent.run(review_content(frames), deps=allowed)
    except UnexpectedModelBehavior as exc:
        detail = f"; unknown frames on last try: {sorted(set(last_bad[-1]))}" if last_bad else ""
        raise ModelRepairFailed(
            "The visual review model returned invalid findings" + detail + "."
        ) from exc
    return result.output, _usage(result, model_name, "visual_review")


async def run_revision_compare(
    requests: list[dict[str, Any]], frames: list[dict[str, Any]], models_cfg: RuntimeModels
) -> tuple[RevisionComparison, Usage]:
    """Compare before and after frames at each remarked time, one outcome per request."""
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
            if outcome.quote != next(
                request["quote"] for request in requests if str(request["id"]) == outcome.request_id
            ):
                raise ModelRetry(
                    f"quote for {outcome.request_id} must be the owner's exact request quote"
                )
        return out

    parts: list[Any] = ["Before and after frames at each remarked time."]
    for request in requests:
        parts.append(
            f"REQUEST id={request['id']} at {request['at_ms']} ms in scene "
            f"'{request.get('scene_title', '')}', the owner's quote: \"{request['quote']}\""
        )
    before_map: dict[str, dict[str, Any]] = {}
    after_map: dict[str, dict[str, Any]] = {}
    for frame in frames:
        request_id = str(frame["request_id"])
        side = str(frame["side"])
        target = before_map if side == "before" else after_map
        target.setdefault(request_id, frame)
        parts.append(
            f"{side.upper()} frame {frame['filename']} for request {request_id} at "
            f"{frame['at_ms']} ms"
        )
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
