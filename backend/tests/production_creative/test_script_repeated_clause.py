"""The deterministic repeated-clause check: a sentence that repeats a clause
of the previous sentence (normalised words, five words or more in a row) is
flagged, and the fault joins the truth check so the ONE rewrite repairs it
before narration. Seen live 2026-12-19: the round-2 script said "..., but they
differ in how they gate." and immediately after "But they differ in how they
gate." - the script checks missed it."""

from __future__ import annotations

import asyncio

from studio.director.config import RuntimeModels
from studio.production.creative.schemas import Usage
from studio.production.creative.scripting import repeated_clause_faults as exported_rule
from studio.production.creative.scripting import writer
from studio.production.creative.scripting.rules import repeated_clause_faults
from studio.production.creative.scripting.schemas import CheckReport, DraftRecord

#: The live defect: the same clause word for word in consecutive sentences.
LIVE_EXAMPLE = (
    "Engram reads one gate for the whole sequence, but they differ in how they gate. "
    "But they differ in how they gate."
)


def models() -> RuntimeModels:
    return RuntimeModels(
        director_model="d",
        image_model="i",
        task_model="t",
        asr_model="a",
        asr_word_model="w",
        base_url=None,
        api_key=None,
    )


def test_the_live_example_is_flagged_with_the_clause():
    faults = repeated_clause_faults(LIVE_EXAMPLE)
    assert len(faults) == 1
    assert faults[0].kind == "A"
    assert faults[0].quote == "But they differ in how they gate."
    assert "but they differ in how they gate" in faults[0].correction


def test_the_package_exports_the_rule():
    assert exported_rule is repeated_clause_faults


def test_a_five_word_repeated_clause_is_flagged():
    text = "A lookup reads one row per token key. One row per token key stays in host memory."
    faults = repeated_clause_faults(text)
    assert len(faults) == 1
    assert "one row per token key" in faults[0].correction


def test_a_four_word_overlap_is_not_flagged():
    text = "A lookup reads a row per token key. Row per token key stays in memory."
    assert repeated_clause_faults(text) == []


def test_normal_variation_is_not_flagged():
    text = (
        "DeepSeek attaches its tables to early and mid layers. "
        "Qwen routes its token-pair table to a single low layer."
    )
    assert repeated_clause_faults(text) == []


def test_the_repeated_clause_joins_the_check_so_the_rewrite_fixes_it(monkeypatch):
    # The deterministic fault merges into the (clean) truth check, so the ONE
    # rewrite repairs the repeated clause before narration.
    seen_prompts: list[str] = []

    async def fake_run_check(**kwargs):
        del kwargs
        return CheckReport(faults=[]), Usage(step="check", model="m")

    async def fake_run_text_agent(*, user_prompt, **kwargs):
        del kwargs
        seen_prompts.append(user_prompt)
        return "The new sentence says it once.", Usage(step="rewrite", model="m")

    monkeypatch.setattr(writer, "run_check", fake_run_check)
    monkeypatch.setattr(writer, "run_text_agent", fake_run_text_agent)
    finished = asyncio.run(
        writer._check_one_draft(
            record=DraftRecord(label="draft-1", model="m", text=LIVE_EXAMPLE),
            note="n",
            all_facts=[],
            models_cfg=models(),
            model_name="m",
            usages=[],
            warnings=[],
        )
    )
    assert len(seen_prompts) == 1
    assert "repeats a clause" in seen_prompts[0]
    assert "but they differ in how they gate" in seen_prompts[0]
    assert finished.finished == "The new sentence says it once."
    assert len(finished.faults) == 1


def test_a_draft_without_a_repeated_clause_is_not_rewritten(monkeypatch):
    async def fake_run_check(**kwargs):
        del kwargs
        return CheckReport(faults=[]), Usage(step="check", model="m")

    async def no_rewrite(**kwargs):
        del kwargs
        raise AssertionError("no rewrite expected")

    monkeypatch.setattr(writer, "run_check", fake_run_check)
    monkeypatch.setattr(writer, "run_text_agent", no_rewrite)
    text = LIVE_EXAMPLE.replace(
        "But they differ in how they gate.", "The picture shows one gate at a time."
    )
    finished = asyncio.run(
        writer._check_one_draft(
            record=DraftRecord(label="draft-1", model="m", text=text),
            note="n",
            all_facts=[],
            models_cfg=models(),
            model_name="m",
            usages=[],
            warnings=[],
        )
    )
    assert finished.finished == text
    assert finished.faults == []
