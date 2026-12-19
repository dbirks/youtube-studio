"""Forced-alignment-style timing of approved script words against ASR word times.

Expected spoken tokens (normalized, in script order) are sequence-aligned to
ASR words (normalized per word). Matched expected words take the ASR word's
times. Expected words with no ASR counterpart are interpolated between their
matched neighbours: the gap is split evenly across the run, and each such word
is marked ``interpolated``. Coverage is the matched fraction.

Times are made monotonic (start >= previous end, end >= start) and clamped
inside [0, duration_s]. This is not a true forced aligner (no acoustic model);
it inherits ASR word-time errors and fills gaps by interpolation, which is why
verification (verify.py) and onset checks matter.
"""

from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from studio.voice.glossary import Glossary, WrittenSpan
from studio.voice.textnorm import normalize

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AsrWord:
    text: str
    start_s: float
    end_s: float
    confidence: float | None = None


@dataclass(frozen=True)
class AlignedWord:
    expected_index: int
    surface: str
    canonical: str
    start_s: float
    end_s: float
    matched: bool
    interpolated: bool
    asr_index: int | None
    #: Indices of the surface tokens of the expected text that form this word
    #: (a merged token like ``ple`` covers several; used to project times back
    #: onto written words via glossary spans).
    source_indices: tuple[int, ...] = ()


@dataclass
class TimedWrittenWord:
    """A written (approved-script) word with times projected from spoken words."""

    surface: str
    start_s: float
    end_s: float
    matched_any: bool


@dataclass
class AlignmentReport:
    words: list[AlignedWord] = field(default_factory=list)
    expected_tokens: int = 0
    asr_words: int = 0
    matched_tokens: int = 0
    duration_s: float = 0.0
    clamped: bool = False
    #: For segment-aware alignment: index of the first word of each segment
    #: (empty for whole-text ``align()``).
    first_word_indices: list[int] = field(default_factory=list)

    @property
    def coverage(self) -> float:
        return self.matched_tokens / self.expected_tokens if self.expected_tokens else 0.0

    @property
    def largest_gap_s(self) -> float:
        largest = 0.0
        for previous, following in zip(self.words, self.words[1:], strict=False):
            largest = max(largest, following.start_s - previous.end_s)
        return largest

    @property
    def largest_gap_after(self) -> int | None:
        largest_index: int | None = None
        largest = -1.0
        for index, (previous, following) in enumerate(
            zip(self.words, self.words[1:], strict=False)
        ):
            gap = following.start_s - previous.end_s
            if gap > largest:
                largest = gap
                largest_index = index
        return largest_index

    @property
    def monotonic(self) -> bool:
        return all(
            word.start_s >= previous.end_s - 1e-9 and word.end_s >= word.start_s
            for previous, word in zip(self.words, self.words[1:], strict=False)
        )

    @property
    def within_audio(self) -> bool:
        return all(
            0.0 <= word.start_s <= word.end_s <= self.duration_s + 1e-9 for word in self.words
        )

    def to_dict(self) -> dict:
        return {
            "coverage": round(self.coverage, 4),
            "expected_tokens": self.expected_tokens,
            "matched_tokens": self.matched_tokens,
            "asr_words": self.asr_words,
            "duration_s": round(self.duration_s, 3),
            "largest_gap_s": round(self.largest_gap_s, 3),
            "largest_gap_after_index": self.largest_gap_after,
            "monotonic": self.monotonic,
            "within_audio": self.within_audio,
            "clamped": self.clamped,
        }


def _word_key(word: AsrWord) -> str:
    tokens = normalize(word.text)
    if not tokens:
        return ""
    return " ".join(token.canonical for token in tokens)


@dataclass(frozen=True)
class SegmentSpan:
    """Sample range of one synthesized segment in the joined audio (seconds)."""

    id: str
    start_s: float
    end_s: float


def _finalize_words(
    times: dict[int, tuple[float, float]],
    tokens: list,
    match_for: dict[int, int],
    duration_s: float,
) -> tuple[list[AlignedWord], bool]:
    """Monotonicity repair and clamping shared by align() and align_segments()."""
    clamped = False
    previous_end = 0.0
    words: list[AlignedWord] = []
    for index, token in enumerate(tokens):
        start, end = times[index]
        if start < previous_end:
            start = previous_end
            clamped = True
        if end < start:
            end = start
            clamped = True
        if end > duration_s:
            end = duration_s
            clamped = True
        if start > duration_s:
            start = duration_s
            clamped = True
        previous_end = end
        words.append(
            AlignedWord(
                expected_index=index,
                surface=" ".join(token.surfaces),
                canonical=token.canonical,
                start_s=start,
                end_s=end,
                matched=index in match_for,
                interpolated=index not in match_for,
                asr_index=match_for.get(index),
                source_indices=token.source_indices,
            )
        )
    return words, clamped


