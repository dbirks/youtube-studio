"""Director configuration: models, inference credentials, and concurrency limits."""

from __future__ import annotations

import asyncio
import logging
import os
import random
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic_ai import PromptedOutput
from pydantic_ai.exceptions import (
    ModelConnectionError,
    ModelHTTPError,
    ModelOverloadedError,
    ModelRateLimitError,
    ModelServerError,
    ModelTimeoutError,
    ModelUnavailableError,
    OutputTokenLimitExceeded,
)
from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIChatModelSettings
from pydantic_ai.providers.openai import OpenAIProvider
from sqlalchemy import create_engine, text

from studio.config import Settings
from studio.core.inference import dev_fallback_base_url as _dev_fallback_base_url

DEFAULT_DIRECTOR_MODEL = "qwen4-35b-a3b"
DEFAULT_IMAGE_MODEL = "qwen4-35b-a3b"
DEFAULT_TASK_MODEL = "qwen4-35b-a3b"
DEFAULT_DBOS_SCHEMA = "dbos_director"

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
os.environ.setdefault("PYDANTIC_AI_NO_VERSION_CHECK", "1")

#: Optional test override: (role_or_model_name, task_title) -> pydantic-ai Model.
_model_override: Callable[[str, str], Model] | None = None


def set_model_override(factory: Callable[[str, str], Model] | None) -> None:
    """Register a deterministic test model factory (None clears it)."""
    global _model_override
    _model_override = factory


def get_model_override() -> Callable[[str, str], Model] | None:
    return _model_override


def sync_dsn(database_url: str) -> str:
    """Convert async SQLAlchemy DSN to sync psycopg DSN."""
    if database_url.startswith("postgresql+psycopg://"):
        return "postgresql://" + database_url.removeprefix("postgresql+psycopg://")
    return database_url


def sqlalchemy_sync_url(database_url: str) -> str:
    if database_url.startswith("postgresql://"):
        return "postgresql+psycopg://" + database_url.removeprefix("postgresql://")
    return database_url


@dataclass(frozen=True)
class RuntimeModels:
    director_model: str
    image_model: str
    task_model: str
    asr_model: str
    asr_word_model: str
    base_url: str | None
    api_key: str | None


@dataclass(frozen=True)
class RuntimeLimits:
    max_concurrent_tasks: int
    max_depth: int


def load_runtime_config(
    settings: Settings | None = None,
) -> tuple[RuntimeModels, RuntimeLimits]:
    """Read models and limits from the settings table with env/code defaults."""
    cfg = settings if settings is not None else Settings()
    models_data: dict[str, Any] = {}
    models_secrets: dict[str, Any] = {}
    limits_data: dict[str, Any] = {}

    engine = create_engine(sqlalchemy_sync_url(cfg.database_url), pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT section, data, secrets FROM setting "
                        "WHERE section IN ('models', 'limits')"
                    )
                )
                .mappings()
                .all()
            )
            for row in rows:
                if row["section"] == "models":
                    models_data = dict(row["data"] or {})
                    models_secrets = dict(row["secrets"] or {})
                elif row["section"] == "limits":
                    limits_data = dict(row["data"] or {})
    finally:
        engine.dispose()

    base_url = (
        str(models_data.get("inference_base_url") or "").strip()
        or (cfg.inference_base_url or "").strip()
        or os.environ.get("STUDIO_INFERENCE_BASE_URL", "").strip()
        or _dev_fallback_base_url()
    )
    if base_url:
        base_url = base_url.rstrip("/")
    else:
        base_url = None

    secret_key = models_secrets.get("inference_api_key")
    api_key: str | None = None
    if isinstance(secret_key, str) and secret_key.strip():
        api_key = secret_key.strip()
    elif cfg.inference_api_key is not None:
        api_key = cfg.inference_api_key.get_secret_value().strip() or None
    if not api_key:
        env_key = os.environ.get("LLMC_API_KEY") or os.environ.get("STUDIO_INFERENCE_API_KEY")
        api_key = env_key.strip() if env_key and env_key.strip() else None

    models = RuntimeModels(
        director_model=str(models_data.get("director_model") or DEFAULT_DIRECTOR_MODEL),
        image_model=str(models_data.get("image_model") or DEFAULT_IMAGE_MODEL),
        task_model=str(models_data.get("task_model") or DEFAULT_TASK_MODEL),
        asr_model=str(models_data.get("asr_model") or cfg.asr_model),
        asr_word_model=str(models_data.get("asr_word_model") or cfg.asr_word_model),
        base_url=base_url,
        api_key=api_key,
    )
    raw_conc = int(limits_data.get("max_concurrent_tasks", 3))
    raw_depth = int(limits_data.get("max_depth", 2))
    limits = RuntimeLimits(
        max_concurrent_tasks=max(1, min(raw_conc, 16)),
        max_depth=max(1, min(raw_depth, 2)),
    )
    return models, limits


