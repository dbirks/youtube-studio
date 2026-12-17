"""Pydantic AI scene-code agents: initial composition, error fixes, review fixes.

Each call receives the kit reference from the renderer contract and one demo
source explicitly as an API example (never as the look to copy).
"""

from __future__ import annotations

import os

from pydantic_ai import Agent, UnexpectedModelBehavior

from studio.director.config import (
    RuntimeModels,
    build_chat_model,
    build_model_settings,
    structured_output,
)
from studio.production.creative.agents import ModelRepairFailed, _usage
from studio.production.creative.config import (
    MODEL_RETRIES,
    SCENE_MAX_TOKENS,
    scene_model_name,
)
from studio.production.creative.prompts import (
    demo_api_example,
    kit_reference,
    revision_scene_prompt,
    scene_fix_prompt,
    scene_initial_prompt,
    scene_review_fix_prompt,
)
from studio.production.creative.schemas import SceneCodeOut, Usage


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


def _scene_agent(
    system_instruction: str, role_hint: str, models_cfg: RuntimeModels
) -> Agent[None, SceneCodeOut]:
    model_name = scene_model_name(models_cfg)
    model = build_chat_model(model_name, models_cfg, role_hint=role_hint)
    system = (
        system_instruction
        + "\n\n--- SceneKit API reference (from docs/contracts/renderer.md) ---\n"
        + kit_reference()
        + "\n\n--- Demo scene source: API example ONLY, not the look or layout ---\n"
        + demo_api_example()
    )
    effort = os.environ.get("STUDIO_CREATIVE_SCENE_EFFORT", "none").strip() or "none"
    max_tokens = int(os.environ.get("STUDIO_CREATIVE_SCENE_MAX_TOKENS", str(SCENE_MAX_TOKENS)))
    agent = Agent(
        model,
        name=role_hint,
        system_prompt=system,
        output_type=structured_output(SceneCodeOut, model),
        model_settings=build_model_settings(effort=effort, max_tokens=max_tokens),
        retries=MODEL_RETRIES,
    )

    return agent


async def run_scene_initial(context_prompt: str, models_cfg: RuntimeModels) -> tuple[str, Usage]:
    agent = _scene_agent(scene_initial_prompt(), "creative_scene", models_cfg)
    try:
        result = await agent.run(context_prompt)
    except UnexpectedModelBehavior as exc:
        raise ModelRepairFailed("The scene model did not return valid scene code.") from exc
    return _clean_code(result.output.scene_ts), _usage(
        result, scene_model_name(models_cfg), "scene"
    )


async def run_scene_fix_error(
    *,
    scene_ts: str,
    error_text: str,
    context_prompt: str,
    models_cfg: RuntimeModels,
) -> tuple[str, Usage]:
    agent = _scene_agent(scene_fix_prompt(), "creative_scene_fix", models_cfg)
    prompt = (
        "Renderer error (includes scene.ts line/column diagnostics):\n"
        + error_text
        + "\n\nCurrent scene.ts:\n"
        + scene_ts
        + "\n\nComposition brief:\n"
        + context_prompt
        + "\n\nReturn the complete corrected scene.ts in SceneCodeOut."
    )
    try:
        result = await agent.run(prompt)
    except UnexpectedModelBehavior as exc:
        raise ModelRepairFailed("The scene model did not return a valid error fix.") from exc
    return _clean_code(result.output.scene_ts), _usage(
        result, scene_model_name(models_cfg), "scene_fix_error"
    )


async def run_scene_fix_review(
    *,
    scene_ts: str,
    findings_json: str,
    layout_problems_json: str,
    context_prompt: str,
    models_cfg: RuntimeModels,
) -> tuple[str, Usage]:
    agent = _scene_agent(scene_review_fix_prompt(), "creative_scene_review_fix", models_cfg)
    prompt = (
        "Visual review findings (frame, time, problem, concrete change):\n"
        + findings_json
        + "\n\nAutomatic layout problems (frame code, message):\n"
        + layout_problems_json
        + "\n\nCurrent scene.ts:\n"
        + scene_ts
        + "\n\nComposition brief and timed script:\n"
        + context_prompt
        + "\n\nCarry out every concrete change and return the complete corrected scene.ts."
    )
    try:
        result = await agent.run(prompt)
    except UnexpectedModelBehavior as exc:
        raise ModelRepairFailed("The scene model did not return a valid review fix.") from exc
    return _clean_code(result.output.scene_ts), _usage(
        result, scene_model_name(models_cfg), "scene_fix_review"
    )


async def run_revision_scene(
    *,
    previous_code: str,
    requests_json: str,
    context_prompt: str,
    models_cfg: RuntimeModels,
) -> tuple[str, Usage]:
    agent = _scene_agent(revision_scene_prompt(), "creative_revision_scene", models_cfg)
    prompt = (
        "Previous scene.ts:\n"
        + previous_code
        + "\n\nthe owner's change requests (each quotes the owner):\n"
        + requests_json
        + "\n\nNew timed script, treatment and marker times:\n"
        + context_prompt
        + "\n\nReturn the complete edited scene.ts in SceneCodeOut."
    )
    try:
        result = await agent.run(prompt)
    except UnexpectedModelBehavior as exc:
        raise ModelRepairFailed("The revision scene model did not return valid code.") from exc
    return _clean_code(result.output.scene_ts), _usage(
        result, scene_model_name(models_cfg), "revision_scene"
    )
