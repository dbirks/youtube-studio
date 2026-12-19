"""Calm phrase captions from verified, aligned written text.

Cues group approved-script words into phrases of 2 to 7 words broken at natural
boundaries (punctuation first, then clause edges), wrap to at most 2 balanced
lines of 32 characters, last at least 0.8 s each and never overlap. The
displayed text is always the approved written text; timings come from the
spoken-word alignment projected through the glossary span map.

Export: SRT and WebVTT from the same cue model (docs/media-pipeline.md step 5).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from studio.voice import audio
from studio.voice.align import TimedWrittenWord

MAX_WORDS_PER_CUE = 7
MIN_WORDS_PER_CUE = 2
MAX_CHARS_PER_LINE = 32
MAX_LINES_PER_CUE = 2
#: A line that is a single word of at most this many characters is "short":
#: greedy wrapping must not strand one alone ("... than what / fits").
_LONE_WORD_MAX_CHARS = 5
MIN_CUE_DURATION_S = 0.8
#: A caption may appear at most this many seconds early, and never late
#: (relative to the energy onset of its first word's segment position).
MAX_CUE_EARLY_S = 0.15

#: Words that prefer to start a new cue rather than end one.
#: Words that prefer to start a new cue rather than end one (clause edges).
#: Copular verbs are deliberately absent: breaking before "are"/"is" splits
#: subject from predicate and produces short, unnatural cues.
_BREAK_BEFORE = frozenset(
    {
        "and",
        "but",
        "or",
        "so",
        "because",
        "when",
        "while",
        "if",
        "then",
        "that",
        "which",
        "who",
        "whom",
        "whose",
        "the",
        "a",
        "an",
        "to",
        "of",
        "for",
        "in",
        "on",
        "at",
        "by",
        "with",
        "from",
        "as",
        "into",
        "onto",
        "than",
    }
)
_SENTENCE_END_RE = re.compile(r"[.!?][\"')\]]*$")
_CLAUSE_END_RE = re.compile(r"[,;:—–][\"')\]]*$")
_UNIT_RE = re.compile(r"[\d][\d.,]*")
_SHORT_ALPHA_RE = re.compile(r"[A-Za-z]{1,4}$")


@dataclass(frozen=True)
class Cue:
    index: int  # 1-based
    start_s: float
    end_s: float
    lines: tuple[str, ...]
    warnings: tuple[str, ...] = field(default=())

    @property
    def text(self) -> str:
        return " ".join(self.lines)

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


def _units(words: list[TimedWrittenWord], glue: frozenset[str]) -> list[list[TimedWrittenWord]]:
    """Group words into atomic units: glue phrases stay whole, number+unit glue."""
    lowered_glue = {phrase.lower() for phrase in glue}
    units: list[list[TimedWrittenWord]] = []
    index = 0
    while index < len(words):
        matched = False
        for length in (4, 3, 2):  # longest glue phrase first
            if index + length > len(words):
                continue
            phrase = " ".join(word.surface for word in words[index : index + length]).lower()
            if phrase in lowered_glue:
                units.append(words[index : index + length])
                index += length
                matched = True
                break
        if matched:
            continue
        word = words[index]
        # number + unit glue: "2.5" + "GB" stays together
        if (
            index + 1 < len(words)
            and _UNIT_RE.search(word.surface)
            and _SHORT_ALPHA_RE.search(words[index + 1].surface)
            and not _SENTENCE_END_RE.search(word.surface)
        ):
            units.append([word, words[index + 1]])
            index += 2
            continue
        units.append([word])
        index += 1
    return units


def _ends_sentence(cue: Cue) -> bool:
    """True when the cue's last word closes a sentence (merges stop here)."""
    return bool(_SENTENCE_END_RE.search(cue.lines[-1]))


def _merge_fits(merged_text: str, max_words: int, max_chars: int, max_lines: int) -> bool:
    """A merged cue may never break the word or line-budget rules."""
    if len(merged_text.split()) > max_words:
        return False
    return len(_wrap(merged_text, max_chars)) <= max_lines


def _end_score(words: list[TimedWrittenWord]) -> int:
    """Score for ending a cue after ``words``: sentence end > clause end > none."""
    previous = words[-1]
    if _SENTENCE_END_RE.search(previous.surface):
        return 3
    if _CLAUSE_END_RE.search(previous.surface):
        return 2
    return 0


