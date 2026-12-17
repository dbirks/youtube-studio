"""Locate a claimed quote in source text — by code, not by model opinion.

The app contract says a claim is ``sourced`` only if its quote was found in
the stored source text by code. :func:`find_quote` does exactly that: it
matches the quote against the text after normalising whitespace, quote marks,
dashes, ligatures and Unicode compatibility forms (NFKC), and returns a
locator (heading, line, optional page) only for a real match.

Anything else returns ``None``: paraphrases, changed numbers, a dropped "not",
reordered words, or a quote that simply is not there. Normalisation is
deliberately conservative — it removes typographic noise, never words, digits
or negations — so a quote that survives it really is in the source.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# Zero-width and format characters are removed entirely.
_ZERO_WIDTH = frozenset("\u200b\u200c\u200d\u2060\ufeff")
# Exotic spaces fold to ASCII space.
_SPACES = dict.fromkeys(map(ord, "\u00a0\u2007\u202f\u205f\u3000"), " ")
# Quote-mark variants fold to ASCII ' or ".
_QUOTES = {
    **dict.fromkeys(map(ord, "\u0060\u00b4\u2018\u2019\u201a\u201b\u02bb\u00ab"), "'"),
    **dict.fromkeys(map(ord, "\u201c\u201d\u201e\u201f\u301d\u301e\u301f\u00bb"), '"'),
}
# Dash and hyphen variants fold to ASCII "-".
_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\uff0d"), "-")
# Ligatures and letters NFKC does not decompose.
_LIGATURES = {
    ord("æ"): "ae",
    ord("Æ"): "AE",
    ord("œ"): "oe",
    ord("Œ"): "OE",
    ord("ß"): "ss",
    ord("Ĳ"): "IJ",
    ord("ĳ"): "ij",
    ord("ı"): "i",
}
_TABLE = {**_SPACES, **_QUOTES, **_DASHES, **_LIGATURES}


#: Superscript digits keep a marker: "10⁹" must never read as "109".
_SUPERSCRIPTS = {char: f"^{digit}" for digit, char in enumerate("⁰¹²³⁴⁵⁶⁷⁸⁹")}
#: Shorter quotes ("a", "29") match almost anything and prove nothing.
MIN_QUOTE_CHARS = 8
_NEGATIONS = re.compile(r"\b(?:not|no|never|without|cannot|nor|neither|hardly)\b|n't\b")


def _normalize_char(char: str) -> str:
    """Normalized form of one character (possibly empty); never splits words."""
    if char in _SUPERSCRIPTS:
        return _SUPERSCRIPTS[char]
    if char in _ZERO_WIDTH:
        return ""
    if char.isspace():
        return " "
    # NFKC first (fullwidth digits, compatibility forms), then split accents
    # off their base letter and drop them, then apply the explicit table.
    decomposed = unicodedata.normalize("NFD", unicodedata.normalize("NFKC", char))
    base = "".join(c for c in decomposed if not unicodedata.combining(c))
    return "".join(_TABLE.get(ord(c), c) for c in base)


def _normalize_with_map(text: str, skip: frozenset[int] = frozenset()) -> tuple[str, list[int]]:
    """Normalized text plus, per normalized character, its index in *text*."""
    chars: list[str] = []
    offsets: list[int] = []
    for index, char in enumerate(text):
        if index in skip:
            continue
        for normalized in _normalize_char(char).casefold():
            if normalized == " " and chars and chars[-1] == " ":
                continue  # collapse whitespace runs
            chars.append(normalized)
            offsets.append(index)
    return "".join(chars), offsets


def normalize(text: str) -> str:
    """Case-folded, whitespace-collapsed, typographically normalized text."""
    return _normalize_with_map(text)[0]


@dataclass(frozen=True)
class QuoteLocator:
    """Where and how a quote was found in the source text."""

    quote: str  # the exact source span that matched (original, un-normalized)
    line: int  # 1-based line number where the match starts
    heading: str | None  # nearest heading line at or above the match
    page: int | None  # 1-based page, when the text has \f page separators
    #: A negation stands just before the quote in the same sentence ("does not" + quote).
    #: The quote is real but may say the opposite of its source: never treat it as support.
    negation_before: bool = False


_LINE_BREAK_RE = re.compile(r"(?<=[A-Za-z])-([ \t]*\r?\n[ \t]*)(?=[A-Za-z])")


def _line_break_readings(text: str) -> list[frozenset[int]]:
    breaks = list(_LINE_BREAK_RE.finditer(text))
    if not breaks:
        return [frozenset()]
    joined = frozenset(i for m in breaks for i in range(m.start(), m.end()))
    hyphenated = frozenset(i for m in breaks for i in range(m.start(1), m.end(1)))
    return [frozenset(), joined, hyphenated]


def _find_whole(haystack: str, needle: str) -> int:
    """First match that does not cut a word or a number in half."""
    position = haystack.find(needle)
    while position >= 0:
        if _clean_start(haystack, position) and _clean_end(haystack, position + len(needle)):
            return position
        position = haystack.find(needle, position + 1)
    return -1


def _clean_start(text: str, start: int) -> bool:
    first = text[start]
    if start == 0 or not first.isalnum():
        return True
    previous = text[start - 1]
    if previous.isalnum() or previous == "^":
        return False
    if first.isdigit():
        earlier = text[start - 2] if start > 1 else " "
        if previous in ".,":  # 2|.5 or a bare .5
            return not (earlier.isdigit() or (previous == "." and earlier == " "))
        if previous == "-":  # a minus sign, not a range or a name
            return earlier.isalnum()
    return True


def _clean_end(text: str, end: int) -> bool:
    if end >= len(text) or not text[end - 1].isalnum():
        return True
    following = text[end]
    if following.isalnum() or following == "^":
        return False
    after = text[end + 1] if end + 1 < len(text) else " "
    return not (text[end - 1].isdigit() and following in ".," and after.isdigit())


_HEADING_RE = re.compile(r"^\s*(#{1,6})\s+(.*?)\s*#*\s*$")


def find_quote(text: str, quote: str) -> QuoteLocator | None:
    """Return a :class:`QuoteLocator` for *quote* in *text*, else ``None``.

    Matching is exact after normalization: every word, digit and negation in
    the quote must appear in the same order in the source. Paraphrases,
    changed numbers and dropped "not" therefore fail, as they should.
    """
    if not text or not quote or not quote.strip():
        return None
    needle = normalize(quote).strip()
    if sum(not char.isspace() for char in needle) < MIN_QUOTE_CHARS:
        return None
    # PDFs break words over lines: try the text as is, then "allo-\ncated" as
    # "allocated", then "per-\nlayer" as "per-layer".
    for skip in _line_break_readings(text):
        haystack, offsets = _normalize_with_map(text, skip)
        position = _find_whole(haystack, needle)
        if position >= 0:
            break
    else:
        return None
    before = re.split(r"[.!?;]\s", haystack[max(0, position - 60) : position])[-1]
    start = offsets[position]
    end = offsets[position + len(needle) - 1] + 1
    prefix = text[:start]
    return QuoteLocator(
        quote=text[start:end],
        line=prefix.count("\n") + 1,
        heading=_nearest_heading(text, start),
        page=prefix.count("\f") + 1 if "\f" in text else None,
        negation_before=bool(_NEGATIONS.search(" ".join(before.split()[-4:]))),
    )


def _nearest_heading(text: str, start: int) -> str | None:
    """Nearest ``#``-style heading line at or above position *start*."""
    pos = start
    while pos > 0:
        line_start = text.rfind("\n", 0, pos) + 1
        line_end = text.find("\n", line_start)
        line = text[line_start : line_end if line_end >= 0 else len(text)]
        match = _HEADING_RE.match(line)
        if match:
            return f"{'#' * len(match.group(1))} {match.group(2)}"
        pos = line_start - 1
    return None
