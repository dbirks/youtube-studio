"""Every number on screen is a number the video states, or an illustrative
value the scene marks as such.

The round-2 v4 video showed cards reading "18,165,452 rows" and "144,201 rows"
while its narration says "about three hundred and eighty-four million rows":
numbers in no script line and no cited claim. The check is deterministic - the
scene source and the renderer's layout report are the whole evidence.
"""

from __future__ import annotations

import json

import httpx
from openai import AsyncOpenAI
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from tests.production_creative.v4_screen_fixture import (
    CLEAN_REPORT,
    CLEAN_SCENE_TS,
    V4_CLAIMS,
    V4_REPORT,
    V4_SCENE_TS,
    V4_SENTENCES,
)

from studio.director.config import set_model_override
from studio.production.creative.common_steps import models_config
from studio.production.creative.screen_words import (
    LANGUAGE_PROMPT,
    parse_screen_numbers,
    run_language_check,
    scene_literal_values,
    screen_lines,
    screen_number_facts,
)


def _v4_facts(report: dict, scene_ts: str) -> list[str]:
    return screen_number_facts(
        report, scene_ts=scene_ts, sentences=V4_SENTENCES, claim_texts=V4_CLAIMS
    )


def test_the_v4_fabricated_numbers_are_flagged_with_the_scripts_number():
    facts = _v4_facts(V4_REPORT, V4_SCENE_TS)
    assert len(facts) == 2, facts
    assert any("18,165,452" in fact for fact in facts)
    assert any("144,201" in fact for fact in facts)
    # The fact feeds the correction the right number from the script: the line
    # spoken when the card stands says "three hundred and eighty-four million".
    fabricated = next(fact for fact in facts if "18,165,452" in fact)
    assert "three hundred and eighty-four million" in fabricated
    assert "line l1" in fabricated


def test_the_v4_claim_number_and_illustrative_values_pass():
    facts = _v4_facts(V4_REPORT, V4_SCENE_TS)
    joined = " ".join(facts)
    # 10,000,000 rows is the cited Qwen base vocabulary size; the hash, the toy
    # row index, the live counter and the rounded 384M are illustrative.
    assert "10,000,000" not in joined
    assert "0x7f3a" not in joined
    assert "row 42" not in joined
    assert "17 of 28" not in joined
    assert "384M" not in joined


def test_a_clean_scene_has_no_number_facts():
    assert _v4_facts(CLEAN_REPORT, CLEAN_SCENE_TS) == []


def test_a_spoken_form_and_a_rounded_form_of_a_claim_number_pass():
    def report(*texts: str) -> dict:
        items = [{"kind": "card", "text": text, "alpha": 1} for text in texts]
        return {"problem_frames": [{"t_ms": 2000, "items": items}]}

    assert _v4_facts(report("384,000,000 rows", "384M rows"), "") == []
    assert _v4_facts(report("ten million rows"), "") == []
    # A number in no stated form is still caught with an empty scene source.
    assert len(_v4_facts(report("18,165,452 rows"), "")) == 1


def test_a_model_version_is_not_a_number():
    assert parse_screen_numbers("Qwen4-35B-A3B ships 1080x1920 frames in h264") == []
    assert [(item.raw, item.value) for item in parse_screen_numbers("384M rows")] == [
        ("384M", 384_000_000.0)
    ]


def test_scene_literals_are_the_computed_values_not_the_label_text():
    literals = scene_literal_values(
        'const A = 0x7F3A;\nconst label = "18,165,452"; // 999\n'
        "const B = `row ${12}`;\nconst C = 1_000;"
    )
    assert 0x7F3A in literals
    assert 12.0 in literals
    assert 1000.0 in literals
    assert 18_165_452.0 not in literals  # inside a string: label text, not a scene value
    assert 999.0 not in literals  # inside a comment


def test_two_word_fragments_reach_the_language_check():
    report = {
        "problem_frames": [
            {
                "t_ms": 1000,
                "items": [
                    {"kind": "card", "text": "scalar recovers", "alpha": 1},
                    {"kind": "label", "text": "Engram", "alpha": 1},
                    {"kind": "label", "text": "PLE", "alpha": 1},
                    {"kind": "label", "text": "row 42", "alpha": 1},
                ],
            }
        ]
    }
    lines = screen_lines(report)
    # "scalar recovers" is a clause fragment two words long: it must reach the
    # check. One-word name labels never do.
    assert "scalar recovers" in lines
    assert "row 42" in lines
    assert "Engram" not in lines and "PLE" not in lines


def test_the_language_prompt_names_the_fragment_fault():
    assert "scalar recovers" in LANGUAGE_PROMPT
    assert "Engram" in LANGUAGE_PROMPT


def _completion(content: str, finish: str, completion_tokens: int) -> bytes:
    """One plain (non-streamed) chat completion, as run_struct_agent receives it."""
    return json.dumps(
        {
            "id": "1",
            "object": "chat.completion",
            "created": 0,
            "model": "m",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": finish,
                }
            ],
            "usage": {
                "prompt_tokens": 400,
                "completion_tokens": completion_tokens,
                "total_tokens": 400 + completion_tokens,
            },
        }
    ).encode()


def _mock_model(handler) -> OpenAIChatModel:
    client = AsyncOpenAI(
        api_key="x",
        base_url="http://mock/v1",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return OpenAIChatModel("m", provider=OpenAIProvider(openai_client=client))


async def test_a_fragment_is_flagged_like_broken_language():
    report = {
        "problem_frames": [
            {"t_ms": 1000, "items": [{"kind": "card", "text": "scalar recovers", "alpha": 1}]}
        ]
    }

    def handler(_req: httpx.Request) -> httpx.Response:
        body = _completion(
            json.dumps(
                {
                    "broken": [
                        {
                            "line": "scalar recovers",
                            "better": "the scalar recovers only a small part of the benefit",
                        }
                    ]
                }
            ),
            "stop",
            40,
        )
        return httpx.Response(200, headers={"content-type": "application/json"}, content=body)

    set_model_override(lambda _model, _role: _mock_model(handler))
    try:
        lines, _usages = await run_language_check(
            report, models_cfg=models_config(), model="text-model"
        )
    finally:
        set_model_override(None)
    assert len(lines) == 1
    assert '"scalar recovers"' in lines[0] and "not correct language" in lines[0]


async def test_a_name_label_is_not_flagged():
    report = {
        "problem_frames": [
            {"t_ms": 1000, "items": [{"kind": "label", "text": "row 42", "alpha": 1}]}
        ]
    }

    def handler(_req: httpx.Request) -> httpx.Response:
        body = _completion('{"broken": []}', "stop", 8)
        return httpx.Response(200, headers={"content-type": "application/json"}, content=body)

    set_model_override(lambda _model, _role: _mock_model(handler))
    try:
        lines, _usages = await run_language_check(
            report, models_cfg=models_config(), model="text-model"
        )
    finally:
        set_model_override(None)
    assert lines == []
