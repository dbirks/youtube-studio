"""The one way this package talks to a model.

Every call goes through ``retry_call`` (5, 15, 30, 60 s with jitter, up to
5 minutes) because the inference backend answers 429 "backend at capacity"
when busy. Text calls return plain spoken words; structured calls return a
typed contract and may carry an output validator whose ``ModelRetry`` makes
the model fix its own output before the call is considered done.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel
from pydantic_ai import Agent, RunContext
from pydantic_ai.models.openai import OpenAIChatModelSettings

from studio.director.config import (
    MIN_TOKENS_PER_S,
    RuntimeModels,
    build_chat_model,
    structured_output,
)
from studio.production.creative.schemas import Usage

from .retry import retry_call

MAX_TOKENS = 6144


def _settings(*, effort: str, temperature: float, max_tokens: int) -> Any:
    timeout = max(120.0, 60.0 + max_tokens / MIN_TOKENS_PER_S)
    return OpenAIChatModelSettings(
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
        openai_reasoning_effort=effort,  # type: ignore[typeddict-item]
    )


def _usage(result: object, step: str, model: str) -> Usage:
    usage = getattr(result, "usage", None)
    return Usage(
        step=step,
        model=model,
        requests=int(getattr(usage, "requests", 0) or 0),
        input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
        output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
    )


async def run_text_agent(
    *,
    system_prompt: str,
    user_prompt: str,
    models_cfg: RuntimeModels,
    model_name: str,
    step: str,
    effort: str = "none",
    temperature: float = 0.7,
    max_tokens: int = MAX_TOKENS,
) -> tuple[str, Usage]:
    """One spoken-words call: the result is the raw text, retries included."""

    async def call() -> tuple[str, Usage]:
        model = build_chat_model(model_name, models_cfg, role_hint=f"scripting_{step}")
        agent: Agent[None, str] = Agent(
            model,
            name=f"scripting_{step}",
            system_prompt=system_prompt,
            output_type=str,
            model_settings=_settings(effort=effort, temperature=temperature, max_tokens=max_tokens),
            retries=0,
        )
        result = await agent.run(user_prompt)
        text = str(result.output).strip()
        if not text:
            raise RuntimeError(f"scripting step '{step}' returned an empty completion")
        return text, _usage(result, f"scripting_{step}", model_name)

    return await retry_call(call, label=step)


async def run_struct_agent(
    *,
    system_prompt: str,
    user_prompt: str,
    schema: type[BaseModel],
    models_cfg: RuntimeModels,
    model_name: str,
    step: str,
    effort: str = "low",
    temperature: float = 0.2,
    max_tokens: int = MAX_TOKENS,
    validate: Callable[[Any], None] | None = None,
    deps: Any = None,
    retries: int | None = None,
) -> tuple[BaseModel, Usage]:
    """One typed call; ``validate`` raises ``ModelRetry`` to make the model fix
    its own output (bounded by the agent's retries)."""
    if retries is None:
        retries = 2 if validate is not None else 0

    async def call() -> tuple[BaseModel, Usage]:
        model = build_chat_model(model_name, models_cfg, role_hint=f"scripting_{step}")
        agent: Agent[Any, BaseModel] = Agent(
            model,
            name=f"scripting_{step}",
            deps_type=Any,
            system_prompt=system_prompt,
            output_type=structured_output(schema, model),
            model_settings=_settings(effort=effort, temperature=temperature, max_tokens=max_tokens),
            retries=retries,
        )

        @agent.output_validator
        def _check(ctx: RunContext[Any], out: BaseModel) -> BaseModel:
            if validate is not None:
                validate(out)
            return out

        result = await agent.run(user_prompt, deps=deps)
        return result.output, _usage(result, f"scripting_{step}", model_name)

    return await retry_call(call, label=step)
