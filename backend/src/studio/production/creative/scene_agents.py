"""Scene-code agents for the example-led, plan-first scene method.

Three plans are written at once from three treatment angles, each read by a
sound-off viewer and rewritten, then the viewer picks the best two. Code is
written from those plans ("The plan to build, exactly:"). Compile errors go
back at most three times; the sheet judge's changes go back at most twice.
Every call uses the scripting retry ladder for 429 / temporary errors.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent, BinaryContent, UnexpectedModelBehavior
from pydantic_ai.models.openai import OpenAIChatModelSettings

from studio.director.config import (
    RuntimeModels,
    build_chat_model,
    structured_output,
)
from studio.production.creative.config import (
    MODEL_RETRIES,
    SCENE_MAX_TOKENS,
    scene_model_name,
)
from studio.production.creative.prompts import (
    owner_guidance_block,
    plan_viewer_prompt,
    scene_compile_fix_prompt,
    scene_edit_prompt,
    scene_plan_prompt,
    scene_revision_prompt,
    scene_system_prompt,
)
from studio.production.creative.scene import object_table_text
from studio.production.creative.schemas import SceneCodeOut, Usage
from studio.production.creative.scripting.retry import retry_call

PLAN_MAX_TOKENS = 8000


logger = logging.getLogger(__name__)


def _log_model_failure(label: str, exc: UnexpectedModelBehavior) -> None:
    """The scene model's own reason (it is otherwise lost behind a plain RuntimeError)."""
    body = (exc.body or "")[:1500]
    logger.warning("%s: the model output was unusable: %s; body: %s", label, exc.message, body)


class SceneRevisionOut(BaseModel):
    """The revised plan sentence and the edited scene code for a remark."""

    model_config = ConfigDict(extra="forbid")

    plan: str = Field(min_length=1)
    scene_ts: str = Field(min_length=1)


def _error_lines(scene_ts: str, error_text: str) -> str:
    """The exact source lines the compiler names, with their line numbers."""
    lines = scene_ts.splitlines()
    numbers = sorted(
        {int(match.group(1)) for match in re.finditer(r"scene\.ts:(\d+):(\d+)", error_text)}
    )
    named = []
    for number in numbers[:24]:
        source = lines[number - 1].strip() if 0 < number <= len(lines) else "(no such line)"
        named.append(f"line {number}: {source}")
    return "\n".join(named) or "(no line positions in the error)"


def _clean_code(text: str) -> str:
    """Strip accidental markdown fences around the returned scene source."""
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()
    return stripped + "\n"


def _usage(result: object, step: str, model: str) -> Usage:
    usage = getattr(result, "usage", None)
    return Usage(
        step=step,
        model=model,
        requests=int(getattr(usage, "requests", 0) or 0),
        input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
        output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
    )


def _settings(*, effort: str, temperature: float, max_tokens: int) -> Any:
    # The whole budget must fit in the timeout: 20000 tokens at the measured ~60 tokens/s.
    timeout = min(420.0, max(90.0, 60.0 + max_tokens / 60.0))
    return OpenAIChatModelSettings(
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
        openai_reasoning_effort=effort,  # type: ignore[typeddict-item]
    )


def _plan_text_call(
    *,
    role_hint: str,
    system_prompt: str,
    prompt: str,
    models_cfg: RuntimeModels,
    temperature: float = 0.7,
) -> Any:
    """One plain-text planning call (effort none, fast); wrap with retry_call."""
    model_name = scene_model_name(models_cfg)
    model = build_chat_model(model_name, models_cfg, role_hint=role_hint)
    agent: Agent[None, str] = Agent(
        model,
        name=role_hint,
        system_prompt=system_prompt,
        output_type=str,
        model_settings=_settings(
            effort="none", temperature=temperature, max_tokens=PLAN_MAX_TOKENS
        ),
        retries=MODEL_RETRIES,
    )

    async def call() -> tuple[str, Usage]:
        try:
            result = await agent.run(prompt)
        except UnexpectedModelBehavior as exc:
            _log_model_failure(f"the {role_hint} did not return text", exc)
            raise RuntimeError(f"the {role_hint} did not return text") from exc
        text = str(result.output).strip()
        if not text:
            raise RuntimeError(f"the {role_hint} returned empty text")
        return text, _usage(result, role_hint, model_name)

    return call


