"""Alignment of script words to ASR word times: coverage, interpolation, bounds."""

from studio.voice.align import align, project_to_written
from studio.voice.glossary import WrittenSpan

# ASR heard every word except "sat" (missing) and added an extra "the".
EXPECTED = "the cat sat on the mat"
ASR_WORDS = [
    ("the", 0.00, 0.20),
    ("cat", 0.30, 0.55),
    ("on", 0.90, 1.10),
    ("the", 1.20, 1.35),
    ("mat", 1.40, 1.70),
]


def _asr_words():
    from studio.voice.align import AsrWord

    return [AsrWord(text=text, start_s=start, end_s=end) for text, start, end in ASR_WORDS]


def test_coverage_and_matched_times():
    report = align(EXPECTED, _asr_words(), duration_s=2.0)
    assert report.expected_tokens == 6
    assert report.matched_tokens == 5
    assert abs(report.coverage - 5 / 6) < 1e-9
    by_canonical = {word.canonical: word for word in report.words}
    cat = by_canonical["cat"]
    assert cat.matched and not cat.interpolated
    assert (cat.start_s, cat.end_s) == (0.30, 0.55)


def test_missing_word_interpolated_between_neighbours():
    report = align(EXPECTED, _asr_words(), duration_s=2.0)
    sat = report.words[2]
    assert sat.canonical == "sat"
    assert sat.interpolated and not sat.matched
    # Interpolated between cat end (0.55) and on start (0.90).
    assert 0.55 <= sat.start_s <= sat.end_s <= 0.90
    assert sat.end_s - sat.start_s > 0


def test_times_monotonic_and_within_audio():
    report = align(EXPECTED, _asr_words(), duration_s=2.0)
    assert report.monotonic
    assert report.within_audio
    for word in report.words:
        assert 0.0 <= word.start_s <= word.end_s <= 2.0


def test_largest_gap_reported():
    report = align(EXPECTED, _asr_words(), duration_s=2.0)
    # Gap between "cat" (ends 0.55) and interpolated "sat"/"on" region; the
    # largest gap is between matched neighbours when interpolation fills less.
    assert report.largest_gap_s >= 0.0
    assert report.largest_gap_after is not None


def test_all_unmatched_spreads_over_audio():
    report = align("alpha beta", [], duration_s=4.0)
    assert report.coverage == 0.0
    assert len(report.words) == 2
    assert all(word.interpolated for word in report.words)
    assert report.words[0].start_s == 0.0
    assert report.words[1].end_s == 4.0


def test_asr_word_times_out_of_order_get_clamped():
    # ASR times that go backwards must be repaired to monotonic.
    from studio.voice.align import AsrWord

    bad = [
        AsrWord(text="the", start_s=1.0, end_s=1.2),
        AsrWord(text="cat", start_s=0.5, end_s=0.7),  # before the first word
        AsrWord(text="sat", start_s=0.8, end_s=1.5),
    ]
    report = align("the cat sat", bad, duration_s=2.0)
    assert report.monotonic
    assert report.clamped
    for word in report.words:
        assert word.end_s >= word.start_s


def test_end_beyond_audio_is_clamped():
    from studio.voice.align import AsrWord

    late = [AsrWord(text="the cat sat", start_s=1.8, end_s=3.0)]
    report = align("the cat sat", late, duration_s=2.0)
    assert report.within_audio
    assert all(word.end_s <= 2.0 for word in report.words)


def test_project_to_written_uses_spans():
    report = align(EXPECTED, _asr_words(), duration_s=2.0)
    spans = [
        WrittenSpan(0, "the", 0, 1),
        WrittenSpan(1, "cat", 1, 2),
        WrittenSpan(2, "sat", 2, 3),
        WrittenSpan(3, "on", 3, 4),
        WrittenSpan(4, "the", 4, 5),
        WrittenSpan(5, "mat", 5, 6),
    ]
    projected = project_to_written(report, spans)
    assert len(projected) == 6
    assert projected[0].surface == "the"
    assert projected[0].start_s == 0.0
    assert projected[2].surface == "sat"
    assert not projected[2].matched_any  # interpolated word
    assert projected[2].start_s >= 0.55
    assert projected[1].matched_any


def test_align_handles_punctuation_in_asr_words():
    from studio.voice.align import AsrWord

    words = [
        AsrWord(text="The", start_s=0.0, end_s=0.2),
        AsrWord(text="cat,", start_s=0.3, end_s=0.5),
        AsrWord(text="sat.", start_s=0.6, end_s=0.8),
    ]
    report = align("the cat sat", words, duration_s=1.0)
    assert report.coverage == 1.0
    assert report.words[1].canonical == "cat"


def test_project_to_written_with_merged_spoken_tokens():
    # Regression: "P L E" normalizes to one canonical token covering three
    # surface tokens; spans index surface tokens, projection must still work.
    from studio.voice.align import AsrWord

    words = [
        AsrWord(text="the", start_s=0.0, end_s=0.2),
        AsrWord(text="PLE", start_s=0.3, end_s=0.8),
        AsrWord(text="model", start_s=0.9, end_s=1.2),
    ]
    report = align("the P L E model", words, duration_s=1.5)
    assert report.coverage == 1.0
    ple = next(word for word in report.words if word.canonical == "ple")
    assert ple.source_indices == (1, 2, 3)
    spans = [
        WrittenSpan(0, "the", 0, 1),
        WrittenSpan(1, "P", 1, 2),
        WrittenSpan(2, "L", 2, 3),
        WrittenSpan(3, "E", 3, 4),
        WrittenSpan(4, "model", 4, 5),
    ]
    projected = project_to_written(report, spans)
    assert len(projected) == 5
    assert projected[1].start_s == projected[2].start_s == projected[3].start_s == 0.3
    assert projected[1].end_s == projected[2].end_s == projected[3].end_s == 0.8
    assert projected[4].start_s == 0.9


