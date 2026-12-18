"""The one-shot rewording of sentences the voice says unclearly: the remark,
the code-side replacement (only the named sentence changes, markers follow
the text), and the checkpoint that stops a restarted step from rewording twice.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from studio.production.creative import reword
from studio.production.creative.reword import (
    UnclearSentence,
    apply_reword,
    build_reword_prompt,
    reword_once,
    reword_sentences_from_prompt,
    unclear_remark,
)
from studio.production.creative.schemas import ScreenScript
from studio.production.creative.scripting.schemas import (
    SentenceReplacement,
    SentenceReplacements,
)

OLD = "Every retrieved row is exactly 264 bytes of stored values and scales."
NEW = "Every retrieved row stores exactly two hundred sixty-four bytes of values and scales."


def _screen() -> ScreenScript:
    return ScreenScript.model_validate(
        {
            "language": "en",
            "title": "One lookup reads 24 rows",
            "scenes": [
                {"id": "a", "title": "lookup", "showing": "table", "simplifies": "collisions"},
            ],
            "lines": [
                {
                    "id": "l1",
                    "scene_id": "a",
                    "text": "Why does one lookup read 24 rows?",
                    "claim_ids": ["c1"],
                    "pause_after_ms": 250,
                },
                {
                    "id": "l2",
                    "scene_id": "a",
                    "text": OLD,
                    "claim_ids": ["c2"],
                    "pause_after_ms": 250,
                },
                {
                    "id": "l3",
                    "scene_id": "a",
                    "text": "It fits in memory.",
                    "claim_ids": ["c1"],
                    "pause_after_ms": 250,
                },
            ],
            "markers": [
                {"name": "read", "line_id": "l1", "phrase": "24 rows"},
                {"name": "bytes", "line_id": "l2", "phrase": "264 bytes"},
            ],
        }
    )


def test_the_remark_names_the_sentence_and_what_was_heard():
    sentences = [
        UnclearSentence(id="l2", written=OLD, heard="Every retrieved row is exactly 64 bytes.")
    ]
    remark = unclear_remark(sentences)
    assert f'The voice says "{OLD}" unclearly' in remark
    assert "listeners hear" in remark
    assert "Rephrase only" in remark and "same meaning and the same facts" in remark
    prompt = build_reword_prompt(
        text=" ".join(line.text for line in _screen().lines), sentences=sentences
    )
    # The listed sentences are quoted verbatim, so a replacement can match exactly.
    assert reword_sentences_from_prompt(prompt) == [OLD]
    assert remark in prompt


def test_apply_reword_changes_only_the_named_sentence_and_follows_the_markers():
    warnings: list[str] = []
    replacements = SentenceReplacements(
        replacements=[SentenceReplacement(old_sentence=OLD, new_sentence=NEW)]
    )
    new_screen, changes, own_warnings = apply_reword(_screen(), replacements, warnings)
    assert new_screen is not None
    lines = {line["id"]: line["text"] for line in new_screen["lines"]}
    assert lines["l1"] == "Why does one lookup read 24 rows?"
    assert lines["l2"] == NEW
    assert lines["l3"] == "It fits in memory."
    assert changes == [{"id": "l2", "old": OLD, "new": NEW}]
    markers = {marker["name"] for marker in new_screen["markers"]}
    # The reworded sentence no longer says "264 bytes": its marker is dropped,
    # the untouched one stays.
    assert markers == {"read"}
    assert any("marker 'bytes'" in warning for warning in own_warnings)


def test_apply_reword_keeps_the_marker_when_the_rewording_still_says_the_phrase():
    warnings: list[str] = []
    replacements = SentenceReplacements(
        replacements=[
            SentenceReplacement(
                old_sentence=OLD, new_sentence="Each row is exactly 264 bytes; it scales."
            )
        ]
    )
    new_screen, changes, _own = apply_reword(_screen(), replacements, warnings)
    assert new_screen is not None
    assert changes == [{"id": "l2", "old": OLD, "new": "Each row is exactly 264 bytes; it scales."}]
    assert {marker["name"] for marker in new_screen["markers"]} == {"read", "bytes"}


def test_apply_reword_never_removes_a_spoken_sentence():
    warnings: list[str] = []
    replacements = SentenceReplacements(
        replacements=[SentenceReplacement(old_sentence=OLD, new_sentence="")]
    )
    new_screen, changes, own_warnings = apply_reword(_screen(), replacements, warnings)
    assert new_screen is not None
    assert changes == []
    assert any("cannot be removed" in warning for warning in own_warnings)
    lines = {line["id"]: line["text"] for line in new_screen["lines"]}
    assert lines["l2"] == OLD


class _Usage:
    def model_dump(self) -> dict[str, Any]:
        return {"tokens": 1}


@pytest.fixture
def counting_agent(monkeypatch: pytest.MonkeyPatch):
    calls: list[dict[str, Any]] = []

    async def fake_agent(**kwargs: Any):
        calls.append(kwargs)
        return (
            SentenceReplacements(
                replacements=[SentenceReplacement(old_sentence=OLD, new_sentence=NEW)]
            ),
            _Usage(),
        )

    monkeypatch.setattr(reword, "run_struct_agent", fake_agent)
    return calls


async def test_reword_once_calls_the_model_once_and_a_restart_keeps_the_rewording(
    tmp_path: Path, counting_agent: list[dict[str, Any]]
):
    workdir = tmp_path / "work"
    sentences = [UnclearSentence(id="l2", written=OLD, heard="64 bytes.")]
    first = await reword_once(
        workdir, screen=_screen(), sentences=sentences, models_cfg=None, model_name="m"
    )
    assert first["screen"] is not None
    assert first["changes"] == [{"id": "l2", "old": OLD, "new": NEW}]
    # The restarted step loads the checkpoint: no second model call, the same
    # rewording.
    second = await reword_once(
        workdir, screen=_screen(), sentences=sentences, models_cfg=None, model_name="m"
    )
    assert second == first
    assert len(counting_agent) == 1
    # The call is the replacement mechanism: REPLACEMENT_SYSTEM + the remark.
    assert counting_agent[0]["system_prompt"].startswith("You repair specific sentences")
    assert "unclearly" in counting_agent[0]["user_prompt"]


async def test_a_failed_rewording_is_not_stored_and_a_restart_may_try_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    calls: list[int] = []

    async def failing_agent(**kwargs: Any):
        calls.append(1)
        raise RuntimeError("backend at capacity")

    monkeypatch.setattr(reword, "run_struct_agent", failing_agent)
    workdir = tmp_path / "work"
    outcome = await reword_once(
        workdir,
        screen=_screen(),
        sentences=[UnclearSentence(id="l2", written=OLD, heard="")],
        models_cfg=None,
        model_name="m",
    )
    assert outcome["screen"] is None
    assert any("did not complete" in warning for warning in outcome["warnings"])
    # Nothing was reworded, so the checkpoint stays empty and a restart retries.
    assert reword.load_checkpoint(workdir, "reword") is None
    assert len(calls) == 1