def build_chat_model(model_name: str, models_cfg: RuntimeModels, *, role_hint: str = "") -> Model:
    """Construct a Pydantic AI model (or use test override when registered)."""
    if _model_override is not None:
        return _model_override(model_name, role_hint)
    if not models_cfg.base_url:
        raise RuntimeError("Inference base URL is not configured")
    provider = OpenAIProvider(base_url=models_cfg.base_url, api_key=models_cfg.api_key or "")
    return OpenAIChatModel(model_name, provider=provider)


#: Slowest generation speed to plan for; deepseek-v4-1-flash measured 34 tokens/s on
#: 2026-12-17 with one request, and two projects may share the server.
MIN_TOKENS_PER_S = 18.0

#: Completion-budget floor while reasoning is on. qwen4-35b-a3b reasons before it answers
#: whenever reasoning is on, and the endpoint counts reasoning tokens against the completion
#: budget (measured 2026-12-19 against the live provider, one call per call site: a small
#: structured check spent 1096 tokens on reasoning alone, and a 200-token budget was used up
#: by thinking before any answer existed). The floor leaves that measured reasoning room plus
#: two typical answers; a budget above it is kept. See
#: docs/research/2026-12-19-qwen4-token-budgets.md.
REASONING_TOKEN_FLOOR = 4096


def effective_max_tokens(effort: str, max_tokens: int) -> int:
    """Completion budget for one call: reasoning-on calls never run below the floor.

    Call sites that build their own settings (explain, the scripting calls) must go
    through this so a small budget cannot be starved by reasoning; see
    docs/research/2026-12-19-qwen4-token-budgets.md.
    """
    if effort != "none":
        return max(max_tokens, REASONING_TOKEN_FLOOR)
    return max_tokens


def min_timeout_for_budget(max_tokens: int) -> float:
    """Seconds of wall time needed to write ``max_tokens`` at the slowest speed."""
    return 60.0 + max_tokens / MIN_TOKENS_PER_S


def build_model_settings(
    *, effort: str = "low", max_tokens: int = 6144, timeout_s: float = 120.0
) -> OpenAIChatModelSettings:
    """Bounded reasoning and output budget so reasoning models finish reliably.

    While reasoning is on, thinking shares the completion budget with the answer, so a small
    budget can be exhausted by reasoning before any answer is written; ``max_tokens`` is then
    lifted to ``REASONING_TOKEN_FLOOR``. ``effort="none"`` turns reasoning off on the endpoint
    (verified live, reasoning tokens 0 in every measured call), so those budgets stay as set.

    The reply is not streamed, so the timeout must cover writing all of max_tokens:
    a shorter one cuts off a healthy answer and then pays for it again on every retry.
    """
    max_tokens = effective_max_tokens(effort, max_tokens)
    timeout_s = max(timeout_s, min_timeout_for_budget(max_tokens))
    return OpenAIChatModelSettings(
        openai_reasoning_effort=effort,  # type: ignore[typeddict-item]
        max_tokens=max_tokens,
        timeout=timeout_s,
    )


def is_reasoning_starved_error(exc: BaseException) -> bool:
    """True when the model spent the whole completion budget on reasoning before any answer.

    pydantic-ai raises ``OutputTokenLimitExceeded`` when a response ends with finish_reason
    'length' and nothing usable was written; the endpoint's own wording is matched too, in case
    another transport surfaces it as a plain error.
    """
    if isinstance(exc, OutputTokenLimitExceeded):
        return True
    message = str(exc).lower()
    return "token limit" in message and "before any response" in message