# --- segment-aware alignment ---------------------------------------------------

import pytest  # noqa: E402

from studio.voice.align import (  # noqa: E402
    SegmentSpan,
    align_segments,
    measure_recogniser_lag,
)
from studio.voice.asr import AsrWord  # noqa: E402

# Two segments: s1 = "the cat sat" (0.0-1.7s), pause, s2 = "on the mat" (2.0-3.7s).
# ASR word times have clear gaps and the recogniser's usual ~0.2s lateness on
# s1; s2 words start at their true onsets.
SEG_EXPECTED = [
    ("the cat sat", SegmentSpan("s1", 0.0, 1.7)),
    ("on the mat", SegmentSpan("s2", 2.0, 3.7)),
]
SEG_ASR = [
    ("the", 0.20, 0.30),
    ("cat", 0.60, 0.85),
    ("sat", 1.00, 1.20),
    ("on", 2.20, 2.40),
    ("the", 2.60, 2.75),
    ("mat", 2.90, 3.20),
]
SEG_ONSETS = [0.20, 0.60, 1.00, 2.20, 2.60, 2.90]


def _seg_asr():
    from studio.voice.align import AsrWord

    return [AsrWord(text=t, start_s=s, end_s=e) for t, s, e in SEG_ASR]


def test_align_segments_matches_within_own_range():
    report = align_segments(SEG_EXPECTED, _seg_asr(), duration_s=4.0)
    assert report.expected_tokens == 6
    assert report.matched_tokens == 6
    # Each word took the ASR time of its own segment's word.
    assert (report.words[0].start_s, report.words[0].end_s) == (0.20, 0.30)
    assert (report.words[3].start_s, report.words[3].end_s) == (2.20, 2.40)
    assert report.first_word_indices == [0, 3]
    assert report.monotonic and report.within_audio


def test_align_segments_snaps_first_word_to_onset():
    # Energy onsets slightly before the ASR starts: first words snap to them.
    onsets = [0.15, 0.60, 1.00, 2.15, 2.60, 2.90]
    report = align_segments(SEG_EXPECTED, _seg_asr(), duration_s=4.0, onsets=onsets)
    assert report.words[0].start_s == 0.15
    assert report.words[3].start_s == 2.15  # s2's first word snapped too
    # The second word of s1 keeps its ASR time (no lag correction given).
    assert report.words[1].start_s == 0.60


def test_align_segments_lag_correction_moves_other_words_only():
    report = align_segments(
        SEG_EXPECTED,
        _seg_asr(),
        duration_s=4.0,
        onsets=SEG_ONSETS,
        lag_correction_s=0.15,
    )
    # First words: snapped to onset, not corrected.
    assert report.words[0].start_s == 0.20
    assert report.words[3].start_s == 2.20
    # Other matched words: shifted earlier by the correction.
    assert report.words[1].start_s == pytest.approx(0.60 - 0.15)
    assert report.words[4].start_s == pytest.approx(2.60 - 0.15)
    assert report.monotonic and not report.clamped


def test_align_segments_interpolation_stays_inside_segment():
    # s1's middle word is missing from ASR: it interpolates between s1's
    # matched neighbours, never crossing into the pause or s2.
    asr = [w for w in _seg_asr() if w.text != "cat"]
    report = align_segments(SEG_EXPECTED, asr, duration_s=4.0)
    cat = report.words[1]
    assert cat.interpolated
    assert 0.30 <= cat.start_s <= cat.end_s <= 1.00


def test_align_segments_no_asr_words_spreads_per_segment():
    report = align_segments(SEG_EXPECTED, [], duration_s=4.0)
    assert report.matched_tokens == 0
    assert len(report.words) == 6
    # All words inside their segment's range.
    for word in report.words[:3]:
        assert 0.0 <= word.start_s <= word.end_s <= 1.7
    for word in report.words[3:]:
        assert 2.0 <= word.start_s <= word.end_s <= 3.7


def test_measure_recogniser_lag_excludes_segment_firsts():
    report = align_segments(SEG_EXPECTED, _seg_asr(), duration_s=4.0, onsets=SEG_ONSETS)
    lags = measure_recogniser_lag(report, SEG_ONSETS)
    # Only non-first matched words count: 4 words, onsets exactly on time.
    assert len(lags) == 4
    assert all(abs(lag) < 1e-9 for lag in lags)


def test_two_separate_unheard_runs_each_fill_their_own_gap() -> None:
    heard = [
        AsrWord(text="one", start_s=0.0, end_s=1.0),
        AsrWord(text="table", start_s=2.0, end_s=3.0),
        AsrWord(text="row", start_s=4.0, end_s=5.0),
    ]
    report = align_segments(
        [("one big table missing row", SegmentSpan("s", 0.0, 5.0))], heard, duration_s=5.0
    )
    times = [(w.start_s, w.end_s) for w in report.words]
    assert times[1] == (1.0, 2.0)
    assert times[3] == (3.0, 4.0)