def _scene_agent(
    *,
    role_hint: str,
    models_cfg: RuntimeModels,
    effort: str,
    temperature: float,
    output_type: Any = SceneCodeOut,
    model_name_override: str | None = None,
) -> tuple[Any, Any, str]:
    model_name = model_name_override or scene_model_name(models_cfg)
    model = build_chat_model(model_name, models_cfg, role_hint=role_hint)
    agent = Agent(
        model,
        name=role_hint,
        system_prompt=scene_system_prompt(),
        output_type=structured_output(output_type, model),
        model_settings=_settings(
            effort=effort, temperature=temperature, max_tokens=SCENE_MAX_TOKENS
        ),
        retries=MODEL_RETRIES,
    )
    return agent, model, model_name


def scene_candidate_angles(treatment: dict[str, Any], count: int = 3) -> list[str]:
    """Up to three different ways to look at it, taken from the treatment's own words."""
    keys = ("mental_model", "spatial_representation", "what_moves_and_why")
    angles: list[str] = []
    for key in keys:
        value = str(treatment.get(key) or "").strip()
        if value and value not in angles:
            angles.append(value)
    for key in ("title", "where_it_breaks", "viewer_can_predict", "angle", "summary"):
        value = str(treatment.get(key) or "").strip()
        if len(angles) >= count:
            break
        if value and value not in angles:
            angles.append(value)
    while len(angles) < count:
        base = angles[-1] if angles else str(treatment.get("title") or "the mechanism")
        angles.append(base)
    return angles[:count]


async def run_plan_initial(
    *, speech: str, angle: str, models_cfg: RuntimeModels, guidance: str = ""
) -> tuple[str, Usage]:
    """One plan without code or toolkit types, temperature 0.9.

    ``guidance`` is the owner's accepted visual text: it goes on top of the
    plan prompt when it is not empty and never overrides the speech.
    """
    block = owner_guidance_block(guidance)
    prefix = f"{block}\n\n" if block else ""
    call = _plan_text_call(
        role_hint="creative_scene_plan",
        system_prompt=scene_plan_prompt(),
        prompt=f"{prefix}{speech}\n\nOne way to look at it (from the treatment): {angle}",
        models_cfg=models_cfg,
        temperature=0.9,
    )
    return await retry_call(call, label="scene_plan")


async def run_plan_critic(*, plan: str, models_cfg: RuntimeModels) -> tuple[str, Usage]:
    """A sound-off viewer reads one plan and says where the thread is lost."""
    call = _plan_text_call(
        role_hint="creative_scene_plan_viewer",
        system_prompt=plan_viewer_prompt(),
        prompt=plan,
        models_cfg=models_cfg,
        temperature=0.6,
    )
    return await retry_call(call, label="plan_viewer")


async def run_plan_rewrite(
    *,
    speech: str,
    angle: str,
    initial_plan: str,
    critic: str,
    models_cfg: RuntimeModels,
    guidance: str = "",
) -> tuple[str, Usage]:
    """The plan written again after the sound-off viewer's critique."""
    block = owner_guidance_block(guidance)
    prefix = f"{block}\n\n" if block else ""
    call = _plan_text_call(
        role_hint="creative_scene_plan_rewrite",
        system_prompt=scene_plan_prompt(),
        prompt=(
            f"{prefix}{speech}\n\nOne way to look at it (from the treatment): {angle}\n\n"
            f"First plan:\n{initial_plan}\n\nA viewer without sound says:\n{critic}\n\n"
            "Write the plan again, better. Keep what works and keep the object table at the "
            "end: | object | from | until |."
        ),
        models_cfg=models_cfg,
        temperature=0.7,
    )
    return await retry_call(call, label="plan_rewrite")