async def run_with_doubled_budget(factory: Callable[[int], Awaitable[Any]], *, budget: int) -> Any:
    """Run ``factory(budget)``; if reasoning starved the answer, run it once with double the budget.

    ``factory`` takes the completion budget in tokens and awaits one model call. Retrying once
    covers a budget that reasoning nearly fills; a second starvation is a real limit and is
    raised, so a runaway model cannot keep doubling. Call sites that build their own settings
    (explain, claim_support, the scripting calls) should wrap their call with this instead of
    ending the step on a reasoning-starved answer.
    """
    try:
        return await factory(budget)
    except Exception as exc:
        if not is_reasoning_starved_error(exc):
            raise
        return await factory(budget * 2)


#: How many times a reasoning-starved answer is retried with double the budget
#: (x2, then x4). A starvation beyond that is a real limit, not a budget mistake.
MAX_STARVED_RETRIES = 2

#: Hard cap on the completion budget a starvation retry may ask for.
MAX_STARVED_RETRY_BUDGET = 32768

#: Backoff ladder for a busy backend (429 "backend at capacity", 503/5xx): seconds
#: to wait before retry number 1..5. Total waiting stays under ~6 minutes so a stop
#: is felt promptly and queued work does not pile up behind one call.
CAPACITY_BACKOFF_DELAYS_S = (10.0, 20.0, 40.0, 80.0, 160.0)

#: Shorter ladder for connection blips (transport errors, timeouts): they are usually
#: brief, and the full ladder would stretch a dead endpoint into tens of minutes.
BLIP_BACKOFF_DELAYS_S = (10.0, 20.0)

#: Added to every backoff wait so concurrent callers do not retry in lockstep.
BACKOFF_JITTER_S = 2.0

#: A server ``Retry-After`` hint larger than this is capped; the ladder continues after.
MAX_RETRY_AFTER_S = 300.0

#: pydantic-ai's own categories for "the backend is busy or unavailable".
_BUSY_MODEL_ERRORS = (
    ModelRateLimitError,  # 429, including the endpoint's "backend at capacity"
    ModelOverloadedError,  # 503
    ModelUnavailableError,
    ModelServerError,  # 5xx
    ModelTimeoutError,  # the request timed out waiting for the backend
)


def is_capacity_error(exc: BaseException) -> bool:
    """True when the backend is busy or unavailable and waiting can help.

    Matches 429/408/5xx as pydantic-ai raises them, its busy categories, and the
    endpoint's own "backend at capacity" wording surfacing as a plain error through
    another transport. Quota/billing errors are deliberately excluded: waiting
    will not help those.
    """
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, _BUSY_MODEL_ERRORS):
            return True
        if isinstance(seen, ModelHTTPError) and (
            seen.status_code in (408, 429) or seen.status_code >= 500
        ):
            return True
        message = str(seen).lower()
        if "at capacity" in message or "too many requests" in message or "rate limit" in message:
            return True
        seen = seen.__cause__
    return False


def is_connection_blip(exc: BaseException) -> bool:
    """True for a connection/transport blip: brief, usually worth a short wait."""
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(
            seen, (ModelConnectionError, httpx.TransportError, TimeoutError, ConnectionError)
        ):
            return True
        seen = seen.__cause__
    return False


def retry_after_seconds(exc: BaseException) -> float | None:
    """The server's Retry-After hint in seconds, if it sent one (capped).

    pydantic-ai parses the header onto ``ModelAPIError.retry_after`` and keeps the
    raw headers on ``ModelHTTPError``; both are checked, down the cause chain.
    """
    seen: BaseException | None = exc
    while seen is not None:
        value = getattr(seen, "retry_after", None)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return min(float(value), MAX_RETRY_AFTER_S)
        headers = getattr(seen, "headers", None)
        if isinstance(headers, dict):
            raw = headers.get("retry-after")
            if raw:
                try:
                    return min(max(0.0, float(str(raw).strip())), MAX_RETRY_AFTER_S)
                except ValueError:
                    pass  # an HTTP-date we do not parse: fall back to the ladder
        seen = seen.__cause__
    return None


