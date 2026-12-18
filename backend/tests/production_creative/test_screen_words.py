"""The words on the screen are read from the renderer's report, not from a picture."""

from __future__ import annotations

from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from studio.director.config import set_model_override
from studio.production.creative.common_steps import models_config
from studio.production.creative.screen_words import (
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
    assert screen_lines(report) == [
        "I live in New York City",
        "hash → address",
        "Diana, Princess of Wales",
    ]
