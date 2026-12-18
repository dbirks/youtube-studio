"""Compare expected spoken text against an ASR transcript after explicit
normalization (see textnorm.py for the rules and their safety properties).

The comparison uses difflib.SequenceMatcher over canonical tokens:

- ``equal`` blocks are matches;
- ``delete`` blocks are words present in the expected text but missing from the
  transcript (omitted);
- ``insert`` blocks are words in the transcript that the expected text lacks
  (added);
- ``replace`` blocks are substituted words: the overlapping prefix is paired
  positionally into substitutions, and any surplus on the longer side is
  reported as omitted/added so nothing silently disappears.

Normalization never maps two different pronunciations to one token, so a real
substitution cannot be hidden by it (tests assert the near-miss cases).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from studio.voice.glossary import Glossary
from studio.voice.textnorm import CanonicalToken, normalize

#: Words whose missing/added presence changes meaning and must never slip
#: through: a dropped or added negation (or a different number) is a failure
#: unless the second-opinion recogniser hears exactly the script's words.
NEGATIONS = frozenset({"not", "no", "never"})
_NUMBER_CANONICAL_RE = re.compile(r"\d+(?:\.\d+)?")


def _is_number(canonical: str | None) -> bool:
    return bool(canonical) and bool(_NUMBER_CANONICAL_RE.fullmatch(canonical))


def is_fatal(diff: WordDiff) -> bool:
    """True for the differences that are failures by rule, not by review.

    - an omitted or added negation (``not``/``no``/``never``);
    - a substituted negation (the meaning flipped);
    - a substitution between two different numbers.
    """
    if diff.kind in ("omitted", "added"):
        return (diff.expected_canonical or diff.asr_canonical) in NEGATIONS
    expected = diff.expected_canonical
    heard = diff.asr_canonical
    if expected in NEGATIONS or heard in NEGATIONS:
        return True
    return _is_number(expected) and _is_number(heard) and expected != heard


def _strip_possessive_plural(canonical: str) -> str:
    """Strip a trailing possessive or plural from a canonical form.

    ``qwen's`` -> ``qwen``, ``qns`` -> ``qn``. Only trailing inflections are
    removed, and ``ss`` is never stripped (``class`` stays ``class``). The
    term is the same word inflected, so inflected forms compare equal to the
    base form when matching reviewed glossary spellings.
    """
    stripped = canonical
    while stripped.endswith("'s") or stripped.endswith("\u2019s"):
        stripped = stripped[:-2]
    if len(stripped) > 1 and stripped.endswith("s") and not stripped.endswith("ss"):
        stripped = stripped[:-1]
    return stripped


def _canonical_forms(surface: str) -> list[str]:
    return [token.canonical for token in normalize(surface)]


@dataclass(frozen=True)
class ReviewedMatch:
    """A difference explained by a reviewed ``heard_as`` spelling.

    ``expected_span`` is the ``[start, end)`` range of expected tokens the
    glossary term covers when the term spans several tokens (e.g. the spoken
    form ``Q WEN``); ``None`` otherwise. Differences strictly inside a span
    are parts of the same term and are explained by the same spelling (the
    word check splits a multi-token term into a substitution plus surplus
    omitted/added tokens).
    """

    spelling: str
    expected_span: tuple[int, int] | None = None


def reviewed_match(
    diff: WordDiff,
    glossary: Glossary | None,
    expected_tokens: list[str] | None = None,
) -> ReviewedMatch | None:
    """Return the reviewed ``heard_as`` spelling matching this difference.

    Matches when the difference's expected word canonicalises to a glossary
    entry's written or spoken form, and what the ASR heard is one of that
    entry's ``heard_as`` spellings (compared canonically). Possessive and
    plural inflections are stripped on both sides, so ``Qwen's`` matches
    ``Q WEN`` and ``QN``/``QN's``/``QNs`` all match the reviewed ``QN``.
    Multi-token spoken forms (``Q WEN``) are matched as a span of the
    expected tokens starting at the difference's position; pass
    ``expected_tokens`` (the canonical keys of the expected text) to enable
    that, and read ``expected_span`` from the result.

    Such differences are warnings, never silent passes.
    """
    if glossary is None or diff.expected_canonical is None or diff.asr_canonical is None:
        return None
    heard = _strip_possessive_plural(diff.asr_canonical)
    for entry in glossary.entries:
        if not entry.heard_as:
            continue
        reviewed = next(
            (
                candidate
                for candidate in entry.heard_as
                if _strip_possessive_plural(" ".join(_canonical_forms(candidate))) == heard
            ),
            None,
        )
        if reviewed is None:
            continue
        expected = _strip_possessive_plural(diff.expected_canonical)
        for surface in (entry.written, entry.spoken):
            form = _canonical_forms(surface)
            if not form:
                continue
            if len(form) == 1:
                if expected == form[0]:
                    return ReviewedMatch(reviewed)
            elif expected_tokens is not None and diff.expected_index is not None:
                # The term spans several expected tokens (a spoken form);
                # match the span starting at the difference's position. The
                # last token may carry a possessive/plural inflection.
                start = diff.expected_index
                end = start + len(form)
                if end <= len(expected_tokens):
                    span = expected_tokens[start:end]
                    if [_strip_possessive_plural(token) for token in span] == form:
                        return ReviewedMatch(reviewed, (start, end))
    return None


def reviewed_heard_as(
    diff: WordDiff,
    glossary: Glossary | None,
    expected_tokens: list[str] | None = None,
) -> str | None:
    """The reviewed ``heard_as`` spelling matching this difference, if any.

    See :func:`reviewed_match` for the matching rules; pass
    ``expected_tokens`` to match multi-token spoken forms as spans.
    """
    match = reviewed_match(diff, glossary, expected_tokens)
    return match.spelling if match is not None else None


#: Pairs of unstressed word-final endings whose vowel difference is a
#: recogniser spelling of the same sound, not a different word
#: (scalar/scaler, -ant/-ent, -ance/-ence, -able/-ible). Each ending must be
#: the complete tail of both words, starting at the one differing letter.
#: Deliberately narrow: see :func:`is_recogniser_spelling`.
_UNSTRESSED_ENDING_PAIRS: tuple[tuple[str, str], ...] = (
    ("ar", "er"),  # scalar / scaler
    ("ar", "or"),
    ("er", "or"),
    ("ant", "ent"),
    ("ance", "ence"),
    ("able", "ible"),  # scalable / scalible
)

_VOWEL_LETTERS = frozenset("aeiou")


def _glossary_name_forms(glossary: Glossary) -> set[str]:
    """Canonical forms of every glossary term (written, spoken, heard_as)."""
    forms: set[str] = set()
    for entry in glossary.entries:
        for surface in (entry.written, entry.spoken, *entry.heard_as):
            for canonical in _canonical_forms(surface):
                forms.add(canonical)
                forms.add(_strip_possessive_plural(canonical))
    return forms


def is_recogniser_spelling(diff: WordDiff, glossary: Glossary | None = None) -> bool:
    """True when a substitution differs only in the spelling of one sound.

    When both recognisers hear the same non-script word whose spelling
    differs from the script's word only in one vowel of an unstressed
    ending, the difference is a recogniser spelling (scalar/scaler sound
    alike), not a wrong word, and may be downgraded to a warning.

    Deliberately narrow and explicit. Requirements: a substitution; both
    words at least 5 letters; equal length differing in exactly one letter;
    that letter a vowel; and the two words' tails from that letter one of
    the endings in ``_UNSTRESSED_ENDING_PAIRS`` (so the ending must be
    word-final). Numbers, negations, and glossary terms are never
    recogniser spellings; omitted/added words never are either (a dropped
    ``not`` is never a spelling variant).
    """
    if diff.kind != "substituted":
        return False
    expected = diff.expected_canonical
    heard = diff.asr_canonical
    if expected is None or heard is None:
        return False
    if len(expected) < 5 or len(heard) < 5:
        return False
    if _is_number(expected) or _is_number(heard):
        return False
    if expected in NEGATIONS or heard in NEGATIONS:
        return False
    if glossary is not None:
        names = _glossary_name_forms(glossary)
        if expected in names or heard in names:
            return False
    if len(expected) != len(heard):
        return False
    differing = [
        index
        for index, (left, right) in enumerate(zip(expected, heard, strict=True))
        if left != right
    ]
    if len(differing) != 1:
        return False
    index = differing[0]
    if expected[index] not in _VOWEL_LETTERS or heard[index] not in _VOWEL_LETTERS:
        return False
    for left, right in _UNSTRESSED_ENDING_PAIRS:
        if {expected[index:], heard[index:]} == {left, right}:
            return True
    return False


@dataclass(frozen=True)
class WordDiff:
    """One discrepancy. Indexes are positions in the normalized token lists."""

    kind: str  # "omitted" | "added" | "substituted"
    expected_surface: str | None
    expected_canonical: str | None
    expected_index: int | None
    asr_surface: str | None
    asr_canonical: str | None
    asr_index: int | None

    def describe(self) -> str:
        expected = self.expected_surface or "-"
        actual = self.asr_surface or "-"
        return (
            f"{self.kind}: expected {expected!r} ({self.expected_index}), "
            f"heard {actual!r} ({self.asr_index})"
        )


@dataclass
class VerificationReport:
    ok: bool
    expected_tokens: int
    asr_tokens: int
    matched_tokens: int
    omitted: list[WordDiff] = field(default_factory=list)
    added: list[WordDiff] = field(default_factory=list)
    substituted: list[WordDiff] = field(default_factory=list)

    @property
    def match_ratio(self) -> float:
        total = max(self.expected_tokens, 1)
        return self.matched_tokens / total

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "expected_tokens": self.expected_tokens,
            "asr_tokens": self.asr_tokens,
            "matched_tokens": self.matched_tokens,
            "match_ratio": round(self.match_ratio, 4),
            "omitted": [d.describe() for d in self.omitted],
            "added": [d.describe() for d in self.added],
            "substituted": [d.describe() for d in self.substituted],
        }


def _same_letters(expected: list[str], heard: list[str]) -> bool:
    """True when both sides are the same characters with different word breaks.

    "a K V" and "a KV" sound the same. A break between two digits does change the
    meaning ("two, five" is not 25), so those are never treated as equal.
    """
    if "".join(expected) != "".join(heard):
        return False
    return not any(
        left[-1].isdigit() and right[0].isdigit()
        for side in (expected, heard)
        for left, right in zip(side, side[1:], strict=False)
    )


def _token_surface(token: CanonicalToken | None) -> str | None:
    if token is None:
        return None
    return " ".join(token.surfaces)


def _diff(
    kind: str,
    expected: tuple[CanonicalToken, int] | None,
    asr: tuple[CanonicalToken, int] | None,
) -> WordDiff:
    return WordDiff(
        kind=kind,
        expected_surface=_token_surface(expected[0] if expected else None),
        expected_canonical=expected[0].canonical if expected else None,
        expected_index=expected[1] if expected else None,
        asr_surface=_token_surface(asr[0] if asr else None),
        asr_canonical=asr[0].canonical if asr else None,
        asr_index=asr[1] if asr else None,
    )


def verify(
    expected_spoken: str,
    asr_text: str,
    *,
    glossary: Glossary | None = None,
) -> VerificationReport:
    """Verify ASR text against expected spoken text.

    ``expected_spoken`` is the glossary-expanded text that was sent to TTS (or
    the reconciled actual speech for recorded narration). When ``glossary`` is
    given, ``expected_spoken`` may instead be written text and is expanded here.
    """
    if glossary is not None:
        expected_spoken = glossary.expand(expected_spoken).spoken_text
    expected_tokens = normalize(expected_spoken)
    asr_tokens = normalize(asr_text)
    expected_keys = [token.canonical for token in expected_tokens]
    asr_keys = [token.canonical for token in asr_tokens]

    matcher = SequenceMatcher(None, expected_keys, asr_keys, autojunk=False)
    report = VerificationReport(
        ok=False,
        expected_tokens=len(expected_tokens),
        asr_tokens=len(asr_tokens),
        matched_tokens=0,
    )
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            report.matched_tokens += i2 - i1
            continue
        if tag == "delete":
            for offset in range(i1, i2):
                report.omitted.append(_diff("omitted", (expected_tokens[offset], offset), None))
            continue
        if tag == "insert":
            for offset in range(j1, j2):
                report.added.append(_diff("added", None, (asr_tokens[offset], offset)))
            continue
        if _same_letters(expected_keys[i1:i2], asr_keys[j1:j2]):
            report.matched_tokens += i2 - i1
            continue
        # replace: pair the overlapping prefix, report surplus as omitted/added
        pairs = min(i2 - i1, j2 - j1)
        for k in range(pairs):
            report.substituted.append(
                _diff(
                    "substituted", (expected_tokens[i1 + k], i1 + k), (asr_tokens[j1 + k], j1 + k)
                )
            )
        for k in range(pairs, i2 - i1):
            report.omitted.append(_diff("omitted", (expected_tokens[i1 + k], i1 + k), None))
        for k in range(pairs, j2 - j1):
            report.added.append(_diff("added", None, (asr_tokens[j1 + k], j1 + k)))
    report.ok = not (report.omitted or report.added or report.substituted)
    return report
