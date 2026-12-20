"""Viewer-facing publish/export descriptions.

The live export-details text (2026-12-19) leaked the internal mental
object: raw config identifiers, bracket lists and a note to the owner.
These tests pin the guard, the deterministic fallback and draft handling.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from studio.core.services.description import (
    fallback_description,
    generate_viewer_description,
    is_viewer_safe,
)
from studio.core.services.export import _details_text
from studio.core.services.publish_page import _resolve_fields

LIVE_BAD = (
    "It points at one row of a very large table. The row is projected once "
    "into a shared value, and four gates decide how much of it enters that "
    "layer's hidden state. DeepSeek calls the same primitive Engram its "
    "inference config lists engram_layer_ids [1, 14] with tables of "
    "384,006,168 and 384,016,682 rows. Qwen calls it n-gram embedding "
    "Qwen4-35B-A3B's config lists ple_layer_ids [2] and ngram_size 3. "
    "You asked for a plain verdict: one idea, two names, plus a "
    "memory-addressed lookup with contextual gating."
)

SCRIPT = (
    "A lookup table stores answers in advance. "
    "Reading one row is cheaper than computing the answer each time. "
    "The model still decides how much of the row to use."
)
MENTAL = {"summary": LIVE_BAD, "picture": "A shelf with one row per token."}


def test_live_text_is_rejected_by_guard() -> None:
    assert not is_viewer_safe(LIVE_BAD)
    assert not is_viewer_safe("You asked for a plain verdict.")
    assert not is_viewer_safe("Config lists engram_layer_ids [1, 14].")
    assert not is_viewer_safe("")


def test_good_description_passes_guard() -> None:
    assert is_viewer_safe(
        "A lookup table stores answers in advance. "
        "Reading one row is cheaper than computing the answer each time."
    )


def test_fallback_uses_script_opening_not_mental_object() -> None:
    result = fallback_description(SCRIPT, MENTAL, "Why a Lookup Beats a Calculation")
    assert result == (
        "A lookup table stores answers in advance. "
        "Reading one row is cheaper than computing the answer each time."
    )
    assert "engram_layer_ids" not in result and "You asked" not in result


def test_fallback_skips_unsafe_script_sentences() -> None:
    script = "Config lists engram_layer_ids [1, 14]. A lookup table stores answers in advance."
    result = fallback_description(script, {}, "Title")
    assert "engram_layer_ids" not in result
    assert result.startswith("A lookup table stores answers in advance.")


async def test_model_result_is_guarded_and_falls_back() -> None:
    async def bad_model(_script: str, _mo: dict, _title: str) -> str:
        return LIVE_BAD

    assert await generate_viewer_description(SCRIPT, MENTAL, "T", model_call=bad_model) == (
        fallback_description(SCRIPT, MENTAL, "T")
    )


async def test_model_failure_falls_back() -> None:
    async def failing(_script: str, _mo: dict, _title: str) -> str:
        raise RuntimeError("inference down")

    assert await generate_viewer_description(SCRIPT, MENTAL, "T", model_call=failing) == (
        fallback_description(SCRIPT, MENTAL, "T")
    )


async def test_good_model_result_is_used() -> None:
    async def good(_script: str, _mo: dict, _title: str) -> str:
        return "This video shows a lookup table at work. It explains why reading beats computing."

    assert await generate_viewer_description(SCRIPT, MENTAL, "T", model_call=good) == (
        "This video shows a lookup table at work. It explains why reading beats computing."
    )


def test_export_details_use_viewer_description() -> None:
    rev = SimpleNamespace(
        title="Why a Lookup Beats a Calculation",
        script_text=SCRIPT,
        mental_object=MENTAL,
    )
    details = _details_text(rev, [])  # type: ignore[arg-type]
    assert "engram_layer_ids" not in details
    assert "You asked" not in details
    assert "A lookup table stores answers in advance." in details


def test_owner_edited_draft_is_kept() -> None:
    base = {"description": fallback_description(SCRIPT, MENTAL, "T"), "title": "T"}
    draft = {
        **base,
        "description": "My own words for viewers.",
        "description_source": "owner",
    }
    assert _resolve_fields(base, draft)["description"] == "My own words for viewers."


def test_unedited_legacy_default_is_regenerated() -> None:
    base = {"description": fallback_description(SCRIPT, MENTAL, "T"), "title": "T"}
    draft = {**base, "description": LIVE_BAD}  # pre-marker legacy default
    assert _resolve_fields(base, draft)["description"] == base["description"]


def test_generated_draft_failing_guard_is_regenerated() -> None:
    base = {"description": fallback_description(SCRIPT, MENTAL, "T"), "title": "T"}
    draft = {**base, "description": LIVE_BAD, "description_source": "generated"}
    assert _resolve_fields(base, draft)["description"] == base["description"]


@pytest.mark.parametrize("text", ["A plain sentence.", "Two. Sentences."])
def test_guard_accepts_plain_text(text: str) -> None:
    assert is_viewer_safe(text)