def _match_expected_to_asr(
    expected_keys: list[str], asr_words: list[AsrWord]
) -> list[tuple[int, int]]:
    asr_keys = [_word_key(word) for word in asr_words]
    matcher = SequenceMatcher(None, expected_keys, asr_keys, autojunk=False)
    matches: list[tuple[int, int]] = []
    for tag, i1, i2, j1, _j2 in matcher.get_opcodes():
        if tag == "equal":
            matches.extend((i1 + k, j1 + k) for k in range(i2 - i1))
    return matches


def align_segments(
    expected_segments: list[tuple[str, SegmentSpan]],
    asr_words: list[AsrWord],
    *,
    duration_s: float,
    onsets: list[float] | None = None,
    glossary: Glossary | None = None,
    lag_correction_s: float = 0.0,
    snap_window_s: float = 0.6,
) -> AlignmentReport:
    """Align each segment's script words against ASR word times inside its own range.

    TTS knows exactly where every segment starts and ends; aligning the whole
    narration at once lets ASR drift and neighbouring segments' words bleed
    across boundaries (observed: sentence starts ~0.2 s late, up to 0.57 s
    wrong). This aligns each segment separately:

    - ASR words are assigned to the segment whose inter-segment pause midpoint
      they fall in;
    - unmatched words interpolate only inside their segment's range;
    - the first word of a segment is snapped to the first energy onset at or
      after the segment start (``onsets``, e.g. ``audio.energy_onsets``);
    - ``lag_correction_s`` is subtracted from every matched word except the
      segment's first, correcting the recogniser's usual lateness (only apply
      a correction measured to be consistent across voices; see
      ``measure_recogniser_lag``).
    """
    if glossary is not None:
        expected_segments = [
            (glossary.expand(text).spoken_text, span) for text, span in expected_segments
        ]
    all_tokens: list = []
    times: dict[int, tuple[float, float]] = {}
    match_for: dict[int, int] = {}
    first_word_indices: list[int] = []
    cursor = 0

    for segment_index, (expected_spoken, span) in enumerate(expected_segments):
        # Source indices must be global spoken-token positions (as
        # global_written_spans produces), so offset the per-segment ones.
        tokens = [
            dataclasses.replace(
                token,
                source_indices=tuple(source + cursor for source in token.source_indices),
            )
            for token in normalize(expected_spoken)
        ]
        if not tokens:
            continue
        previous_end_s = expected_segments[segment_index - 1][1].end_s
        lo = 0.0 if segment_index == 0 else (previous_end_s + span.start_s) / 2
        hi = (
            duration_s
            if segment_index == len(expected_segments) - 1
            else (span.end_s + expected_segments[segment_index + 1][1].start_s) / 2
        )
        segment_words = [
            (index, word) for index, word in enumerate(asr_words) if lo <= word.start_s < hi
        ]
        segment_asr = [word for _index, word in segment_words]
        expected_keys = [token.canonical for token in tokens]
        matches = _match_expected_to_asr(expected_keys, segment_asr)
        first_word_indices.append(cursor)

        segment_times: dict[int, tuple[float, float]] = {}
        segment_match_for: dict[int, int] = {}
        for expected_index, asr_index in matches:
            word = segment_asr[asr_index]
            start = max(span.start_s - 0.25, word.start_s)
            end = max(word.end_s, start)
            segment_times[expected_index] = (start, end)
            segment_match_for[expected_index] = asr_index

        # Unmatched words interpolate between matched neighbours inside the
        # segment range (segment bounds, not the whole audio).
        matched_positions = sorted(segment_match_for)
        for index in range(len(tokens)):
            if index in segment_match_for:
                continue
            before = max((i for i in matched_positions if i < index), default=None)
            after = min((i for i in matched_positions if i > index), default=None)
            if before is not None and after is not None:
                gap_start = segment_times[before][1]
                gap_end = segment_times[after][0]
            elif before is not None:
                gap_start = segment_times[before][1]
                gap_end = span.end_s
            elif after is not None:
                gap_start = span.start_s
                gap_end = segment_times[after][0]
            else:
                gap_start, gap_end = span.start_s, span.end_s
            if gap_end < gap_start:
                gap_end = gap_start
            # Share the gap among this run of unmatched words only.
            run_start = 0 if before is None else before + 1
            run_end = len(tokens) if after is None else after
            count = run_end - run_start
            run_position = index - run_start
            start = gap_start + (gap_end - gap_start) * run_position / count
            end = gap_start + (gap_end - gap_start) * (run_position + 1) / count
            segment_times[index] = (start, end)

        # Snap the segment's first word to the energy onset.
        if onsets:
            window_lo = span.start_s - 0.05
            window_hi = span.start_s + snap_window_s
            candidates = [onset for onset in onsets if window_lo <= onset <= window_hi]
            if candidates:
                onset_s = min(candidates)
                start, end = segment_times[0]
                segment_times[0] = (onset_s, max(end, onset_s))

        # Recogniser lateness correction for the other matched words.
        if lag_correction_s:
            for expected_index, (start, end) in list(segment_times.items()):
                if expected_index == 0 or expected_index not in segment_match_for:
                    continue
                corrected_start = start - lag_correction_s
                corrected_end = end - lag_correction_s
                if corrected_end < corrected_start:
                    corrected_end = corrected_start
                segment_times[expected_index] = (corrected_start, corrected_end)

        for expected_index, (start, end) in segment_times.items():
            times[cursor + expected_index] = (start, end)
            if expected_index in segment_match_for:
                match_for[cursor + expected_index] = segment_match_for[expected_index]
        all_tokens.extend(tokens)
        cursor += len(tokens)

    report = AlignmentReport(
        expected_tokens=len(all_tokens),
        asr_words=len(asr_words),
        matched_tokens=len(match_for),
        duration_s=duration_s,
        first_word_indices=first_word_indices,
    )
    if not all_tokens:
        return report
    words, clamped = _finalize_words(times, all_tokens, match_for, duration_s)
    report.words = words
    report.clamped = clamped
    return report


