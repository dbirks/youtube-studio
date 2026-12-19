"""Caption cues: grouping, wrapping, durations, no overlaps, SRT/VTT export."""

import re

import pytest

from studio.voice.align import TimedWrittenWord
from studio.voice.captions import (
    _wrap,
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


# --- two-line balance: wrapping never strands one word on its own line -------------


def test_wrap_balances_the_observed_lone_last_word_cue():
    # The real SRT stranded the final word: "that is far larger than what\nfits".
    # Greedy wrapping fills the first line to the budget; the balanced split
    # keeps both lines readable and within the same 32-char limit.
    lines = _wrap("that is far larger than what fits", 32)
    assert lines == ["that is far larger", "than what fits"]
    assert all(len(line) <= 32 for line in lines)
    assert min(map(len, lines)) * 3 >= max(map(len, lines))  # no line under 1/3
    assert all(len(line.split()) > 1 for line in lines)  # no lone short word


def test_wrap_keeps_single_lines_and_already_balanced_pairs():
    # Balancing only touches skewed two-line splits; nothing else changes.
    assert _wrap("that is far larger", 32) == ["that is far larger"]
    assert _wrap("Modern GPUs make paging far simpler now", 32) == [
        "Modern GPUs make paging far",
        "simpler now",
    ]


def test_wrap_hard_cut_of_one_long_word_is_left_alone():
    # A single over-long word is cut mid-word; there is no word boundary to
    # rebalance around, so the greedy result stands.
    text = "x" * 40 + " fits"
    assert _wrap(text, 32) == ["x" * 32, "x" * 8 + " fits"]


def test_build_cues_balance_a_wrapped_cue_no_lone_word():
    # End to end: a six-word cue whose last word overflows the first line must
    # not end up as "...is very / now"; the split is balanced instead.
    words = _words(
        [
            ("Serving", 0.0, 0.2),
            ("many", 0.2, 0.4),
            ("concurrent", 0.4, 0.7),
            ("is", 0.7, 0.85),
            ("very", 0.85, 1.05),
            ("now", 1.05, 1.25),
        ]
    )
    cues = build_cues(words, audio_end_s=1.5)
    assert len(cues) == 1
    lines = cues[0].lines
    assert len(lines) == 2
    assert all(len(line) <= 32 for line in lines)
    assert all(len(line.split()) >= 2 for line in lines)
    assert min(map(len, lines)) * 3 >= max(map(len, lines))
    assert validate_cues(cues, audio_duration_s=1.5) == []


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


# --- short-cue repair (a short caption is style, not integrity; ADR 0007) -----------


def test_short_word_group_merges_with_neighbour_in_same_sentence():
    # "One two" is spoken too fast to be its own cue; it merges with the rest
    # of the same sentence instead of being dropped or left short.
    words = _words(
        [
            ("One", 0.0, 0.1),
            ("two", 0.1, 0.2),
            ("and", 0.2, 0.35),
            ("three", 0.35, 0.5),
            ("four", 0.5, 0.65),
            ("five", 0.65, 0.8),
            ("six.", 0.8, 0.95),
        ]
    )
    cues = build_cues(words, audio_end_s=1.5)
    assert len(cues) == 1
    assert cues[0].text == "One two and three four five six."
    assert cues[0].duration_s >= 0.8
    assert validate_cues(cues, audio_duration_s=1.5) == []


def test_short_cue_extends_instead_of_merging_across_sentences():
    # "Go now." closes a sentence, so it never merges with the next sentence;
    # it extends into the silence after it instead.
    words = _words(
        [
            ("Go", 0.0, 0.2),
            ("now.", 0.2, 0.4),
            ("The", 1.0, 1.2),
            ("table", 1.2, 1.4),
            ("is", 1.4, 1.6),
            ("huge.", 1.6, 1.8),
        ]
    )
    cues = build_cues(words, audio_end_s=2.5)
    assert cues[0].text == "Go now."
    assert cues[0].end_s == 1.0  # extended into the gap, not merged
    assert cues[0].duration_s >= 0.8
    assert validate_cues(cues, audio_duration_s=2.5) == []


def test_final_short_cue_extends_into_trailing_silence():
    words = _words(
        [
            ("Go", 0.0, 0.2),
            ("now.", 0.2, 0.4),
            ("The", 1.0, 1.2),
            ("table", 1.2, 1.4),
            ("is", 1.4, 1.6),
            ("huge.", 1.6, 1.75),
        ]
    )
    cues = build_cues(words, audio_end_s=3.0)
    assert cues[-1].end_s == 3.0  # the trailing silence is room enough
    assert validate_cues(cues, audio_duration_s=3.0) == []


def test_merge_never_exceeds_the_word_or_line_budget():
    # Dense speech: "One two" cannot merge with the 6-word continuation (8 > 7
    # words) and there is no silence to extend into. It stays short and is
    # reported; repairing it would break a caption rule, so nothing does.
    words = _words(
        [
            ("One", 0.0, 0.08),
            ("two", 0.08, 0.16),
            ("the", 0.16, 0.24),
            ("small", 0.24, 0.32),
            ("table", 0.32, 0.4),
            ("is", 0.4, 0.48),
            ("huge", 0.48, 0.56),
            ("today.", 0.56, 0.64),
        ]
    )
    cues = build_cues(words, audio_end_s=2.0)
    violations = validate_cues(cues, audio_duration_s=2.0)
    assert any("duration" in violation for violation in violations)
    assert any("could not be repaired" in " ".join(cue.warnings) for cue in cues)
    # The merge was refused, not forced: no cue exceeds the word budget.
    assert all(len(cue.text.split()) <= 7 for cue in cues)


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


# --- onset timing policy ------------------------------------------------------------

from studio.voice.captions import check_onset_timing  # noqa: E402


def _cue(start: float, end: float, index: int = 1):
    from studio.voice.captions import Cue

    return Cue(index=index, start_s=start, end_s=end, lines=("hello world",))


def test_onset_timing_accepts_on_time_and_slightly_early():
    cues = [_cue(1.0, 2.0), _cue(3.0, 4.0, index=2)]
    onsets = [1.0, 3.05]  # cue 1 exactly on onset; cue 2 0.05s early
    assert check_onset_timing(cues, onsets) == []


def test_onset_timing_flags_late_cue():
    cues = [_cue(1.2, 2.0)]
    onsets = [1.0]
    violations = check_onset_timing(cues, onsets)
    assert len(violations) == 1
    assert "late" in violations[0]


def test_onset_timing_flags_too_early_cue():
    cues = [_cue(0.7, 2.0)]
    onsets = [1.0]  # 0.3s early > 0.15s allowed
    violations = check_onset_timing(cues, onsets)
    assert len(violations) == 1
    assert "too early" in violations[0]


def test_onset_timing_flags_missing_onset():
    cues = [_cue(5.0, 6.0)]
    violations = check_onset_timing(cues, [1.0])
    assert len(violations) == 1
    assert "no onset" in violations[0]


# --- onset policy: pull-back and previous-cue trim ---------------------------------

import numpy as np  # noqa: E402

from studio.voice.captions import enforce_onset_policy  # noqa: E402

_RATE = 24000


def _burst(start_s: float, duration_s: float, total_s: float, rate: int = _RATE):
    pcm = np.zeros(int(total_s * rate), dtype="<i2")
    first = int(start_s * rate)
    last = min(len(pcm), int((start_s + duration_s) * rate))
    t = np.arange(last - first) / rate
    pcm[first:last] = (np.sin(2 * np.pi * 220 * t) * 8000).astype("<i2")
    return pcm


def test_enforce_onset_policy_pulls_late_cue_back_and_trims_previous():
    # Word 1 audible 0.5-1.5, word 2 audible 2.5-3.5. Cue 2's aligned start
    # (2.7) is late; cue 1's end overshoots to 2.6.
    pcm = _burst(0.5, 1.0, 4.0)
    second = _burst(2.5, 1.0, 4.0)
    for i in range(int(2.5 * _RATE), len(second)):
        pcm[i] = second[i]
    from studio.voice.captions import Cue

    cues = [
        Cue(1, 0.5, 2.6, ("hello",)),
        Cue(2, 2.7, 3.5, ("world",)),
    ]
    policy = enforce_onset_policy(cues, pcm, _RATE)
    assert policy[1].start_s == pytest.approx(2.5, abs=0.03)  # pulled back, never late
    assert policy[0].end_s == pytest.approx(2.5, abs=0.03)  # previous trimmed
    assert policy[0].end_s <= policy[1].start_s + 1e-9  # no overlap


def test_enforce_onset_policy_caps_earliness():
    # Aligned start much earlier than the audible onset: capped at 0.15 s early.
    pcm = _burst(2.0, 1.0, 4.0)
    from studio.voice.captions import Cue

    cues = [Cue(1, 1.7, 3.0, ("hello",))]
    policy = enforce_onset_policy(cues, pcm, _RATE)
    assert policy[0].start_s == pytest.approx(1.85, abs=0.03)
