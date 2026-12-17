"""Pydantic AI runners for the script stage: write, critique-only, one rewrite.

All requests are non-streamed; settings come from ``build_model_settings`` so
the timeout covers writing the whole token budget at the slowest planned rate.
"""

from __future__ import annotations

import os
from typing import Any

from pydantic_ai import Agent, ModelRetry, RunContext, UnexpectedModelBehavior

from studio.director.config import (
    RuntimeModels,
    build_chat_model,
    build_model_settings,
    structured_output,
)
from studio.production.creative.claims import script_text, validate_screen_script
from studio.production.creative.config import (
    MODEL_RETRIES,
    SCRIPT_MAX_TOKENS,
    SCRIPT_MODEL_RETRIES,
    script_model_name,
)
from studio.production.creative.prompts import (
    script_critique_prompt,
    script_rewrite_prompt,
    script_system_prompt,
)
from studio.production.creative.schemas import (
    ScreenScript,
    ScriptCritique,
    Usage,
)


class ModelRepairFailed(RuntimeError):
    """Raised in plain words when model output stays invalid after bounded repairs."""


def _usage(result: Any, model_name: str, step: str) -> Usage:
    usage = getattr(result, "usage", None)
    return Usage(
        step=step,
        model=model_name,
        requests=int(getattr(usage, "requests", 0) or 0),
        input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
        output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
    )


async def run_script_agent(
    prompt: str, ledger: dict[str, dict], models_cfg: RuntimeModels
) -> tuple[ScreenScript, Usage]:
    model_name = script_model_name(models_cfg)
    model = build_chat_model(model_name, models_cfg, role_hint="creative_script")
    agent: Agent[dict[str, dict], ScreenScript] = Agent(
        model,
        name="creative_script",
        deps_type=dict,
        system_prompt=script_system_prompt(),
        output_type=structured_output(ScreenScript, model),
        model_settings=build_model_settings(effort="low", max_tokens=SCRIPT_MAX_TOKENS),
        retries=SCRIPT_MODEL_RETRIES,
    )

    last_errors: list[list[str]] = []

    @agent.output_validator
    def _check(ctx: RunContext[dict[str, dict]], out: ScreenScript) -> ScreenScript:
        errors = validate_screen_script(out, ctx.deps)
        if errors:
            last_errors.append(errors)
            raise ModelRetry("Fix these script problems:\n- " + "\n- ".join(errors))
        return out

    try:
        result = await agent.run(prompt, deps=ledger)
    except UnexpectedModelBehavior as exc:
        detail = "; ".join(last_errors[-1][:3]) if last_errors else ""
        raise ModelRepairFailed(
            "The script model did not produce a valid 45 to 90 second script "
            "after two repairs." + (f" Last problem: {detail}" if detail else "")
        ) from exc
    return result.output, _usage(result, model_name, "script")


async def run_script_critique(
    original: ScreenScript, models_cfg: RuntimeModels
) -> tuple[ScriptCritique, Usage]:
    """Second model call reads ONLY the script text (no research/claims)."""
    model_name = script_model_name(models_cfg)
    model = build_chat_model(model_name, models_cfg, role_hint="creative_critique")
    agent = Agent(
        model,
        name="script_critique",
        system_prompt=script_critique_prompt(),
        output_type=structured_output(ScriptCritique, model),
        model_settings=build_model_settings(effort="low", max_tokens=6144),
        retries=MODEL_RETRIES,
    )
    try:
        result = await agent.run(f"Script:\n{script_text(original)}")
    except UnexpectedModelBehavior as exc:
        raise ModelRepairFailed("The script critique did not return valid output.") from exc
    return result.output, _usage(result, model_name, "script_critique")


async def run_script_rewrite(
    original: ScreenScript,
    critique: ScriptCritique,
    context_prompt: str,
    ledger: dict[str, dict],
    models_cfg: RuntimeModels,
) -> tuple[ScreenScript, Usage]:
    """One rewrite from the original script + critique + source context."""
    model_name = script_model_name(models_cfg)
    model = build_chat_model(model_name, models_cfg, role_hint="creative_rewrite")
    agent: Agent[dict[str, dict], ScreenScript] = Agent(
        model,
        name="script_rewrite",
        deps_type=dict,
        system_prompt=script_rewrite_prompt(),
        output_type=structured_output(ScreenScript, model),
        model_settings=build_model_settings(
            effort=os.environ.get("STUDIO_CREATIVE_REWRITE_EFFORT", "none"),
            max_tokens=SCRIPT_MAX_TOKENS,
        ),
        retries=SCRIPT_MODEL_RETRIES,
    )

    last_errors: list[list[str]] = []

    @agent.output_validator
    def _check(ctx: RunContext[dict[str, dict]], out: ScreenScript) -> ScreenScript:
        errors = validate_screen_script(out, ctx.deps)
        if errors:
            last_errors.append(errors)
            raise ModelRetry("Fix these script problems:\n- " + "\n- ".join(errors))
        return out

    prompt = (
        "Original ScreenScript JSON (preserve line ids for unchanged lines, line claim_ids,"
        " scenes and markers):\n"
        + original.model_dump_json(indent=1)
        + "\n\nIndependent critique:\n"
        + f"Can now predict: {critique.can_predict}\n"
        + f"Unclear: {critique.unclear}\n"
        + f"Sounds generic: {critique.sounds_generic}\n\n"
        + "Source context:\n"
        + context_prompt
        + "\n\nReturn the complete rewritten ScreenScript "
        "with the same line ids for unchanged lines."
    )
    try:
        result = await agent.run(prompt, deps=ledger)
    except UnexpectedModelBehavior as exc:
        detail = "; ".join(last_errors[-1][:3]) if last_errors else ""
        raise ModelRepairFailed(
            "The single script rewrite stayed invalid after two repairs."
            + (f" Last problem: {detail}" if detail else "")
        ) from exc
    return result.output, _usage(result, model_name, "script_rewrite")


async def run_revision_script_agent(
    prompt: str, ledger: dict[str, dict], models_cfg: RuntimeModels
) -> tuple[ScreenScript, Usage]:
    from studio.production.creative.prompts import revision_script_prompt

    model_name = script_model_name(models_cfg)
    model = build_chat_model(model_name, models_cfg, role_hint="creative_revision_script")
    agent: Agent[dict[str, dict], ScreenScript] = Agent(
        model,
        name="revision_script",
        deps_type=dict,
        system_prompt=revision_script_prompt(),
        output_type=structured_output(ScreenScript, model),
        model_settings=build_model_settings(effort="low", max_tokens=SCRIPT_MAX_TOKENS),
        retries=SCRIPT_MODEL_RETRIES,
    )

    last_errors: list[list[str]] = []

    @agent.output_validator
    def _check(ctx: RunContext[dict[str, dict]], out: ScreenScript) -> ScreenScript:
        errors = validate_screen_script(out, ctx.deps)
        if errors:
            last_errors.append(errors)
            raise ModelRetry("Fix these script problems:\n- " + "\n- ".join(errors))
        return out

    try:
        result = await agent.run(prompt, deps=ledger)
    except UnexpectedModelBehavior as exc:
        detail = "; ".join(last_errors[-1][:3]) if last_errors else ""
        raise ModelRepairFailed(
            "The revision script model did not produce a valid edited script "
            "after two repairs." + (f" Last problem: {detail}" if detail else "")
        ) from exc
    return result.output, _usage(result, model_name, "revision_script")