def _greedy_wrap(text: str, max_chars: int) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in text.split(" "):
        candidate = word if not current else f"{current} {word}"
        if len(candidate) <= max_chars:
            current = candidate
            continue
        if current:
            lines.append(current)
        current = word
        while len(current) > max_chars:  # a single very long word: hard cut
            lines.append(current[:max_chars])
            current = current[max_chars:]
    if current:
        lines.append(current)
    return lines


def _needs_balancing(lines: list[str]) -> bool:
    """True when a two-line split strands a word or badly skews the lines.

    Greedy wrapping fills the first line to the budget, so the second line can
    end up far below a third of the first (``"... than what / fits"``) or hold
    a single short word alone.
    """
    first_len, second_len = len(lines[0]), len(lines[1])
    if min(first_len, second_len) * 3 < max(first_len, second_len):
        return True
    return any(len(line.split(" ")) == 1 and len(line) <= _LONE_WORD_MAX_CHARS for line in lines)


def _best_two_line_split(text: str, max_chars: int) -> list[str] | None:
    """The most balanced two-line split of ``text``, or None when impossible.

    Considers every word boundary; a split is valid only when both lines fit
    the budget. Minimising the length difference never strands a word and
    keeps lines as equal as the budget allows.
    """
    words = text.split(" ")
    if len(words) < 2:
        return None
    best: tuple[int, int] | None = None  # (imbalance, split index)
    for split in range(1, len(words)):
        first = " ".join(words[:split])
        second = " ".join(words[split:])
        if len(first) > max_chars or len(second) > max_chars:
            continue
        imbalance = abs(len(first) - len(second))
        if best is None or imbalance < best[0]:
            best = (imbalance, split)
    if best is None:
        return None
    split = best[1]
    return [" ".join(words[:split]), " ".join(words[split:])]


def _wrap(text: str, max_chars: int) -> list[str]:
    lines = _greedy_wrap(text, max_chars)
    if len(lines) == 2 and _needs_balancing(lines):
        balanced = _best_two_line_split(text, max_chars)
        if balanced is not None:
            lines = balanced
    return lines


