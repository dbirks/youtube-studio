"""Caption cues: grouping, wrapping, durations, no overlaps, SRT/VTT export."""

import re

from studio.voice.align import TimedWrittenWord
from studio.voice.captions import (
    build_cues,
    export_srt,
    export_vtt,
    validate_cues,
)

SRT_TIME_RE = re.compile(r"^\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}$")
VTT_TIME_RE = re.compile(r"^\d{2}:\d{2}:\d{2}\.\d{3} --> \d{2}:\d{2}:\d{2}\.\d{3}$")


def _words(specs: list[tuple[str, float, float]]) -> list[TimedWrittenWord]:
    return [
        TimedWrittenWord(surface=text, start_s=start, end_s=end, matched_any=True)
        for text, start, end in specs
    ]


def _sentence_words() -> list[TimedWrittenWord]:
    # "The PLE weights are small . A n-gram model stores keys ." with times.
    texts = "The PLE weights are small. A n-gram model stores keys.".split()
    words = []
    cursor = 0.0
    for text in texts:
        words.append(
            TimedWrittenWord(surface=text, start_s=cursor, end_s=cursor + 0.3, matched_any=True)
        )
        cursor += 0.35
    return words


def test_cue_word_counts_and_no_violations():
    cues = build_cues(_sentence_words(), audio_end_s=3.5)
    assert cues
    violations = validate_cues(cues, audio_duration_s=3.5)
    assert violations == [], violations
    for cue in cues:
        assert 2 <= len(cue.text.split()) <= 7


def test_breaks_at_sentence_boundaries():
    cues = build_cues(_sentence_words(), audio_end_s=3.5)
    # "small." ends sentence 1: it must end a cue, not sit mid-cue.
    for cue in cues:
        words = cue.text.split()
        if "small." in words:
            assert words[-1] == "small.", cue.text
    # The next cue starts the new sentence.
    sentence_ends = [i for i, cue in enumerate(cues) if cue.text.split()[-1].endswith(".")]
    assert sentence_ends, "expected at least one cue ending a sentence"
    first_end = sentence_ends[0]
    if first_end + 1 < len(cues):
        assert cues[first_end + 1].text.split()[0] == "A"


def test_lines_respect_width_and_count():
    cues = build_cues(_sentence_words(), audio_end_s=3.5)
    for cue in cues:
        assert len(cue.lines) <= 2
        for line in cue.lines:
            assert len(line) <= 32


def test_minimum_duration_enforced_by_extending_into_gap():
    # Two very fast words followed by a long silence: the cue must last >= 0.8 s.
    words = _words(
        [
            ("Hello", 0.0, 0.1),
            ("world.", 0.1, 0.2),
            ("A", 3.0, 3.1),
            ("second", 3.1, 3.2),
            ("sentence.", 3.2, 3.3),
        ]
    )
    cues = build_cues(words, audio_end_s=4.0)
    for cue in cues:
        assert cue.duration_s >= 0.8 - 1e-9, cue
    violations = validate_cues(cues, audio_duration_s=4.0)
    assert violations == [], violations


def test_no_overlaps():
    cues = build_cues(_sentence_words(), audio_end_s=3.5)
    for previous, following in zip(cues, cues[1:], strict=False):
        assert previous.end_s <= following.start_s + 1e-9


def test_glue_keeps_units_whole():
    words = _words(
        [
            ("It", 0.0, 0.2),
            ("uses", 0.2, 0.4),
            ("2.5", 0.4, 0.6),
            ("GB", 0.6, 0.8),
            ("of", 0.8, 0.9),
            ("memory.", 0.9, 1.1),
        ]
    )
    cues = build_cues(words, audio_end_s=1.5)
    for cue in cues:
        if "2.5" in cue.text:
            assert "GB" in cue.text  # number+unit never split
            assert "2.5 GB" in cue.text


def test_glue_phrases_from_glossary_terms():
    words = _words(
        [
            ("The", 0.0, 0.2),
            ("KV", 0.2, 0.4),
            ("cache", 0.4, 0.6),
            ("holds", 0.6, 0.8),
            ("keys.", 0.8, 1.0),
        ]
    )
    cues = build_cues(words, glue=frozenset({"KV cache"}), audio_end_s=1.5)
    for cue in cues:
        if "KV" in cue.text:
            assert "cache" in cue.text


def test_written_text_is_preserved_verbatim():
    words = _words(
        [
            ("DeepSeek", 0.0, 0.3),
            ("uses", 0.3, 0.5),
            ("FP8.", 0.5, 0.8),
            ("It", 2.0, 2.2),
            ("saves", 2.2, 2.4),
            ("space.", 2.4, 2.7),
        ]
    )
    cues = build_cues(words, audio_end_s=3.0)
    text = " ".join(cue.text for cue in cues)
    assert "DeepSeek" in text and "FP8." in text
    assert validate_cues(cues, audio_duration_s=3.0) == []


def test_srt_format():
    cues = build_cues(_sentence_words(), audio_end_s=3.5)
    srt = export_srt(cues)
    blocks = srt.strip().split("\n\n")
    assert len(blocks) == len(cues)
    for index, block in enumerate(blocks, start=1):
        lines = block.split("\n")
        assert lines[0] == str(index)
        assert SRT_TIME_RE.match(lines[1]), lines[1]
        assert lines[2]


def test_vtt_format():
    cues = build_cues(_sentence_words(), audio_end_s=3.5)
    vtt = export_vtt(cues)
    assert vtt.startswith("WEBVTT\n\n")
    blocks = vtt.strip().split("\n\n")[1:]
    assert len(blocks) == len(cues)
    for block in blocks:
        lines = block.split("\n")
        assert VTT_TIME_RE.match(lines[0]), lines[0]
        assert lines[1]


def test_srt_timestamps_round_trip():
    from studio.voice.captions import _timestamp

    assert _timestamp(0.0, vtt=False) == "00:00:00,000"
    assert _timestamp(3661.5, vtt=False) == "01:01:01,500"
    assert _timestamp(3661.5, vtt=True) == "01:01:01.500"
    assert _timestamp(-1.0, vtt=False) == "00:00:00,000"


def test_validate_cues_detects_violations():
    from studio.voice.captions import Cue

    bad = [
        Cue(index=1, start_s=0.0, end_s=0.3, lines=("Hi.",)),
        Cue(index=2, start_s=0.2, end_s=2.0, lines=("World", "here")),
    ]
    violations = validate_cues(bad, audio_duration_s=3.0, min_duration_s=0.8)
    assert any("overlaps" in v for v in violations)
    assert any("duration" in v for v in violations)
    assert any("words" in v for v in violations)


def test_empty_words_give_no_cues():
    assert build_cues([]) == []
