"""The one way this package talks to a model.

Every call goes through ``run_with_model_resilience`` (studio.director.config),
the same central wrapper the director agents use: a reasoning-starved answer is
retried with double the budget (x2, x4, capped at 32768), and the inference
backend's 429 "backend at capacity"/503 is waited out with exponential backoff
and jitter (10, 20, 40, 80, 160 s; the server's Retry-After honoured) before the
call fails. Text calls return plain spoken words; structured calls return a
typed contract and may carry an output validator whose ``ModelRetry`` makes the
model fix its own output before the call is considered done.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel
from pydantic_ai import Agent, RunContext
from pydantic_ai.models.openai import OpenAIChatModelSettings

from studio.director.config import (
    RuntimeModels,
    build_chat_model,
    effective_max_tokens,
    min_timeout_for_budget,
    run_with_model_resilience,
    structured_output,
)
from studio.production.creative.schemas import Usage

logger = logging.getLogger("studio.production.creative.scripting")

MAX_TOKENS = 6144


def _settings(*, effort: str, temperature: float, max_tokens: int) -> Any:
    max_tokens = effective_max_tokens(effort, max_tokens)
    timeout = max(120.0, min_timeout_for_budget(max_tokens))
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
    budget = effective_max_tokens(effort, max_tokens)

    async def call(budget_used: int | None) -> tuple[str, Usage]:
        model = build_chat_model(model_name, models_cfg, role_hint=f"scripting_{step}")
        agent: Agent[None, str] = Agent(
            model,
            name=f"scripting_{step}",
            system_prompt=system_prompt,
            output_type=str,
            model_settings=_settings(
                effort=effort,
                temperature=temperature,
                max_tokens=budget_used if budget_used is not None else budget,
            ),
            retries=0,
        )
        result = await agent.run(user_prompt)
        text = str(result.output).strip()
        if not text:
            raise RuntimeError(f"scripting step '{step}' returned an empty completion")
        return text, _usage(result, f"scripting_{step}", model_name)

    return await run_with_model_resilience(call, budget=budget, step=step, logger=logger)


async def run_struct_agent[T: BaseModel](
    *,
    system_prompt: str,
    user_prompt: str,
    schema: type[T],
    models_cfg: RuntimeModels,
    model_name: str,
    step: str,
    effort: str = "low",
    temperature: float = 0.2,
    max_tokens: int = MAX_TOKENS,
    validate: Callable[[T], None] | None = None,
    deps: Any = None,
    retries: int | None = None,
) -> tuple[T, Usage]:
    """One typed call; ``validate`` raises ``ModelRetry`` to make the model fix
    its own output (bounded by the agent's retries)."""
    if retries is None:
        retries = 2 if validate is not None else 0
    budget = effective_max_tokens(effort, max_tokens)

    async def call(budget_used: int | None) -> tuple[T, Usage]:
        model = build_chat_model(model_name, models_cfg, role_hint=f"scripting_{step}")
        agent: Agent[Any, T] = Agent(
            model,
            name=f"scripting_{step}",
            deps_type=Any,
            system_prompt=system_prompt,
            output_type=structured_output(schema, model),
            model_settings=_settings(
                effort=effort,
                temperature=temperature,
                max_tokens=budget_used if budget_used is not None else budget,
            ),
            retries=retries,
        )

        @agent.output_validator
        def _check(ctx: RunContext[Any], out: T) -> T:
            if validate is not None:
                validate(out)
            return out

        result = await agent.run(user_prompt, deps=deps)
        return result.output, _usage(result, f"scripting_{step}", model_name)

    return await run_with_model_resilience(call, budget=budget, step=step, logger=logger)