def build_cues(
    words: list[TimedWrittenWord],
    *,
    glue: frozenset[str] = frozenset(),
    max_words: int = MAX_WORDS_PER_CUE,
    min_words: int = MIN_WORDS_PER_CUE,
    max_chars: int = MAX_CHARS_PER_LINE,
    max_lines: int = MAX_LINES_PER_CUE,
    min_duration_s: float = MIN_CUE_DURATION_S,
    audio_end_s: float | None = None,
) -> list[Cue]:
    words = [word for word in words if word.surface.strip()]
    if not words:
        return []
    units = _units(words, glue)

    # Greedy grouping: end a cue at sentence/clause punctuation once we have at
    # least min_words words, or before a word that prefers to start a cue; never
    # exceed max_words or the 2-line character budget.
    groups: list[list[TimedWrittenWord]] = []
    current: list[TimedWrittenWord] = []
    for unit in units:
        if current:
            candidate_text = " ".join(word.surface for word in current + unit)
            over_words = len(current) + len(unit) > max_words
            over_lines = len(_wrap(candidate_text, max_chars)) > max_lines
            start_prefers_break = (
                len(current) >= min_words
                and unit[0].surface.lower().strip('.,;:!?"') in _BREAK_BEFORE
            )
            if over_words or over_lines or start_prefers_break:
                groups.append(current)
                current = list(unit)
                continue
        current.extend(unit)
        if len(current) >= min_words and _end_score(current) > 0:
            groups.append(current)
            current = []
    if current:
        if groups and len(groups[-1]) + len(current) <= max_words:
            groups[-1].extend(current)  # merge a short tail into the previous cue
        else:
            groups.append(current)

    cues: list[Cue] = []
    for index, flat in enumerate(groups):
        start = flat[0].start_s
        end = flat[-1].end_s
        text = " ".join(word.surface for word in flat)
        lines = tuple(_wrap(text, max_chars))
        cues.append(Cue(index=index + 1, start_s=start, end_s=end, lines=lines))

    # Enforce minimum duration and no overlaps. A short caption is style, not
    # integrity (ADR 0007), so it is repaired here and never discarded: merge
    # the cue with a neighbour in the same sentence while the merged cue still
    # fits the word and line budgets (the shorter neighbour wins), otherwise
    # extend it into the silence after it. A cue no repair can fix stays short
    # and carries a warning; validate_cues reports it and the pipeline turns it
    # into the "caption_timing" warning check instead of losing the video.
    repaired: list[Cue] = []
    consumed: set[int] = set()
    for index in range(len(cues)):
        if index in consumed:
            continue
        cue = cues[index]
        if cue.duration_s >= min_duration_s:
            repaired.append(cue)
            continue
        notes: list[str] = []
        # 1. Merge with a neighbour in the same sentence within budget.
        neighbours: list[int] = []
        if index > 0 and (index - 1) not in consumed and not _ends_sentence(cues[index - 1]):
            neighbours.append(index - 1)
        if index + 1 < len(cues) and not _ends_sentence(cue):
            neighbours.append(index + 1)
        best: tuple[int, int] | None = None  # (merged word count, neighbour index)
        for neighbour in neighbours:
            other = cues[neighbour]
            merged_text = (
                f"{other.text} {cue.text}" if neighbour < index else f"{cue.text} {other.text}"
            )
            if _merge_fits(merged_text, max_words, max_chars, max_lines):
                count = len(merged_text.split())
                if best is None or count < best[0]:
                    best = (count, neighbour)
        if best is not None:
            neighbour = best[1]
            other = cues[neighbour]
            merged_text = (
                f"{other.text} {cue.text}" if neighbour < index else f"{cue.text} {other.text}"
            )
            merged = Cue(
                index=min(cue.index, other.index),
                start_s=min(cue.start_s, other.start_s),
                end_s=max(cue.end_s, other.end_s),
                lines=tuple(_wrap(merged_text, max_chars)),
                warnings=cue.warnings + other.warnings,
            )
            if neighbour < index:
                # The neighbour was appended in the previous iteration; replace
                # it with the merged cue and consume this one.
                repaired[-1] = merged
                consumed.add(index)
            else:
                consumed.add(neighbour)
                repaired.append(merged)
            continue
        # 2. Extend into the silence after the cue, up to the next cue's start.
        if index + 1 < len(cues) and cues[index + 1].start_s - cue.start_s >= min_duration_s:
            repaired.append(
                Cue(cue.index, cue.start_s, cues[index + 1].start_s, cue.lines, cue.warnings)
            )
            continue
        # 3. A final cue may outlast the speech: extend into the trailing silence.
        if index == len(cues) - 1:
            target = cue.start_s + min_duration_s
            if audio_end_s is not None:
                target = max(target, audio_end_s)
            if audio_end_s is None or audio_end_s - cue.start_s < min_duration_s - 1e-9:
                notes.append(f"short final cue ({cue.duration_s:.2f}s) extended")
            repaired.append(
                Cue(cue.index, cue.start_s, target, cue.lines, cue.warnings + tuple(notes))
            )
            continue
        # 4. No repair fits: keep the cue short (extended to the next start at
        #    most) and report it; the warning check carries it, not a failure.
        end_s = max(cue.end_s, cues[index + 1].start_s)
        notes.append(f"short cue ({cue.duration_s:.2f}s) could not be repaired")
        repaired.append(Cue(cue.index, cue.start_s, end_s, cue.lines, cue.warnings + tuple(notes)))
    cues = repaired

    result: list[Cue] = []
    for cue in cues:
        extra = cue.warnings
        if len(cue.lines) > 1 or any(len(line) > max_chars for line in cue.lines):
            extra += ("line budget exceeded",)
        if len(cue.text.split()) < min_words:
            extra += (f"fewer than {min_words} words",)
        if len(cue.text.split()) > max_words:
            extra += (f"more than {max_words} words",)
        result.append(Cue(cue.index, cue.start_s, cue.end_s, cue.lines, extra))
    return result


def enforce_onset_policy(
    cues: list[Cue],
    pcm,
    sample_rate: int,
    *,
    max_early_s: float = MAX_CUE_EARLY_S,
    window_s: float = 0.45,
    min_previous_s: float = 0.3,
) -> list[Cue]:
    """Apply the caption timing policy: at most ``max_early_s`` early, never late.

    For each cue, the audible local onset of its first word is estimated from
    the audio (``audio.local_onset_estimate``). If the alignment placed the
    cue after that onset, the cue is pulled back to it (captions never appear
    late); earliness is capped at ``max_early_s``. ASR word-end times often
    overshoot into the next word, so when a cue is pulled back before the
    previous cue's end, the previous cue is trimmed to the new boundary (never
    below ``min_previous_s`` long). Cues without a detectable local onset keep
    their aligned start.
    """
    result: list[Cue] = []
    for cue in cues:
        start = cue.start_s
        onset = audio.local_onset_estimate(pcm, sample_rate, start, window_s=window_s)
        if onset is not None:
            if start > onset:
                start = onset  # never late
            if onset - start > max_early_s:
                start = onset - max_early_s  # cap earliness
        if result and start < result[-1].end_s:
            previous = result[-1]
            trimmed_end = max(start, previous.start_s + min_previous_s)
            result[-1] = Cue(
                previous.index, previous.start_s, trimmed_end, previous.lines, previous.warnings
            )
            start = max(start, trimmed_end)
        end = max(cue.end_s, start)
        result.append(Cue(cue.index, start, end, cue.lines, cue.warnings))
    return result