async def run_scene_code_from_plan(
    *, speech: str, angle: str, plan: str, models_cfg: RuntimeModels, guidance: str = ""
) -> tuple[str, Usage]:
    """Write code for one plan, exactly as planned; no plan picking before code."""
    agent, _model, model_name = _scene_agent(
        role_hint="creative_scene_candidate",
        models_cfg=models_cfg,
        effort=os.environ.get("STUDIO_CREATIVE_SCENE_EFFORT", "none").strip() or "none",
        temperature=0.8,
    )
    block = owner_guidance_block(guidance)
    prefix = f"{block}\n\n" if block else ""
    prompt = (
        f"{prefix}{speech}\n\nOne way to look at it (from the treatment): {angle}"
        f"\n\nThe plan to build, exactly:\n{plan}"
        f"\n\nObject table from the plan (each object gets its k.during):\n"
        f"{object_table_text(plan)}"
    )

    async def call() -> tuple[str, Usage]:
        try:
            result = await agent.run(prompt)
        except UnexpectedModelBehavior as exc:
            _log_model_failure("the scene writer did not return valid scene code", exc)
            raise RuntimeError("the scene writer did not return valid scene code") from exc
        return _clean_code(result.output.scene_ts), _usage(result, "scene_candidate", model_name)

    return await retry_call(call, label="scene_candidate")


async def run_scene_compile_fix(
    *,
    scene_ts: str,
    error_text: str,
    speech: str,
    models_cfg: RuntimeModels,
    role_hint: str = "creative_scene_fix",
) -> tuple[str, Usage]:
    """Send a compile/run error back to the writer for one bounded repair."""
    agent, _model, model_name = _scene_agent(
        role_hint=role_hint,
        models_cfg=models_cfg,
        effort=os.environ.get("STUDIO_CREATIVE_SCENE_EFFORT", "none").strip() or "none",
        temperature=0.6,
    )
    prompt = (
        "Renderer error (includes scene.ts line/column diagnostics):\n"
        + error_text
        + "\n\nExact lines named by the compiler:\n"
        + _error_lines(scene_ts, error_text)
        + "\n\nSpeech and markers:\n"
        + speech
        + "\n\nCurrent scene.ts:\n"
        + scene_ts
        + "\n\n"
        + scene_compile_fix_prompt()
    )

    async def call() -> tuple[str, Usage]:
        try:
            result = await agent.run(prompt)
        except UnexpectedModelBehavior as exc:
            _log_model_failure("the scene writer did not return a valid compile fix", exc)
            raise RuntimeError("the scene writer did not return a valid compile fix") from exc
        return _clean_code(result.output.scene_ts), _usage(result, "scene_fix", model_name)

    return await retry_call(call, label="scene_compile_fix")


async def run_scene_during_fix(
    *,
    scene_ts: str,
    missing: list[str],
    plan: str,
    speech: str,
    models_cfg: RuntimeModels,
    role_hint: str = "creative_scene_during_fix",
) -> tuple[str, Usage]:
    """Send missing k.during object names back to the writer; not a stop reason."""
    agent, _model, model_name = _scene_agent(
        role_hint=role_hint,
        models_cfg=models_cfg,
        effort=os.environ.get("STUDIO_CREATIVE_SCENE_EFFORT", "none").strip() or "none",
        temperature=0.6,
    )
    prompt = (
        "Problems reported by the plan table check:\n- "
        + "\n- ".join(missing)
        + "\n\nObject table (from the plan):\n"
        + object_table_text(plan)
        + "\n\nSpeech and markers:\n"
        + speech
        + "\n\nCurrent scene.ts:\n"
        + scene_ts
        + "\n\nFor every object with no k.during call yet, add k.during(from, until | null, "
        "..., things) exactly as the table says. Every object that appears or leaves must also "
        "be shown in a k.shots show list while it is there. Keep the rest of the scene working. "
        "Return the complete scene.ts in SceneCodeOut."
    )

    async def call() -> tuple[str, Usage]:
        try:
            result = await agent.run(prompt)
        except UnexpectedModelBehavior as exc:
            _log_model_failure("the scene writer did not return a during fix", exc)
            raise RuntimeError("the scene writer did not return a during fix") from exc
        return _clean_code(result.output.scene_ts), _usage(result, "scene_during_fix", model_name)

    return await retry_call(call, label="scene_during_fix")


