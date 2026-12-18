"""Second opinion: when the word check finds differences, re-check them.

For each differing region of the narration (the region around the difference,
plus ``MARGIN_S`` of context), the audio is cut out and transcribed with a
*different* recogniser than the one that flagged the difference. Per
difference:

- ``confirmed``  - both recognisers hear something other than the script;
- ``recogniser`` - the second recogniser hears exactly the script's words
  (the first one misheard);
- ``unclear``    - no comparison was possible (no word times to locate the
  region, empty second transcript, second-model error).

Overall status:

- ``fail`` - any confirmed difference, or any fatal difference (a missing or
  added ``not``/``no``/``never``, or a different number) that the second
  recogniser did NOT rescue by hearing exactly the script's words;
- ``warn`` - differences remain but none fail (all ``recogniser``/``unclear``,
  or differences explained by a reviewed ``heard_as`` spelling, or a
  recogniser spelling: both recognisers hear the same sound spelled
  differently in an unstressed ending, e.g. scalar/scaler);
- ``pass`` - the word check found no differences at all.

A reviewed ``heard_as`` spelling (see the glossary) can never produce ``pass``:
the difference still shows up, downgraded to a warning. A glossary term heard
as one reviewed spelling can split into several differences (the spoken
``Q WEN's`` heard as ``QN`` is a substitution plus an omitted token); every
difference strictly inside the term's expected span is explained by the same
reviewed spelling.
"""

from __future__ import annotations

import asyncio
import tempfile
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

from studio.voice import audio
from studio.voice.align import align
from studio.voice.asr import ANALYSIS_RATE, AsrWord
from studio.voice.client import InferenceClient
from studio.voice.glossary import Glossary
from studio.voice.textnorm import normalize
from studio.voice.verify import (
    ReviewedMatch,
    VerificationReport,
    WordDiff,
    is_fatal,
    is_recogniser_spelling,
    reviewed_match,
)

CONFIRMED = "confirmed"
RECOGNISER = "recogniser"
UNCLEAR = "unclear"

STATUS_PASS = "pass"
STATUS_WARN = "warn"
STATUS_FAIL = "fail"

#: Seconds of audio kept around each differing region.
MARGIN_S = 1.0
#: Expected tokens of context on each side of a difference when locating it.
CONTEXT_TOKENS = 2

#: The two recognisers on the endpoint; the second opinion uses the other one.
_MODEL_PAIRS = {
    "qwen3-asr-1-7b": "nemotron-3-5-asr-0-6b",
    "nemotron-3-5-asr-0-6b": "qwen3-asr-1-7b",
}


def other_recogniser(first_model: str) -> str:
    """The recogniser to use as the second opinion for ``first_model``."""
    counterpart = _MODEL_PAIRS.get(first_model)
    if counterpart is None:
        raise ValueError(f"no configured second-opinion model for {first_model!r}")
    return counterpart


@dataclass
class ResolvedDifference:
    diff: WordDiff
    status: str  # confirmed | recogniser | unclear
    fatal: bool
    #: Reviewed heard_as spelling this difference matches, if any.
    reviewed_heard_as: str | None
    region_s: tuple[float, float] | None
    second_text: str | None
    #: Both recognisers hear the same sound spelled differently in an
    #: unstressed ending (a recogniser spelling, not a wrong word).
    recogniser_spelling: bool = False
    note: str = ""

    def describe(self) -> str:
        tags = [self.status]
        if self.fatal:
            tags.append("fatal")
        if self.reviewed_heard_as:
            tags.append(f"heard_as {self.reviewed_heard_as!r}")
        if self.recogniser_spelling:
            tags.append("recogniser spelling")
        return f"{' '.join(tags)}: {self.diff.describe()}"


@dataclass
class SecondOpinion:
    status: str  # pass | warn | fail
    second_model: str = ""
    differences: list[ResolvedDifference] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "second_model": self.second_model,
            "differences": [
                {
                    "status": d.status,
                    "fatal": d.fatal,
                    "reviewed_heard_as": d.reviewed_heard_as,
                    "recogniser_spelling": d.recogniser_spelling,
                    "region_s": [round(x, 3) for x in d.region_s] if d.region_s else None,
                    "second_text": d.second_text,
                    "note": d.note,
                    "difference": d.diff.describe(),
                }
                for d in self.differences
            ],
        }


