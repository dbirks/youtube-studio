"""Creative production configuration: models, spool paths, and test overrides.

Model choices are evidence-driven: see ``tests/production_creative/live-notes.md``
for the DeepSeek vs Qwen4 comparisons and the rounds that chose the defaults.
Inference settings always come from ``studio.director.config`` so non-streamed
requests get a timeout covering the whole ``max_tokens`` budget.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Model defaults, updated from live evidence (script / scene code comparisons).
DEFAULT_SCRIPT_MODEL = "qwen4-35b-a3b"
DEFAULT_SCENE_MODEL = "qwen4-35b-a3b"
DEFAULT_VISION_MODEL = "qwen4-35b-a3b"

#: Scripts target measured narration duration in these bounds (seconds).
MIN_DURATION_S = 45.0
MAX_DURATION_S = 90.0
#: Max output budget for script / rewrite / critique calls.
SCRIPT_MAX_TOKENS = 12288
#: Every scene call returns the whole scene.ts inside JSON. Scenes reach about 27 KB
#: (measured 2026-12-20), and a revision of one ran out of 12000 tokens mid-JSON
#: ("token limit exceeded ... incomplete JSON"), twice in a row.
SCENE_MAX_TOKENS = 20000
REVIEW_MAX_TOKENS = 8192

#: Render review budgets from the task.
MAX_SCENE_FIX_ROUNDS = 5
MAX_VISUAL_ROUNDS = 4
#: Bounded model-output repairs in Pydantic AI.
MODEL_RETRIES = 2
SCRIPT_MODEL_RETRIES = 2

_OVERRIDES: dict[str, Any] = {}
_SETTINGS: Any = None


def set_creative_settings(settings: Any) -> None:
    """In-process settings override (tests/worker setup)."""
    global _SETTINGS
    _SETTINGS = settings


def creative_settings() -> Any:
    if _SETTINGS is not None:
        return _SETTINGS
    from studio.config import Settings

    return Settings()


def set_inference_client_factory(factory: Callable[..., Any] | None) -> None:
    _OVERRIDES["client_factory"] = factory


def set_checks_override(factory: Callable[..., Any] | None) -> None:
    _OVERRIDES["checks"] = factory


def set_final_sanity_override(factory: Callable[..., Any] | None) -> None:
    _OVERRIDES["final_sanity"] = factory


def set_frame_extract_override(factory: Callable[..., Any] | None) -> None:
    _OVERRIDES["frame_extract"] = factory


def set_compare_frame_override(factory: Callable[..., Any] | None) -> None:
    _OVERRIDES["compare_frame"] = factory


def override(name: str) -> Any | None:
    return _OVERRIDES.get(name)


def clear_creative_overrides() -> None:
    _OVERRIDES.clear()


def repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


def renderer_contract_path() -> Path:
    override_path = os.environ.get("STUDIO_CREATIVE_RENDERER_CONTRACT", "").strip()
    if override_path:
        return Path(override_path)
    return repo_root() / "docs" / "contracts" / "renderer.md"


def demo_scene_path() -> Path:
    override_path = os.environ.get("STUDIO_CREATIVE_DEMO_SCENE", "").strip()
    if override_path:
        return Path(override_path)
    return repo_root() / "renderer" / "demos" / "find-one-row" / "scene.ts"


def renderer_spool() -> Path:
    raw = os.environ.get("STUDIO_RENDERER_SPOOL", "").strip()
    if raw:
        return Path(raw)
    return repo_root() / "renderer" / "out" / "spool"


def work_root() -> Path:
    raw = os.environ.get("STUDIO_CREATIVE_WORK_DIR", "").strip()
    if raw:
        return Path(raw)
    settings = creative_settings()
    return Path(settings.media_dir) / "creative"


def script_model_name(models_cfg: Any) -> str:
    return os.environ.get("STUDIO_CREATIVE_SCRIPT_MODEL", "").strip() or DEFAULT_SCRIPT_MODEL


def scene_model_name(models_cfg: Any) -> str:
    return os.environ.get("STUDIO_CREATIVE_SCENE_MODEL", "").strip() or DEFAULT_SCENE_MODEL


def vision_model_name() -> str:
    return os.environ.get("STUDIO_CREATIVE_VISION_MODEL", "").strip() or DEFAULT_VISION_MODEL


def preview_deadline_s() -> float:
    return float(os.environ.get("STUDIO_CREATIVE_PREVIEW_DEADLINE_S", "180"))


def final_deadline_s(duration_ms: int) -> float:
    raw = os.environ.get("STUDIO_CREATIVE_FINAL_DEADLINE_S", "").strip()
    if raw:
        return float(raw)
    return max(600.0, (duration_ms / 1000.0) * 15.0)


def render_poll_interval_s() -> float:
    return float(os.environ.get("STUDIO_CREATIVE_RENDER_POLL_S", "0.5"))


@dataclass(frozen=True)
class CreativeLimits:
    max_scene_fix_rounds: int = MAX_SCENE_FIX_ROUNDS
    max_visual_rounds: int = MAX_VISUAL_ROUNDS


async def maybe_call_override(name: str, *args: Any, **kwargs: Any) -> Any:
    fn: Callable[..., Awaitable[Any] | Any] | None = override(name)
    if fn is None:
        raise RuntimeError(f"no override registered for {name}")
    result = fn(*args, **kwargs)
    if hasattr(result, "__await__"):
        return await result
    return result