async def run_scene_edit(
    *,
    scene_ts: str,
    plan: str,
    misses: list[dict[str, str]],
    word_facts: list[str],
    silence_facts: list[str],
    during_problems: list[str],
    sentences: list[dict[str, Any]],
    layout_facts: list[str],
    size_facts: list[str],
    static_facts: list[str] | None = None,
    speech: str,
    models_cfg: RuntimeModels,
) -> tuple[str, Usage]:
    """Fix only the sentences the judge named and the empty moments the check found."""
    texts = {str(item["line_id"]): str(item["text"]) for item in sentences}
    named = [
        f'- {item["line_id"]}: "{texts.get(str(item["line_id"]), "")}" -- {item["why"]}'
        for item in misses
    ]
    prompt = (
        "Speech and markers:\n"
        + speech
        + "\n\nThe plan to build:\n"
        + plan
        + "\n\nObject table (each object keeps its k.during):\n"
        + object_table_text(plan)
        + "\n\nSentences the judge named that do not show what they say:\n"
        + ("\n".join(named) or "- none")
        + "\n\nOn-screen words and numbers that are wrong or missing:\n"
        + ("\n".join(word_facts) or "- none")
        + "\n\nEmpty moments found by the code check:\n"
        + ("\n".join(silence_facts) or "- none")
        + "\n\nObject-table problems found by the code check:\n"
        + ("\n".join(during_problems) or "- none")
        + (
            "\n\nPicture stretches that never changed while the narration moved on:\n"
            + "\n".join(static_facts)
            if static_facts
            else ""
        )
        + "\n\nCurrent scene.ts:\n"
        + scene_ts
        + "\n\nMeasured layout facts:\n"
        + "\n".join(layout_facts)
        + "\n\nMeasured size facts:\n"
        + "\n".join(size_facts)
        + "\n\n"
        + scene_edit_prompt()
    )
    agent, _model, model_name = _scene_agent(
        role_hint="creative_scene_edit",
        models_cfg=models_cfg,
        effort=os.environ.get("STUDIO_CREATIVE_SCENE_EFFORT", "none").strip() or "none",
        temperature=0.6,
    )

    async def call() -> tuple[str, Usage]:
        try:
            result = await agent.run(prompt)
        except UnexpectedModelBehavior as exc:
            _log_model_failure("the scene writer did not return a valid edit", exc)
            raise RuntimeError("the scene writer did not return a valid edit") from exc
        return _clean_code(result.output.scene_ts), _usage(result, "scene_edit", model_name)

    return await retry_call(call, label="scene_edit")


def _png(path: str | Path) -> BinaryContent:
    return BinaryContent(data=Path(path).read_bytes(), media_type="image/png")


async def run_revision_scene(
    *,
    previous_code: str,
    previous_plan: str = "",
    requests_json: str,
    context_prompt: str,
    models_cfg: RuntimeModels,
    frames: list[dict[str, Any]] | None = None,
    guidance: str = "",
) -> tuple[str, str, Usage]:
    """Revise the plan sentence for each remark first, then edit the scene code."""
    requests = json.loads(requests_json)
    lines = []
    for request in requests:
        lines.append(
            f"- REQUEST id={request.get('id', '')} at {int(request.get('at_ms', 0))} ms in scene "
            f"'{request.get('scene_title', '')}', the owner's quote: \"{request.get('quote', '')}\""
        )
    parts: list[Any] = []
    block = owner_guidance_block(guidance)
    if block:
        parts.append(block)
    parts.append(scene_revision_prompt())
    parts.append(context_prompt)
    parts.append(
        "Remarks to satisfy (change only what is asked):\n" + ("\n".join(lines) or "- none")
    )
    for frame in frames or []:
        parts.append(
            f"FRAME for request {frame['request_id']} at {int(frame['at_ms'])} ms: "
            f"{Path(frame['path']).name}"
        )
        parts.append(_png(frame["path"]))
    parts.append("Current plan:\n" + (previous_plan or "(no plan stored)"))
    parts.append("Current scene.ts:\n" + previous_code)
    parts.append("Return SceneRevisionOut with the revised plan and edited scene.ts.")
    agent, _model, model_name = _scene_agent(
        role_hint="creative_revision_scene",
        models_cfg=models_cfg,
        effort=os.environ.get("STUDIO_CREATIVE_SCENE_EFFORT", "none").strip() or "none",
        temperature=0.6,
        output_type=SceneRevisionOut,
    )

    async def call() -> tuple[str, str, Usage]:
        try:
            result = await agent.run(parts)
        except UnexpectedModelBehavior as exc:
            _log_model_failure("the revision scene writer did not return valid code", exc)
            raise RuntimeError("the revision scene writer did not return valid code") from exc
        return (
            _clean_code(result.output.scene_ts),
            result.output.plan.strip(),
            _usage(result, "revision_scene", model_name),
        )

    return await retry_call(call, label="revision_scene")