def measure_recogniser_lag(
    report: AlignmentReport,
    onsets: list[float],
    *,
    window_s: float = 0.25,
) -> list[float]:
    """Per-word (ASR start - nearest energy onset) for matched words.

    Segment-first words are excluded (they are snapped to the onset, so their
    lag is zero by construction). Returns the raw per-word lags; the caller
    aggregates (median) and decides whether the lateness is consistent enough
    to correct. Onsets are a heuristic, so treat the numbers as an estimate.
    """
    firsts = set(report.first_word_indices)
    lags: list[float] = []
    for index, word in enumerate(report.words):
        if not word.matched or index in firsts:
            continue
        best: float | None = None
        best_distance = window_s
        for onset in onsets:
            distance = abs(onset - word.start_s)
            if distance <= best_distance:
                best_distance = distance
                best = onset
        if best is not None:
            lags.append(word.start_s - best)
    return lags


def align(
    expected_spoken: str,
    asr_words: list[AsrWord],
    *,
    duration_s: float,
    glossary: Glossary | None = None,
) -> AlignmentReport:
    if glossary is not None:
        expected_spoken = glossary.expand(expected_spoken).spoken_text
    expected_tokens = normalize(expected_spoken)
    expected_keys = [token.canonical for token in expected_tokens]
    asr_keys = [_word_key(word) for word in asr_words]

    matcher = SequenceMatcher(None, expected_keys, asr_keys, autojunk=False)
    matches: list[tuple[int, int]] = []
    for tag, i1, i2, j1, _j2 in matcher.get_opcodes():
        if tag == "equal":
            matches.extend((i1 + k, j1 + k) for k in range(i2 - i1))

    report = AlignmentReport(
        expected_tokens=len(expected_tokens),
        asr_words=len(asr_words),
        matched_tokens=len(matches),
        duration_s=duration_s,
    )
    if not expected_tokens:
        return report
    if not asr_words:
        # No ASR word times at all: spread evenly over the audio, all interpolated.
        step = duration_s / len(expected_tokens)
        report.words = [
            AlignedWord(
                index,
                " ".join(token.surfaces),
                token.canonical,
                index * step,
                (index + 1) * step,
                False,
                True,
                None,
                token.source_indices,
            )
            for index, token in enumerate(expected_tokens)
        ]
        report.clamped = True
        return report

    match_for = dict(matches)  # expected index -> asr index

    # Matched words take ASR times; runs of unmatched words interpolate.
    times: dict[int, tuple[float, float]] = {}
    for expected_index, asr_index in matches:
        word = asr_words[asr_index]
        start = max(0.0, word.start_s)
        end = max(word.end_s, start)
        times[expected_index] = (start, end)

    matched_indices = sorted(match_for)
    # Group unmatched words into runs between matched neighbours.
    runs: list[list[int]] = []
    run: list[int] = []
    for index in range(len(expected_tokens)):
        if index in match_for:
            if run:
                runs.append(run)
                run = []
        else:
            run.append(index)
    if run:
        runs.append(run)

    for current_run in runs:
        before = max((i for i in matched_indices if i < current_run[0]), default=None)
        after = min((i for i in matched_indices if i > current_run[-1]), default=None)
        if before is not None and after is not None:
            gap_start = times[before][1]
            gap_end = times[after][0]
        elif before is not None:
            gap_start = times[before][1]
            gap_end = duration_s
        elif after is not None:
            gap_start = 0.0
            gap_end = times[after][0]
        else:
            gap_start, gap_end = 0.0, duration_s
        if gap_end < gap_start:
            gap_end = gap_start
        count = len(current_run)
        for position, index in enumerate(current_run):
            start = gap_start + (gap_end - gap_start) * position / count
            end = gap_start + (gap_end - gap_start) * (position + 1) / count
            times[index] = (start, end)

    words, clamped = _finalize_words(times, expected_tokens, match_for, duration_s)
    report.words = words
    report.clamped = clamped
    return report