async def run_with_model_resilience(
    factory: Callable[[int | None], Awaitable[Any]],
    *,
    budget: int | None,
    step: str,
    logger: logging.Logger | None = None,
    max_starved_retries: int = MAX_STARVED_RETRIES,
    budget_cap: int = MAX_STARVED_RETRY_BUDGET,
    capacity_delays: Sequence[float] = CAPACITY_BACKOFF_DELAYS_S,
    blip_delays: Sequence[float] = BLIP_BACKOFF_DELAYS_S,
) -> Any:
    """Run ``factory(budget)`` against the model, surviving the two ways a healthy
    request fails on a busy reasoning backend.

    1. Reasoning starvation (``OutputTokenLimitExceeded``, i.e. finish=length with no
       output): the whole budget went to thinking, so retry with double the budget,
       up to ``max_starved_retries`` times (x2, x4), capped at ``budget_cap``; a
       starvation at the cap is a real limit and is raised. Each retry logs one
       WARNING with the step and the new budget.
    2. A busy backend (429 "backend at capacity", 503/5xx): exponential backoff with
       jitter (``capacity_delays``), honouring the server's ``Retry-After`` hint.
       ``asyncio.sleep`` keeps cancellation working, so a stop during a wait ends
       promptly. These waits are not model failures: callers record a failure only
       when the driver gives up for good.

    ``factory`` receives the effective completion budget (or None when the call
    carries none) and must apply it to the model call itself. One WARNING per retry
    carries the step name.
    """
    current_budget = budget
    starved_attempts = 0
    capacity_waits = 0
    blip_waits = 0
    while True:
        try:
            return await factory(current_budget)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if is_reasoning_starved_error(exc) and starved_attempts < max_starved_retries:
                starved_attempts += 1
                if current_budget is None:
                    next_budget: int | None = REASONING_TOKEN_FLOOR
                else:
                    next_budget = min(current_budget * 2, budget_cap)
                if (
                    current_budget is not None
                    and next_budget is not None
                    and next_budget <= current_budget
                ):
                    raise  # already at the cap: doubling cannot help
                if logger is not None:
                    logger.warning(
                        "Reasoning starved %s (budget %s): retrying with budget %s (%d/%d)",
                        step,
                        current_budget,
                        next_budget,
                        starved_attempts,
                        max_starved_retries,
                    )
                current_budget = next_budget
                continue
            if is_capacity_error(exc) and capacity_waits < len(capacity_delays):
                # The endpoint answers "backend at capacity" with Retry-After: 1, which
                # would turn the ladder into five one-second retries; the hint can only
                # lengthen the wait, never shorten it.
                ladder_s = capacity_delays[capacity_waits] + random.uniform(0.0, BACKOFF_JITTER_S)
                wait_s = max(retry_after_seconds(exc) or 0.0, ladder_s)
                capacity_waits += 1
                if logger is not None:
                    logger.warning(
                        "Busy backend on %s: waiting %.0fs before retry (%d/%d): %s",
                        step,
                        wait_s,
                        capacity_waits,
                        len(capacity_delays),
                        exc,
                    )
                await asyncio.sleep(wait_s)
                continue
            if is_connection_blip(exc) and blip_waits < len(blip_delays):
                wait_s = blip_delays[blip_waits] + random.uniform(0.0, BACKOFF_JITTER_S)
                blip_waits += 1
                if logger is not None:
                    logger.warning(
                        "Connection blip on %s: waiting %.0fs before retry (%d/%d): %s",
                        step,
                        wait_s,
                        blip_waits,
                        len(blip_delays),
                        exc,
                    )
                await asyncio.sleep(wait_s)
                continue
            raise


def structured_output(schema: type[Any], model: Model) -> Any:
    """Use PromptedOutput for OpenAI-compatible reasoning models to avoid ToolOutput loops."""
    if isinstance(model, OpenAIChatModel):
        return PromptedOutput(schema)
    return schema
