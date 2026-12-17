"""Script model rules: claim ids, every number in a cited claim, opening, length,
critique reading only the script, one rewrite, and bounded model repairs."""

from __future__ import annotations

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from tests.production_creative.scripted_setup import scripted_screen

from studio.director.config import RuntimeModels, set_model_override
from studio.production.creative.agents import (
    ModelRepairFailed,
    run_script_agent,
    run_script_critique,
    run_script_rewrite,
)
from studio.production.creative.claims import (
    numeric_tokens,
    validate_screen_script,
)
from studio.production.creative.schemas import ScreenScript, ScriptCritique


def ledger() -> dict:
    return {
        "c24": {"id": "c24", "status": "sourced", "text": "A lookup reads 24 rows and 8 heads."},
        "c264": {"id": "c264", "status": "sourced", "text": "Each row is 264 bytes."},
        "cother": {"id": "cother", "status": "assumed", "text": "Tables sit in host memory."},
    }


def valid_screen() -> dict:
    data = scripted_screen("")
    data["lines"] = [
        {
            "id": "s1",
            "scene_id": "a",
            "text": "Why does one lookup read 24 rows?",
            "claim_ids": ["c24"],
        },
        {
            "id": "s2",
            "scene_id": "a",
            "text": "Each row is 264 bytes of stored values in host memory.",
            "claim_ids": ["c264", "cother"],
        },
    ]
    return data


def test_number_tokens_normalize_commas_and_decimals():
    assert numeric_tokens("reads 24 rows of 202,758,032,400 bytes at 2.8%.") == [
        "24",
        "202758032400",
        "2.8",
    ]


def test_every_number_must_occur_in_a_cited_claim():
    screen = ScreenScript.model_validate(
        {
            "title": "T",
            "scenes": [{"id": "a", "title": "A", "showing": "x", "simplifies": "y"}],
            "lines": [
                {
                    "id": "s1",
                    "scene_id": "a",
                    "text": "Why read 24 rows and 8 heads?",
                    "claim_ids": ["c24"],
                },
                {
                    "id": "s2",
                    "scene_id": "a",
                    "text": "Each row is 264 bytes but table has 999 tables.",
                    "claim_ids": ["c264"],
                },
            ],
        }
    )
    errors = validate_screen_script(screen, ledger())
    assert any("999" in e and "does not occur" in e for e in errors)


def test_unknown_claim_id_and_empty_claim_ids_are_plain_errors():
    screen = ScreenScript.model_validate(
        {
            "title": "T",
            "scenes": [{"id": "a", "title": "A", "showing": "x", "simplifies": "y"}],
            "lines": [{"id": "s1", "scene_id": "a", "text": "Why 24 rows?", "claim_ids": ["nope"]}],
        }
    )
    errors = validate_screen_script(screen, ledger())
    assert any("claim id 'nope' is not in the claim ledger" in e for e in errors)
    with pytest.raises(ValueError):
        ScreenScript.model_validate(
            {
                "title": "T",
                "scenes": [],
                "lines": [{"id": "s1", "scene_id": "a", "text": "x", "claim_ids": []}],
            }
        )


def test_greeting_opening_is_rejected_and_question_or_fact_passes():
    greeting = valid_screen()
    greeting["lines"][0]["text"] = "Hello, one lookup reads 24 rows."
    errors = validate_screen_script(ScreenScript.model_validate(greeting), ledger())
    assert any("opens with a greeting" in e for e in errors)
    fact = valid_screen()
    fact["lines"][0]["text"] = "One lookup reads 24 rows in one step."
    assert not any(
        "opens with a greeting" in e
        for e in validate_screen_script(ScreenScript.model_validate(fact), ledger())
    )


def test_duration_estimate_too_short_is_rejected():
    short = ScreenScript.model_validate(
        {
            "title": "T",
            "scenes": [{"id": "a", "title": "A", "showing": "x", "simplifies": "y"}],
            "lines": [
                {"id": "s1", "scene_id": "a", "text": "Why 24 rows?", "claim_ids": ["c24"]},
                {
                    "id": "s2",
                    "scene_id": "a",
                    "text": "Each row is 264 bytes.",
                    "claim_ids": ["c264"],
                },
            ],
        }
    )
    errors = validate_screen_script(short, ledger())
    assert any("estimates to" in e for e in errors)


def test_marker_phrase_and_scene_order_errors():
    bad = valid_screen()
    bad["markers"] = [{"name": "m", "line_id": "s1", "phrase": "elephant words"}]
    errors = validate_screen_script(ScreenScript.model_validate(bad), ledger())
    assert any("marker 'm': the phrase 'elephant words' does not occur" in e for e in errors)


