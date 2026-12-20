"""Viewer-facing publish/export descriptions.

The mental object is an internal working note: it can carry raw config
identifiers (``engram_layer_ids [1, 14]``), run-on sentences and notes
addressed to the owner ("You asked for a plain verdict"). None of that
belongs in a public YouTube description or an export details file.

This module builds the default description from the script's opening
(rewritten by one model call when a model call is supplied, otherwise a
deterministic fallback from the script's first sentences, supplemented
from the mental object only with guard-passing sentences), and guards
every candidate body before it is used. Sources are appended by the
callers, unchanged.
"""

from __future__ import annotations

import os
import re
from collections.abc import Awaitable, Callable

from studio.config import Settings

#: A model call that rewrites the script opening into a viewer description.
ModelCall = Callable[[str, dict, str], Awaitable[str]]

_SNAKE_CASE_RE = re.compile(r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b")
_BRACKET_LIST_RE = re.compile(r"\[[^\]]*\]")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")

MAX_SENTENCES = 3


def is_viewer_safe(text: str) -> bool:
    """True when *text* may be shown to viewers as a description body.

    Rejects owner-addressed notes ("You asked ..."), raw snake_case
    identifiers/config keys, and bracket lists such as ``[1, 14]``.
    """
    if not text or not text.strip():
        return False
    if "you asked" in text.lower():
        return False
    if _SNAKE_CASE_RE.search(text):
        return False
    if _BRACKET_LIST_RE.search(text):
        return False
    return True


def split_sentences(text: str) -> list[str]:
    """Split *text* into sentences, keeping terminal punctuation."""
    cleaned = re.sub(r"\s+", " ", text or "").strip()
    if not cleaned:
        return []
    return [part.strip() for part in _SENTENCE_RE.split(cleaned) if part.strip()]


def _safe_sentences(text: str, limit: int) -> list[str]:
    return [s for s in split_sentences(text) if is_viewer_safe(s)][:limit]


def fallback_description(script_text: str, mental_object: dict | None, title: str) -> str:
    """Deterministic viewer description: the script's opening, then the
    mental object, guard-passing sentences only, at most three."""
    sentences: list[str] = []
    sentences.extend(_safe_sentences(script_text, 2))
    if len(sentences) < 2:
        mo = dict(mental_object or {})
        for key in ("summary", "picture", "mechanism"):
            if len(sentences) >= 2:
                break
            sentences.extend(_safe_sentences(str(mo.get(key) or ""), 1))
    if not sentences:
        title_text = (title or "").strip()
        if title_text and is_viewer_safe(title_text):
            sentences.append(
                title_text if title_text.endswith((".", "!", "?")) else f"{title_text}."
            )
    return " ".join(sentences[:MAX_SENTENCES])


async def generate_viewer_description(
    script_text: str,
    mental_object: dict | None,
    title: str,
    *,
    model_call: ModelCall | None = None,
) -> str:
    """One model rewrite when *model_call* is given, else the fallback.

    A model result that fails the guard, is empty, or has more than
    ``MAX_SENTENCES`` sentences falls back deterministically; a failed
    call falls back too. The result is never the raw mental object.
    """
    if model_call is not None:
        try:
            candidate = (await model_call(script_text, dict(mental_object or {}), title)).strip()
        except Exception:  # noqa: BLE001 - any model failure uses the fallback
            candidate = ""
        if candidate and is_viewer_safe(candidate):
            sentences = split_sentences(candidate)
            if 1 <= len(sentences) <= MAX_SENTENCES:
                return " ".join(sentences)
    return fallback_description(script_text, mental_object, title)


def model_enabled() -> bool:
    """True only when the owner opts into a model rewrite for descriptions."""
    return os.environ.get("STUDIO_PUBLISH_DESCRIPTION_MODEL") == "1"


def make_model_call(settings: Settings) -> ModelCall:
    """Build a model call on the existing scripting path (one call).

    Uses ``run_text_agent`` with the director runtime config, so retries
    and capacity backoff are the shared ones. Imported lazily so importing
    this module never pulls the model stack into request-time code that
    only needs the deterministic fallback.
    """

    async def _call(script_text: str, mental_object: dict, title: str) -> str:
        from studio.director.config import load_runtime_config
        from studio.production.creative.scripting.calls import run_text_agent

        models_cfg, _limits = load_runtime_config(settings)
        text, _usage = await run_text_agent(
            system_prompt=(
                "Rewrite the opening of a video script as a public YouTube "
                "description for viewers. Write 2-3 plain sentences saying "
                "what the video shows. Use only numbers exactly as the "
                "script states them. Never use raw identifiers, config "
                "keys, snake_case names, or bracket lists, and never "
                "address the owner or mention what was asked for. Output "
                "only the description sentences."
            ),
            user_prompt=(
                f"Title: {title}\nScript opening:\n{script_text[:2000]}\n"
                f"Mental object (internal note, do not copy verbatim):\n"
                f"{mental_object.get('summary', '')} "
                f"{mental_object.get('picture', '')} "
                f"{mental_object.get('mechanism', '')}"
            ),
            models_cfg=models_cfg,
            model_name=models_cfg.task_model,
            step="publish_description",
            effort="none",
            temperature=0.3,
            max_tokens=256,
        )
        return text

    return _call
