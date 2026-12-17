"""Script validation: every error is a plain sentence a model can act on."""

from __future__ import annotations

import pytest

from studio.production.media.script import (
    MAX_SEGMENT_CHARS,
    Script,
    ScriptValidationError,
    estimated_total_s,
    parse_script,
    phrase_positions,
    validate_script,
)


def make_script(**overrides) -> Script:
    data = {
        "language": "en",
        "segments": [
            {"id": "s1", "written": "The table is huge.", "scene_id": "a"},
            {"id": "s2", "written": "One lookup reads one row.", "scene_id": "a"},
            {"id": "s3", "written": "It fits in memory.", "scene_id": "b"},
        ],
        "scenes": [
            {"id": "a", "title": "Table", "showing": "x", "simplifies": "y"},
            {"id": "b", "title": "Memory", "showing": "x", "simplifies": "y"},
        ],
        "markers": [],
    }
    data.update(overrides)
    return Script.model_validate(data)


def test_valid_script_has_no_errors():
    assert validate_script(make_script()) == []


def test_unknown_scene_id_is_a_plain_sentence():
    script = make_script(
        segments=[
            {"id": "s1", "written": "Hello.", "scene_id": "missing"},
        ],
        scenes=[{"id": "a", "title": "T"}],
    )
    errors = validate_script(script)
    assert any("segment 's1' refers to scene 'missing'" in error for error in errors)


def test_scene_without_segments_is_reported():
    script = make_script(
        scenes=[
            {"id": "a", "title": "T"},
            {"id": "unused", "title": "U"},
        ],
    )
    errors = validate_script(script)
    assert any("scene 'unused' has no segments" in error for error in errors)


def test_phrase_not_in_segment_is_reported():
    script = make_script(
        markers=[{"name": "m", "segment_id": "s1", "phrase": "elephant"}],
    )
    errors = validate_script(script)
    assert any("the phrase 'elephant' does not occur in segment 's1'" in e for e in errors)


def test_repeated_phrase_without_occurrence_is_reported():
    script = make_script(
        segments=[{"id": "s1", "written": "The cat and the dog.", "scene_id": "a"}],
        scenes=[{"id": "a", "title": "T"}],
        markers=[{"name": "m", "segment_id": "s1", "phrase": "the"}],
    )
    errors = validate_script(script)
    assert any("occurs 2 times" in e and "set occurrence" in e for e in errors)


def test_repeated_phrase_with_occurrence_is_valid():
    script = make_script(
        segments=[{"id": "s1", "written": "The cat and the dog.", "scene_id": "a"}],
        scenes=[{"id": "a", "title": "T"}],
        markers=[{"name": "m", "segment_id": "s1", "phrase": "the", "occurrence": 2}],
    )
    assert validate_script(script) == []


def test_occurrence_out_of_range_is_reported():
    script = make_script(
        segments=[{"id": "s1", "written": "The cat and the dog.", "scene_id": "a"}],
        scenes=[{"id": "a", "title": "T"}],
        markers=[{"name": "m", "segment_id": "s1", "phrase": "the", "occurrence": 3}],
    )
    errors = validate_script(script)
    assert any("occurrence 3 is out of range" in e for e in errors)


def test_marker_with_unknown_segment_is_reported():
    script = make_script(markers=[{"name": "m", "segment_id": "nope", "phrase": "huge"}])
    errors = validate_script(script)
    assert any("marker 'm' refers to segment 'nope'" in e for e in errors)


def test_segment_over_220_characters_is_reported():
    long_text = "word " * 200  # 1000 characters
    assert len(long_text.strip()) > MAX_SEGMENT_CHARS
    script = make_script(
        segments=[{"id": "s1", "written": long_text.strip(), "scene_id": "a"}],
    )
    errors = validate_script(script)
    assert any(f"segment 's1' is {len(long_text.strip())} characters" in e for e in errors)


def test_total_estimate_over_170_seconds_is_reported():
    # 448 words at 2.6 words/s ~= 172 s + pauses > 170 s.
    words = "table " * 445
    script = make_script(
        segments=[
            {"id": "s1", "written": words.strip(), "scene_id": "a"},
            {"id": "s2", "written": "More words here.", "scene_id": "b"},
        ],
        scenes=[{"id": "a", "title": "A"}, {"id": "b", "title": "B"}],
    )
    assert estimated_total_s(script) > 170.0
    errors = validate_script(script)
    assert any("estimated narration time" in e and "limit is 170 s" in e for e in errors)


def test_non_contiguous_scenes_are_reported():
    script = make_script(
        segments=[
            {"id": "s1", "written": "One.", "scene_id": "a"},
            {"id": "s2", "written": "Two.", "scene_id": "b"},
            {"id": "s3", "written": "Three.", "scene_id": "a"},
        ],
    )
    errors = validate_script(script)
    assert any("scenes must run in the order listed" in e for e in errors)


def test_first_segment_in_later_scene_is_reported():
    script = make_script(
        segments=[
            {"id": "s1", "written": "One.", "scene_id": "b"},
            {"id": "s2", "written": "Two.", "scene_id": "a"},
        ],
    )
    errors = validate_script(script)
    assert any("scenes must run in the order listed" in e for e in errors)


def test_duplicate_ids_are_reported():
    script = make_script(
        segments=[
            {"id": "s1", "written": "One.", "scene_id": "a"},
            {"id": "s1", "written": "Two.", "scene_id": "a"},
        ],
    )
    errors = validate_script(script)
    assert any("duplicate segment id 's1'" in e for e in errors)


def test_phrase_positions_match_ignoring_case_and_punctuation():
    assert phrase_positions("About 203 GB of data.", "203 GB") == [1]
    assert phrase_positions("The cat and the dog.", "the") == [0, 3]
    assert phrase_positions("Nothing here.", "the") == []
    assert phrase_positions("203 gigabytes.", "203 GB") == []  # different words


def test_parse_script_turns_pydantic_errors_into_sentences():
    with pytest.raises(ScriptValidationError) as excinfo:
        parse_script({"segments": [{"id": "s1"}], "scenes": []})
    messages = excinfo.value.messages
    assert messages, "expected at least one plain-sentence error"
    assert all(isinstance(message, str) for message in messages)
    assert any("scene" in message.lower() for message in messages)