def _status_for(differences: list[ResolvedDifference]) -> str:
    if not differences:
        return STATUS_PASS
    for resolved in differences:
        if resolved.fatal:
            # Fatal unless the second recogniser heard exactly the script's
            # words. A reviewed heard_as list cannot rescue a fatal difference.
            if resolved.status != RECOGNISER:
                return STATUS_FAIL
            continue
        if resolved.status == CONFIRMED and resolved.reviewed_heard_as is None:
            # A recogniser spelling (both recognisers hear the same sound
            # spelled differently) is a warning, not a wrong word.
            if not resolved.recogniser_spelling:
                return STATUS_FAIL
        # Reviewed heard_as and recogniser-spelling differences are warnings,
        # never a silent pass.
    return STATUS_WARN


def _canonical_keys(text: str) -> list[str]:
    return [token.canonical for token in normalize(text)]


def _expected_window(diff: WordDiff, expected_count: int) -> tuple[int, int] | None:
    """Expected-token window [i0, i1) to re-check for this difference.

    Differences with an expected position get a window around it. Added-word
    differences (no expected position) are located later from the timing
    alignment; without one they stay ``unclear``.
    """
    if diff.expected_index is None:
        return None
    i0 = max(0, diff.expected_index - CONTEXT_TOKENS)
    i1 = min(expected_count, diff.expected_index + 1 + CONTEXT_TOKENS)
    return (i0, i1)


def _region_for(
    window: tuple[int, int] | None,
    alignment_words: list,
    diff: WordDiff,
) -> tuple[float, float] | None:
    """Absolute-time region for a difference, from the timing alignment."""
    if window is not None and window[0] < len(alignment_words):
        starts = [word.start_s for word in alignment_words[window[0] : window[1]]]
        ends = [word.end_s for word in alignment_words[window[0] : window[1]]]
        if starts and ends:
            return (min(starts) - MARGIN_S, max(ends) + MARGIN_S)
    return None


async def _transcribe_clip(
    client: InferenceClient,
    pcm,
    sample_rate: int,
    start_s: float,
    end_s: float,
    second_model: str,
    tmp_dir: Path,
) -> str | None:
    clip_path = tmp_dir / "region.wav"
    first = max(0, int(start_s * sample_rate))
    last = min(len(pcm), int(end_s * sample_rate))
    if last <= first:
        return None
    await asyncio.to_thread(audio.write_wav, clip_path, pcm[first:last], sample_rate)
    try:
        raw = await client.transcriptions(
            model=second_model,
            file_path=str(clip_path),
            response_format="json",
        )
    except Exception:  # a failed second opinion must not crash the check
        return None
    if not isinstance(raw, dict):
        return None
    return str(raw.get("text", ""))


def _contains_sequence(haystack: list[str], needles: list[str]) -> bool:
    """True when ``needles`` appears as a contiguous run in ``haystack``."""
    if not needles or len(needles) > len(haystack):
        return False
    matcher = SequenceMatcher(None, needles, haystack, autojunk=False)
    return any(
        tag == "equal" and (i2 - i1) == len(needles)
        for tag, i1, i2, _j1, _j2 in matcher.get_opcodes()
    )