def check_onset_timing(
    cues: list[Cue],
    onsets: list[float],
    *,
    max_early_s: float = MAX_CUE_EARLY_S,
    window_s: float = 0.4,
) -> list[str]:
    """Check cues against audio energy onsets: at most ``max_early_s`` early,
    never late. Returns a list of violations (empty means compliant).

    Energy onsets are a heuristic, not ground truth; this checks the caption
    policy (never appear after the speech starts, never more than
    ``max_early_s`` before) against the best available estimate of it.
    """
    violations: list[str] = []
    for cue in cues:
        best: float | None = None
        best_distance = window_s
        for onset in onsets:
            distance = abs(onset - cue.start_s)
            if distance <= best_distance:
                best_distance = distance
                best = onset
        if best is None:
            violations.append(
                f"cue {cue.index}: no onset within {window_s}s of start {cue.start_s:.3f}s"
            )
            continue
        if cue.start_s > best + 1e-9:
            violations.append(
                f"cue {cue.index}: starts {cue.start_s - best:.3f}s after onset (late)"
            )
        elif best - cue.start_s > max_early_s + 1e-9:
            violations.append(
                f"cue {cue.index}: starts {best - cue.start_s:.3f}s before onset (too early)"
            )
    return violations


def _timestamp(seconds: float, *, vtt: bool) -> str:
    if seconds < 0:
        seconds = 0.0
    total_millis = int(round(seconds * 1000))
    hours, rem = divmod(total_millis, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    separator = "." if vtt else ","
    return f"{hours:02d}:{minutes:02d}:{secs:02d}{separator}{millis:03d}"


def export_srt(cues: list[Cue]) -> str:
    blocks = []
    for cue in cues:
        body = "\n".join(cue.lines)
        blocks.append(
            f"{cue.index}\n{_timestamp(cue.start_s, vtt=False)} --> "
            f"{_timestamp(cue.end_s, vtt=False)}\n{body}"
        )
    return "\n\n".join(blocks) + "\n"


def export_vtt(cues: list[Cue]) -> str:
    cue_blocks = []
    for cue in cues:
        body = "\n".join(cue.lines)
        cue_blocks.append(
            f"{_timestamp(cue.start_s, vtt=True)} --> {_timestamp(cue.end_s, vtt=True)}\n{body}"
        )
    return "WEBVTT\n\n" + "\n\n".join(cue_blocks) + "\n"


def validate_cues(
    cues: list[Cue],
    *,
    audio_duration_s: float | None = None,
    min_words: int = MIN_WORDS_PER_CUE,
    max_words: int = MAX_WORDS_PER_CUE,
    max_chars: int = MAX_CHARS_PER_LINE,
    max_lines: int = MAX_LINES_PER_CUE,
    min_duration_s: float = MIN_CUE_DURATION_S,
) -> list[str]:
    """Return a list of rule violations; empty means the cue track is valid."""
    violations: list[str] = []
    previous_end = 0.0
    for cue in cues:
        word_count = len(cue.text.split())
        if word_count < min_words:
            violations.append(f"cue {cue.index}: {word_count} words < {min_words}")
        if word_count > max_words:
            violations.append(f"cue {cue.index}: {word_count} words > {max_words}")
        if len(cue.lines) > max_lines:
            violations.append(f"cue {cue.index}: {len(cue.lines)} lines > {max_lines}")
        for line in cue.lines:
            if len(line) > max_chars:
                violations.append(f"cue {cue.index}: line {len(line)} chars > {max_chars}")
        if cue.duration_s < min_duration_s - 1e-9:
            violations.append(
                f"cue {cue.index}: duration {cue.duration_s:.2f}s < {min_duration_s}s"
            )
        if cue.start_s < previous_end - 1e-9:
            violations.append(f"cue {cue.index}: overlaps previous cue")
        if cue.end_s < cue.start_s:
            violations.append(f"cue {cue.index}: end before start")
        if audio_duration_s is not None and cue.end_s > audio_duration_s + 1e-9:
            violations.append(f"cue {cue.index}: ends past audio end")
        previous_end = max(previous_end, cue.end_s)
    return violations
