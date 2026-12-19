"""The words on the screen are read from the renderer's report, not from a picture."""

from __future__ import annotations

import json

import httpx
from openai import AsyncOpenAI
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from studio.director.config import set_model_override
from studio.production.creative.common_steps import models_config
from studio.production.creative.screen_words import (
    run_language_check,
    run_screen_words_check,
    screen_lines,
    spoken_words_not_shown,
    words_on_screen,
)

SENTENCES = [
    {"line_id": "l1", "text": "The clerk looks up the red folder.", "at_ms": 1000},
    {"line_id": "l2", "text": "Now the blue folder.", "at_ms": 3000},
]


def _item(text: str, x: float, y: float, **more) -> dict:
    return {"kind": "card", "text": text, "bounds": {"x1": x, "y1": y}, "alpha": 1, **more}


REPORT = {
    "problem_frames": [
        {
            "t_ms": 3200,
            "items": [
                _item("folder", 300, 102),
                _item("red", 100, 100),
                _item("row 7", 100, 400),
                _item("gone", 100, 600, alpha=0.1),
                _item("Now the blue folder.", 100, 1500, kind="caption"),
            ],
        },
        {"t_ms": 900, "items": [_item("red", 100, 100), _item("red", 300, 100)]},
        {"t_ms": 1100, "items": [_item("red", 100, 100), _item("red", 300, 100)]},
    ]
}


def test_words_stand_at_their_sentence_in_the_order_of_the_scene():
    # A word that stands there twice is listed twice; the same picture is listed once.
    assert words_on_screen(REPORT, SENTENCES) == [["red | red"], ["folder | red | row 7"]]


async def _check(answer: dict, report: dict = REPORT):
    seen: list[str] = []

    def factory(_model: str, _role: str) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            seen.append(str(messages))
            return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, answer)])

        return FunctionModel(respond)

    set_model_override(factory)
    try:
        lines, _usages = await run_screen_words_check(
            report, SENTENCES, models_cfg=models_config(), model="text-model"
        )
    finally:
        set_model_override(None)
    return lines, seen


async def test_a_wrong_word_becomes_one_plain_line():
    wrong = {
        "sentence": 2,
        "spoken_example": "the blue folder",
        "shown_example": "red folder",
        "why": "The voice is at the blue one.",
    }
    lines, seen = await _check(
        {"wrong": [wrong, {"sentence": 9, "shown_example": "x", "why": "y"}]}
    )
    assert len(lines) == 1  # a sentence that does not exist is ignored
    assert "Now the blue folder." in lines[0] and "red folder" in lines[0]
    assert "folder | red | row 7" in seen[0]
    assert len(seen) == 2  # asked twice, reported once


async def test_a_scene_without_words_asks_nobody():
    lines, seen = await _check({"wrong": []}, {"problem_frames": []})
    assert lines == [] and seen == []


def test_a_line_of_words_is_read_as_one_sentence():
    line = [_item(w, 0, 0, kind="words", groupId="words-1") for w in ("the", "red", "folder")]
    other = [_item(w, 0, 0, kind="words", groupId="words-2") for w in ("row", "7")]
    report = {"problem_frames": [{"t_ms": 1000, "items": [*line, *other, _item("?", 0, 0)]}]}
    assert words_on_screen(report, SENTENCES)[0] == ["the red folder | row 7 | ?"]


def _report(*frames: tuple[int, list[str]]) -> dict:
    return {
        "problem_frames": [
            {"t_ms": t, "items": [{"kind": "card", "text": text, "alpha": 1} for text in texts]}
            for t, texts in frames
        ]
    }


def test_a_quoted_phrase_must_be_on_screen_while_it_is_said():
    sentences = [
        {"line_id": "l1", "at_ms": 1000, "text": "She asks for 'The Old Man and the Sea' first."},
        {"line_id": "l2", "at_ms": 5000, "text": "Don't worry, it's the same “sea” again."},
    ]
    late = spoken_words_not_shown(
        _report((1000, ["0 books"]), (5000, ["The Old Man and the Sea"])), sentences
    )
    assert len(late) == 1
    assert late[0].startswith('Sentence l1: the speaker says "The Old Man and the Sea"')
    in_pieces = _report((1000, ["The Old", "Man and", "the Sea"]), (5000, ["sea"]))
    assert spoken_words_not_shown(in_pieces, sentences) == []
    assert spoken_words_not_shown({}, sentences) == []


def test_a_line_that_builds_up_is_read_whole():
    report = _report(
        (1000, ["I live in"]),
        (2000, ["I live in New York City", "0 layers"]),
        (3000, ["hash → address", "Diana, Princess of Wales"]),
    )
    # Two-word lines reach the check too: "0 layers" is a count label the
    # language model keeps, and "scalar recovers"-shaped fragments are caught.
    assert screen_lines(report) == [
        "I live in New York City",
        "0 layers",
        "hash → address",
        "Diana, Princess of Wales",
    ]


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


async def test_a_reasoning_starved_check_is_retried_once_with_double_the_budget():
    # Live 2026-12-18 the 1500-token screen-words budget died on reasoning before any
    # answer ("Model token limit (1500) exceeded before any response was generated").
    # The check must retry once with double the budget instead of failing the scene.
    requests: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        budget = json.loads(req.content)["max_completion_tokens"]
        requests.append(budget)
        # Reasoning starves the original 1500-token budget every time; the doubled
        # budget gets the answer. Keyed by budget, not by arrival order, so the test
        # is robust to internal re-sends and to the two concurrent asks interleaving.
        if budget == 1500:
            body = _completion("", "length", 1500)
        else:
            body = _completion('{"wrong": []}', "stop", 12)
        return httpx.Response(200, headers={"content-type": "application/json"}, content=body)

    set_model_override(lambda _model, _role: _mock_model(handler))
    try:
        lines, usages = await run_screen_words_check(
            REPORT, SENTENCES, models_cfg=models_config(), model="text-model"
        )
    finally:
        set_model_override(None)
    # Asked twice: each ask is starved at 1500 and retried once at 3000.
    assert set(requests) == {1500, 3000}
    assert requests.count(3000) == 2 and requests[0] == 1500
    assert lines == []  # the retry answers with no fault
    assert len(usages) == 2


async def test_the_language_check_keeps_its_small_budget_and_retries_too():
    requests: list[int] = []
    # Only lines of three words or more reach the check.
    report = {
        "problem_frames": [
            {
                "t_ms": 1000,
                "items": [_item("the window doubles every round trip", 100, 100)],
            },
            {
                "t_ms": 2000,
                "items": [_item("loss sets the slow start threshold", 100, 100)],
            },
        ]
    }

    def handler(req: httpx.Request) -> httpx.Response:
        budget = json.loads(req.content)["max_completion_tokens"]
        requests.append(budget)
        if budget == 800:
            body = _completion("", "length", 800)
        else:
            body = _completion('{"broken": []}', "stop", 8)
        return httpx.Response(200, headers={"content-type": "application/json"}, content=body)

    set_model_override(lambda _model, _role: _mock_model(handler))
    try:
        lines, usages = await run_language_check(
            report, models_cfg=models_config(), model="text-model"
        )
    finally:
        set_model_override(None)
    assert requests == [800, 1600]
    assert lines == [] and len(usages) == 1
