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

from dataclasses import dataclass, field
from difflib import SequenceMatcher

from studio.voice.glossary import Glossary, WrittenSpan
from studio.voice.textnorm import normalize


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

    # Monotonicity and clamping.
    clamped = False
    previous_end = 0.0
    words: list[AlignedWord] = []
    for index, token in enumerate(expected_tokens):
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
    report.words = words
    report.clamped = clamped
    return report


def project_to_written(report: AlignmentReport, spans: list[WrittenSpan]) -> list[TimedWrittenWord]:
    """Project aligned spoken-word times onto written words via span mapping.

    Spans index the surface tokens of the expected spoken text; aligned words
    are canonical tokens (several surface tokens can merge into one, e.g.
    ``P L E`` -> ``ple``), so the projection goes through the aligned words'
    ``source_indices``.
    """
    spoken_to_word: dict[int, AlignedWord] = {}
    for word in report.words:
        for source_index in word.source_indices:
            spoken_to_word[source_index] = word
    projected: list[TimedWrittenWord] = []
    for span in spans:
        if span.spoken_end <= span.spoken_start:
            continue
        first_word = spoken_to_word.get(span.spoken_start)
        last_word = spoken_to_word.get(span.spoken_end - 1)
        if first_word is None or last_word is None:
            raise IndexError(
                "written span references spoken tokens missing from the alignment "
                f"(span {span.written_surface!r} -> {span.spoken_start}:{span.spoken_end})"
            )
        projected.append(
            TimedWrittenWord(
                surface=span.written_surface,
                start_s=first_word.start_s,
                end_s=last_word.end_s,
                matched_any=first_word.matched or last_word.matched,
            )
        )
    return projected