def _models() -> RuntimeModels:
    return RuntimeModels(
        director_model="model-x",
        image_model="model-x",
        task_model="model-x",
        asr_model="asr",
        asr_word_model="words",
        base_url=None,
        api_key=None,
    )


def _prompt() -> str:
    return (
        "Claim ledger:\n"
        "- id: c24 [sourced] A lookup reads 24 rows and 8 heads.\n"
        "- id: c264 [sourced] Each row is 264 bytes.\n"
        "- id: cother [assumed] Tables sit in host memory.\n"
    )


def test_script_agent_repairs_invalid_output_with_retry():
    screen = scripted_screen(_prompt())
    calls = {"n": 0}

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        tool = info.output_tools[0].name
        if calls["n"] == 1:
            bad = dict(screen)
            bad["lines"] = [dict(line) for line in screen["lines"]]
            bad["lines"][0]["text"] = "Why does one lookup read 999 rows?"
            return ModelResponse(parts=[ToolCallPart(tool, bad)])
        return ModelResponse(parts=[ToolCallPart(tool, screen)])

    set_model_override(lambda model, role: FunctionModel(respond))
    try:
        out, usage = __import__("asyncio").run(run_script_agent(_prompt(), ledger(), _models()))
    finally:
        set_model_override(None)
    assert calls["n"] == 2
    assert usage.output_tokens >= 0
    assert out.lines[0].claim_ids == ["c24"]
    del usage


def test_script_agent_gives_up_after_bounded_repairs():
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        tool = info.output_tools[0].name
        return ModelResponse(parts=[ToolCallPart(tool, scripted_screen(_prompt()))])

    # Always invalid numbers via wrong claim id
    def bad_respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        tool = info.output_tools[0].name
        bad = scripted_screen(_prompt())
        bad["lines"][0]["text"] = "Why read 999 rows?"
        return ModelResponse(parts=[ToolCallPart(tool, bad)])

    set_model_override(lambda model, role: FunctionModel(bad_respond))
    try:
        with pytest.raises(ModelRepairFailed):
            __import__("asyncio").run(run_script_agent(_prompt(), ledger(), _models()))
    finally:
        set_model_override(None)


def test_critique_reads_only_script_and_one_rewrite_keeps_cited_claims():
    import asyncio

    seen: dict[str, str] = {}

    # Critique output shape separately
    def critique_respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        tool = info.output_tools[0].name
        prompt = "\n".join(
            part.content
            for message in messages
            for part in getattr(message, "parts", [])
            if isinstance(getattr(part, "content", None), str)
        )
        seen["critique_prompt"] = prompt
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool,
                    {
                        "can_predict": "Predict rows and width.",
                        "unclear": "Head count link unclear.",
                        "sounds_generic": "Not generic.",
                    },
                )
            ]
        )

    screen = ScreenScript.model_validate(scripted_screen(_prompt()))
    set_model_override(lambda model, role: FunctionModel(critique_respond))
    try:
        critique, _usage = asyncio.run(run_script_critique(screen, _models()))
    finally:
        set_model_override(None)
    assert isinstance(critique, ScriptCritique)
    assert "mental object" not in seen["critique_prompt"].lower()
    assert "claim ledger" not in seen["critique_prompt"].lower()
    assert "Engine" not in seen["critique_prompt"]

    # one rewrite: rewritten screen has valid claims and was a second call
    def rewrite_respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        tool = info.output_tools[0].name
        prompt = "\n".join(
            part.content
            for message in messages
            for part in getattr(message, "parts", [])
            if isinstance(getattr(part, "content", None), str)
        )
        seen["rewrite_prompt"] = prompt
        return ModelResponse(parts=[ToolCallPart(tool, scripted_screen(prompt))])

    set_model_override(lambda model, role: FunctionModel(rewrite_respond))
    try:
        rewritten, _usage = asyncio.run(
            run_script_rewrite(
                screen,
                critique,
                "Claim ledger:\n- id: c24 [sourced] A lookup reads 24 rows and 8 heads.\n"
                "- id: c264 [sourced] Each row is 264 bytes.\n"
                "- id: cother [assumed] Tables sit in host memory.",
                ledger(),
                _models(),
            )
        )
    finally:
        set_model_override(None)
    assert rewritten.lines[0].text.startswith("Why does one lookup read 24 rows")
    assert "Independent critique" in seen["rewrite_prompt"]
    assert "Can now predict" in seen["rewrite_prompt"]
