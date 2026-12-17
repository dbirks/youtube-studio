"""Director configuration: models, inference credentials, and concurrency limits."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic_ai import PromptedOutput
from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIChatModelSettings
from pydantic_ai.providers.openai import OpenAIProvider
from sqlalchemy import create_engine, text

from studio.config import Settings

DEFAULT_DIRECTOR_MODEL = "deepseek-v4-1-flash"
DEFAULT_IMAGE_MODEL = "deepseek-v4-1-flash"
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


def _dev_fallback_base_url() -> str | None:
    """Read local development endpoint config if STUDIO_INFERENCE_BASE_URL is unset."""
    models_json = Path.home() / ".pi" / "agent" / "models.json"
    if not models_json.is_file():
        return None
    try:
        data = json.loads(models_json.read_text(encoding="utf-8"))
        url = data.get("providers", {}).get("collective", {}).get("baseUrl")
        return str(url).rstrip("/") if url else None
    except (OSError, ValueError, AttributeError):
        return None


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


def build_model_settings(
    *, effort: str = "low", max_tokens: int = 6144, timeout_s: float = 120.0
) -> OpenAIChatModelSettings:
    """Bounded reasoning and output budget so reasoning models finish reliably.

    The reply is not streamed, so the timeout must cover writing all of max_tokens:
    a shorter one cuts off a healthy answer and then pays for it again on every retry.
    """
    timeout_s = max(timeout_s, 60.0 + max_tokens / MIN_TOKENS_PER_S)
    return OpenAIChatModelSettings(
        openai_reasoning_effort=effort,  # type: ignore[typeddict-item]
        max_tokens=max_tokens,
        timeout=timeout_s,
    )


def structured_output(schema: type[Any], model: Model) -> Any:
    """Use PromptedOutput for OpenAI-compatible reasoning models to avoid ToolOutput loops."""
    if isinstance(model, OpenAIChatModel):
        return PromptedOutput(schema)
    return schema