def _nearest_aligned_word(report: AlignmentReport, span: WrittenSpan) -> AlignedWord | None:
    """The aligned word whose spoken-token indices sit nearest to ``span``.

    Distance is measured in spoken-token positions (the span's token range vs
    the word's ``source_indices``); for a zero-width span the span point is
    the target. Returns None when the report carries no token provenance.
    """
    if span.spoken_end > span.spoken_start:
        target = (span.spoken_start + span.spoken_end - 1) / 2
    else:
        target = float(span.spoken_start)
    best: AlignedWord | None = None
    best_distance = float("inf")
    for word in report.words:
        if not word.source_indices:
            continue
        distance = min(abs(index - target) for index in word.source_indices)
        if distance < best_distance:
            best_distance = distance
            best = word
    return best


def project_to_written(report: AlignmentReport, spans: list[WrittenSpan]) -> list[TimedWrittenWord]:
    """Project aligned spoken-word times onto written words via span mapping.

    Spans index the canonical spoken tokens (``normalize``'s output, the same
    space as the aligned words' ``source_indices``); several surface tokens
    can merge into one aligned word (``P L E`` -> ``ple``), so the projection
    goes through ``source_indices``.

    One odd token must never fail a video: a span whose tokens are missing
    from the alignment (an odd token the canonical tokenizer dropped or merged
    differently from the span builder) takes the time of its nearest aligned
    neighbour and is marked ``matched_any=False``, with a warning naming the
    span. Only a report with no aligned words at all cannot be projected.
    """
    # One source index can carry several canonical words (a contraction like
    # ``doesn't`` normalizes to ``do not`` sharing the surface index), so the
    # span's first and last source indices may belong to different words.
    first_at: dict[int, AlignedWord] = {}
    last_at: dict[int, AlignedWord] = {}
    for word in report.words:
        for source_index in word.source_indices:
            first_at.setdefault(source_index, word)
            last_at[source_index] = word
    projected: list[TimedWrittenWord] = []
    for span in spans:
        first_word = first_at.get(span.spoken_start)
        last_word = (
            last_at.get(span.spoken_end - 1) if span.spoken_end > span.spoken_start else None
        )
        if first_word is None or last_word is None:
            neighbour = _nearest_aligned_word(report, span)
            if neighbour is None:
                raise ValueError(
                    "cannot project written spans: the alignment has no words with "
                    f"token provenance (span {span.written_surface!r} -> "
                    f"{span.spoken_start}:{span.spoken_end})"
                )
            logger.warning(
                "written span %r (spoken tokens %d:%d) has no aligned token; taking the "
                "time of the nearest aligned word %r (%.3f-%.3f s) instead",
                span.written_surface,
                span.spoken_start,
                span.spoken_end,
                neighbour.canonical,
                neighbour.start_s,
                neighbour.end_s,
            )
            projected.append(
                TimedWrittenWord(
                    surface=span.written_surface,
                    start_s=neighbour.start_s,
                    end_s=neighbour.end_s,
                    matched_any=False,
                )
            )
            continue
        projected.append(
            TimedWrittenWord(
                surface=span.written_surface,
                start_s=first_word.start_s,
                end_s=last_word.end_s,
                matched_any=first_word.matched or last_word.matched,
            )
        )
    return projected