async def resolve_differences(
    client: InferenceClient,
    joined_path: str | Path,
    expected_spoken: str,
    report: VerificationReport,
    *,
    first_model: str,
    second_model: str | None = None,
    timing_words: list[AsrWord] | None = None,
    glossary: Glossary | None = None,
) -> SecondOpinion:
    """Re-check every difference in ``report`` with a different recogniser.

    ``expected_spoken`` is the text verify() compared against (already
    glossary-expanded). ``timing_words`` are word times from the word-times
    recogniser on the same joined audio; without them the region of each
    difference cannot be located and it stays ``unclear``.

    With a ``glossary``, differences explained by a reviewed ``heard_as``
    spelling are marked (differences inside one term's expected span are all
    marked, since the word check splits a multi-token term), and substitutions
    both recognisers hear as an unstressed-ending spelling variant of the
    script's word (``is_recogniser_spelling``) are downgraded to warnings.
    """
    second_model = second_model or other_recogniser(first_model)
    diffs = report.omitted + report.added + report.substituted
    if not diffs:
        return SecondOpinion(status=STATUS_PASS, second_model=second_model)

    expected_keys = _canonical_keys(expected_spoken)
    alignment_words = []
    if timing_words:
        alignment_words = align(
            expected_spoken, timing_words, duration_s=timing_words[-1].end_s
        ).words

    resolved: list[ResolvedDifference] = []
    matches: list[ReviewedMatch | None] = []  # per diff, aligned with resolved
    pcm: object | None = None
    with tempfile.TemporaryDirectory(prefix="studio-second-") as tmp:
        tmp_dir = Path(tmp)
        if diffs and timing_words:
            pcm = await asyncio.to_thread(audio.decode_pcm, joined_path, ANALYSIS_RATE)
        for diff in diffs:
            fatal = is_fatal(diff)
            match = reviewed_match(diff, glossary, expected_keys)
            reviewed = match.spelling if match is not None else None
            window = _expected_window(diff, len(expected_keys))
            region = _region_for(window, alignment_words, diff)
            note = ""
            second_text: str | None = None
            spelling_agreed = False
            if not timing_words:
                status = UNCLEAR
                note = "no word times to locate the region"
            elif region is None:
                status = UNCLEAR
                note = "difference could not be located in the timing alignment"
            elif region[1] <= region[0]:
                status = UNCLEAR
                note = "empty region"
            else:
                assert pcm is not None
                second_text = await _transcribe_clip(
                    client, pcm, ANALYSIS_RATE, region[0], region[1], second_model, tmp_dir
                )
                if second_text is None:
                    status = UNCLEAR
                    note = "second recogniser failed or returned no text"
                elif not second_text.strip():
                    status = UNCLEAR
                    note = "second recogniser returned an empty transcript"
                else:
                    heard_keys = _canonical_keys(second_text)
                    if window is None:
                        status = UNCLEAR
                        note = "no expected window to compare against"
                    elif _contains_sequence(heard_keys, expected_keys[window[0] : window[1]]):
                        status = RECOGNISER
                    else:
                        status = CONFIRMED
                        # Both recognisers agreeing on the same heard word:
                        # an unstressed-ending spelling variant of the
                        # script's word is a recogniser spelling, not wrong.
                        spelling_agreed = (
                            diff.asr_canonical is not None
                            and diff.asr_canonical in heard_keys
                            and is_recogniser_spelling(diff, glossary)
                        )
                        if spelling_agreed:
                            note = (
                                "both recognisers hear the same sound, "
                                "differently spelled unstressed ending"
                            )
            resolved.append(
                ResolvedDifference(
                    diff=diff,
                    status=status,
                    fatal=fatal,
                    reviewed_heard_as=reviewed,
                    recogniser_spelling=spelling_agreed,
                    region_s=region,
                    second_text=second_text,
                    note=note,
                )
            )
            matches.append(match)
    # A multi-token glossary term heard as one reviewed spelling produces
    # more than one difference (spoken "Q WEN's" heard as "QN" is a
    # substitution plus an omitted token). Differences strictly inside a
    # matched term's expected span are parts of the same term and are
    # explained by the same spelling. Fatal differences are never grouped.
    spans = [
        (match.expected_span, match.spelling)
        for match in matches
        if match is not None and match.expected_span is not None
    ]
    for resolved_diff in resolved:
        if resolved_diff.fatal or resolved_diff.reviewed_heard_as is not None:
            continue
        expected_index = resolved_diff.diff.expected_index
        if expected_index is None:
            continue
        for (start, end), spelling in spans:
            if start < expected_index < end:
                resolved_diff.reviewed_heard_as = spelling
                detail = f"part of the reviewed term heard as {spelling!r}"
                resolved_diff.note = (
                    f"{resolved_diff.note}; {detail}" if resolved_diff.note else detail
                )
                break
    return SecondOpinion(
        status=_status_for(resolved), second_model=second_model, differences=resolved
    )
