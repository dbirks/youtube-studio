"""Explicit normalization for comparing spoken text with ASR transcripts.

Design rule (from docs/media-pipeline.md): a normalization rule must never hide
a real substitution. Every rule below is an equivalence of *pronunciation*, is
listed here, and is covered by tests that assert near-miss substitutions still
differ ("cat"/"dog", "2.5"/"3.5", "P L E"/"P L A", "to"/"two", ...).

Rules, in application order:

1. Casefold; strip wrapping punctuation; punctuation-only tokens are dropped.
2. Expand a curated list of English contractions (``don't`` -> ``do not``).
   Contractions are pronunciation-preserving; ``its``/``it's`` are not confused
   because only apostrophe forms expand. Ambiguous forms (``ain't``) are not.
3. Tokenize numbers (``2.5``, ``262,144``) and alphanumeric terms (``3n``,
   ``FP8``) as single tokens; thousands separators are removed.
4. English number words are parsed to canonical numerals (``two point five`` ->
   ``2.5``, ``two hundred sixty-two thousand ...`` -> ``262144``). The parse is
   grammatical, so lists stay lists (``two, three and four`` is never 9).
   Hyphenated number
   compounds (``twenty-six``) feed the same parser.
5. A digit token followed by a scale word folds into the same numeral as the
   spelled-out parse: ``384 million`` -> ``384000000`` == ``three hundred
   eighty-four million``; ``1.5 billion`` -> ``1500000000``. ``and`` continues
   the number exactly as the number-word grammar does (``2 thousand and 5`` ->
   ``2005`` == ``two thousand and five``). A different scale word is a different
   number, so ``384 million`` vs ``384 thousand`` still differs.
6. Hyphenated words concatenate (``n-gram`` -> ``ngram``, ``per-layer`` ->
   ``perlayer``); the join spans possessives too (``En-gram's`` -> ``engram's``
   == ``Engram's``). Hyphenated number compounds (``eighty-four``) still feed
   the number-word parser.
7. Runs of two or more single letters concatenate (``P L E`` -> ``ple``,
   ``K V`` -> ``kv``). A lone single letter stays alone (``I`` -> ``i``).
8. A numeric token adjacent to a *spelled-out* letter token merges:
   ``3`` + ``n`` -> ``3n`` (number + single letter), ``fp`` + ``8`` -> ``fp8``
   (letter run produced by rule 7 + number). Ordinary words never merge with
   numbers (``uses 2.5`` stays two tokens). Merging only glues adjacent tokens
   pronounced together; substituting any of them changes the merged result,
   so no real substitution is hidden.
9. A tiny explicit alias table joins known spelled-out variants that
   normalization cannot see (``per layer`` -> ``perlayer``). Aliases are data,
   reviewed, and never broad equivalence classes.
10. A small, explicit British/American spelling table (``neighbour`` ->
    ``neighbor``, ``centre`` -> ``center``, ``modelling`` -> ``modeling``,
    ``grey`` -> ``gray``) normalizes spelling variants to one form; plural and
    other inflected forms follow their singular entry. The table is data,
    listed in ``_SPELLING_VARIANTS``; words not in the table are never touched,
    so ``collar`` never becomes ``color``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

#: Punctuation that may wrap a word without being part of it.
_WRAP = ".,;:!?\"'()[]{}…—–-"
#: Word tokens: letter-led, internal digits and apostrophes, hyphenated parts.
#: Apostrophes may sit inside hyphenated parts too, so ``En-gram's`` matches
#: (it used to be dropped entirely, which silently emptied the expected text).
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'’]*(?:-[A-Za-z0-9'’]+)*")
#: Alphanumeric terms starting with a digit: 3n, fp8, 4d.
_ALNUM_RE = re.compile(r"\d+[A-Za-z][A-Za-z0-9]*")
#: Pure numbers with optional decimal point and thousands separators.
_NUM_RE = re.compile(r"\d+(?:[.,]\d+)*")

_ONES = {
    "zero": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
    "eleven": "11",
    "twelve": "12",
    "thirteen": "13",
    "fourteen": "14",
    "fifteen": "15",
    "sixteen": "16",
    "seventeen": "17",
    "eighteen": "18",
    "nineteen": "19",
}
_TENS = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}
_SCALES = {
    "hundred": 100,
    "thousand": 1_000,
    "million": 1_000_000,
    "billion": 1_000_000_000,
    "trillion": 1_000_000_000_000,
}

#: Contraction -> expansion. Pronunciation-preserving only; None = do not touch.
_CONTRACTIONS: dict[str, list[str] | None] = {
    "ain't": None,  # ambiguous; deliberately NOT expanded
    "y'all": None,
    "aren't": ["are", "not"],
    "can't": ["can", "not"],
    "couldn't": ["could", "not"],
    "didn't": ["did", "not"],
    "doesn't": ["does", "not"],
    "don't": ["do", "not"],
    "hadn't": ["had", "not"],
    "hasn't": ["has", "not"],
    "haven't": ["have", "not"],
    "he'd": ["he", "would"],
    "he'll": ["he", "will"],
    "he's": ["he", "is"],
    "how's": ["how", "is"],
    "i'd": ["i", "would"],
    "i'll": ["i", "will"],
    "i'm": ["i", "am"],
    "i've": ["i", "have"],
    "isn't": ["is", "not"],
    "it's": ["it", "is"],
    "let's": ["let", "us"],
    "might've": ["might", "have"],
    "mustn't": ["must", "not"],
    "she'd": ["she", "would"],
    "she'll": ["she", "will"],
    "she's": ["she", "is"],
    "shouldn't": ["should", "not"],
    "that's": ["that", "is"],
    "there's": ["there", "is"],
    "they're": ["they", "are"],
    "they've": ["they", "have"],
    "this's": ["this", "is"],
    "we'd": ["we", "would"],
    "we'll": ["we", "will"],
    "we're": ["we", "are"],
    "we've": ["we", "have"],
    "weren't": ["were", "not"],
    "what's": ["what", "is"],
    "when's": ["when", "is"],
    "where's": ["where", "is"],
    "who's": ["who", "is"],
    "why's": ["why", "is"],
    "won't": ["will", "not"],
    "wouldn't": ["would", "not"],
    "you're": ["you", "are"],
    "you've": ["you", "have"],
    "cannot": ["can", "not"],
}

#: Explicit multi-token aliases: joined canonical tokens -> single canonical.
#: Keep tiny and reviewed; each entry must be a pronunciation equivalence.
_ALIASES = {
    "per layer": "perlayer",
    "n gram": "ngram",
    "soft max": "softmax",
}

#: British -> American spelling variants (the single place this is defined).
#: Each entry is a pronunciation-preserving spelling equivalence; families:
#: -our/-or, -ise/-ize, -yse/-yze, -re/-er (centre/center), -ll-/-l-
#: (modelling/modeling), grey/gray, plus a few common -ence/-ense and
#: cheque/programme pairs. Plurals/inflections are derived from the singular
#: by ``_apply_spelling_variant``; words not listed here are never touched.
_SPELLING_VARIANTS: dict[str, str] = {
    # -ise/-ize and -yse/-yze
    "analyse": "analyze",
    "apologise": "apologize",
    "catalyse": "catalyze",
    "characterise": "characterize",
    "emphasise": "emphasize",
    "normalise": "normalize",
    "optimise": "optimize",
    "paralyse": "paralyze",
    "prioritise": "prioritize",
    "realise": "realize",
    "recognise": "recognize",
    "summarise": "summarize",
    "synthesise": "synthesize",
    "utilise": "utilize",
    "visualise": "visualize",
    # -our/-or
    "armour": "armor",
    "behaviour": "behavior",
    "colour": "color",
    "endeavour": "endeavor",
    "favour": "favor",
    "harbour": "harbor",
    "honour": "honor",
    "labour": "labor",
    "neighbour": "neighbor",
    "odour": "odor",
    "rumour": "rumor",
    "vapour": "vapor",
    # -re/-er
    "calibre": "caliber",
    "centre": "center",
    "fibre": "fiber",
    "meagre": "meager",
    "metre": "meter",
    "theatre": "theater",
    # -ll-/-l-
    "cancelled": "canceled",
    "counselling": "counseling",
    "enrolment": "enrollment",
    "fulfil": "fulfill",
    "fuelled": "fueled",
    "instalment": "installment",
    "labelled": "labeled",
    "levelled": "leveled",
    "marvellous": "marvelous",
    "modelling": "modeling",
    "signalled": "signaled",
    "travelling": "traveling",
    # grey/gray and other common pairs
    "cheque": "check",
    "defence": "defense",
    "grey": "gray",
    "licence": "license",
    "offence": "offense",
    "pretence": "pretense",
    "programme": "program",
}


@dataclass(frozen=True)
class CanonicalToken:
    """One comparable unit, possibly built from several surface tokens."""

    canonical: str
    surfaces: tuple[str, ...]
    source_indices: tuple[int, ...]


def tokenize(text: str) -> list[str]:
    """Surface word tokens; punctuation-only tokens are dropped."""
    return [token for token, _position in tokenize_with_positions(text)]


def tokenize_with_positions(text: str) -> list[tuple[str, int]]:
    """Surface word tokens with their position in the raw whitespace token list.

    Same kept-token rule as :func:`tokenize`, but each kept token also carries
    its index in the ``\\S+`` token list of ``text`` (punctuation-only tokens
    are still dropped). Span builders use this to map written words (which are
    raw whitespace tokens) onto canonical tokens, whose ``source_indices`` are
    positions in the *kept* token list (see ``studio.voice.glossary``).
    """
    tokens: list[tuple[str, int]] = []
    for position, match in enumerate(re.finditer(r"\S+", text)):
        token = match.group(0)
        bare = token.strip(_WRAP)
        if bare and (
            _ALNUM_RE.fullmatch(bare) or _NUM_RE.fullmatch(bare) or _WORD_RE.fullmatch(bare)
        ):
            tokens.append((token, position))
    return tokens


def _canonical_number(token: str) -> str:
    """``262,144`` -> ``262144``; ``2.5`` -> ``2.5``; strip trailing separators."""
    cleaned = token.replace(",", "")
    while cleaned.endswith("."):
        cleaned = cleaned[:-1]
    return cleaned


def _is_number_word(word: str) -> bool:
    return word in _ONES or word in _TENS or word in _SCALES


def _apply_spelling_variant(word: str) -> str:
    """Map one British/American spelling variant to the listed American form.

    Inflected forms (plurals, third person) follow their singular entry:
    ``neighbours`` -> ``neighbors``. Anything not listed is returned as-is, so
    the table can only join listed spellings, never invent equivalences.
    """
    if word in _SPELLING_VARIANTS:
        return _SPELLING_VARIANTS[word]
    if word.endswith("s") and not word.endswith("ss"):
        stem = word[:-1]
        if stem in _SPELLING_VARIANTS:
            return _SPELLING_VARIANTS[stem] + "s"
    return word


def parse_number_words(
    words: list[str], breaks: list[bool] | None = None
) -> tuple[str | None, int]:
    """Parse one leading English number. Returns (numeral, consumed).

    Follows number grammar, so a list is never added up: "two three and four" is
    three numbers, not nine. ``and`` joins only after hundred or a larger scale, and
    ``point`` only before digits. ``breaks[i]`` says punctuation follows word ``i``;
    it ends the number except after a scale word ("thousand, one hundred").
    Returns ``(None, 0)`` when the first word is not a number word.
    """
    lowered = [word.lower() for word in words]
    if not lowered or not _is_number_word(lowered[0]):
        return None, 0

    def broken(position: int) -> bool:
        return bool(breaks and breaks[position])

    def is_digit(position: int) -> bool:
        return position < len(lowered) and len(_ONES.get(lowered[position], "xx")) == 1

    total = 0
    group = 0
    last_scale: int | None = None
    previous = "start"  # start | unit | tens | hundred | scale
    index = 0
    while index < len(lowered):
        if index > 0 and broken(index - 1) and previous != "scale":
            break
        word = lowered[index]
        if word == "and":
            following = lowered[index + 1] if index + 1 < len(lowered) else ""
            joins = following in _ONES or following in _TENS
            if previous in ("hundred", "scale") and joins and not broken(index):
                index += 1
                word = following
            else:
                break
        if word in _ONES:
            value = int(_ONES[word])
            if previous == "unit" or (previous == "tens" and not 1 <= value <= 9):
                break
            group += value
            previous = "unit"
        elif word in _TENS:
            if previous in ("unit", "tens"):
                break
            group += _TENS[word]
            previous = "tens"
        elif word == "hundred":
            if previous not in ("start", "unit", "tens") or group >= 100:
                break
            group = (group or 1) * 100
            previous = "hundred"
        elif word in _SCALES:
            scale = _SCALES[word]
            if previous == "scale" or (last_scale is not None and scale >= last_scale):
                break
            total += (group or 1) * scale
            group = 0
            last_scale = scale
            previous = "scale"
        else:
            break
        index += 1
    numeral = str(total + group)
    if (
        index < len(lowered)
        and lowered[index] == "point"
        and is_digit(index + 1)
        and not broken(index - 1)
        and not broken(index)
    ):
        index += 1
        digits = ""
        while is_digit(index) and not (digits and broken(index - 1)):
            digits += _ONES[lowered[index]]
            index += 1
        numeral = f"{numeral}.{digits}"
    return numeral, index


def _is_number_like(value: str) -> bool:
    return bool(value) and all(char.isdigit() or char == "." for char in value)


def _is_letter_like(value: str) -> bool:
    return bool(value) and value.isalpha()


# Intermediate piece: (canonical, surfaces, source indices).
_Piece = tuple[str, tuple[str, ...], tuple[int, ...]]


def _stage_tokens(text: str) -> list[_Piece]:
    """Per-token canonicalization: contractions, numbers, hyphens."""
    pieces: list[_Piece] = []
    for index, token in enumerate(tokenize(text)):
        lowered = token.lower()
        bare = lowered.strip(_WRAP)
        if not bare:
            continue
        if _ALNUM_RE.fullmatch(bare):
            pieces.append((bare, (token,), (index,)))
            continue
        if _NUM_RE.fullmatch(bare):
            pieces.append((_canonical_number(bare), (token,), (index,)))
            continue
        if not _WORD_RE.fullmatch(bare):
            continue
        if bare in _CONTRACTIONS:
            expansion = _CONTRACTIONS[bare]
            if expansion is None:
                pieces.append((bare, (token,), (index,)))
            else:
                pieces.extend((part, (token,), (index,)) for part in expansion)
            continue
        if "-" in bare:
            parts = [part for part in bare.split("-") if part]
            if parts and all(_is_number_word(part) or part in _ONES for part in parts):
                # Hyphenated number compound: emit the word parts so the
                # number-word stage can parse "sixty-two" as "sixty two".
                pieces.extend((part, (token,), (index,)) for part in parts)
                continue
            pieces.append((bare.replace("-", ""), (token,), (index,)))
            continue
        pieces.append((_apply_spelling_variant(bare), (token,), (index,)))
    return pieces


def _stage_number_words(pieces: list[_Piece]) -> list[_Piece]:
    """Collapse runs of number words into canonical numerals."""
    merged: list[_Piece] = []
    cursor = 0
    while cursor < len(pieces):
        rest = pieces[cursor:]
        breaks = [
            position + 1 < len(rest)
            and rest[position + 1][2] != piece[2]
            and piece[1][-1][-1] in ",.;:!?)"
            for position, piece in enumerate(rest)
        ]
        numeral, consumed = parse_number_words([piece[0] for piece in rest], breaks)
        if consumed > 0 and numeral is not None:
            chunk = pieces[cursor : cursor + consumed]
            surfaces = tuple(dict.fromkeys(surface for piece in chunk for surface in piece[1]))
            sources = tuple(sorted({source for piece in chunk for source in piece[2]}))
            merged.append((numeral, surfaces, sources))
            cursor += consumed
        else:
            merged.append(pieces[cursor])
            cursor += 1
    return merged


#: Scale words and the numerals they canonicalise to (the number-word stage
#: turns a bare ``million`` into ``1000000`` before the digit-scale fold runs).
_SCALE_VALUES = {100, 1_000, 1_000_000, 1_000_000_000, 1_000_000_000_000}


def _scale_of(value: str) -> int | None:
    """Scale factor of a piece: a scale word or a numeral equal to one."""
    if value in _SCALES:
        return _SCALES[value]
    if _is_number_like(value):
        try:
            decimal_value = Decimal(value)
        except InvalidOperation:
            return None
        if decimal_value == decimal_value.to_integral_value():
            integer = int(decimal_value)
            return integer if integer in _SCALE_VALUES else None
    return None


def _stage_digit_scales(pieces: list[_Piece]) -> list[_Piece]:
    """Fold a digit token followed by a scale into one numeral.

    ``384 million`` becomes ``384000000``, the same canonical the spelled-out
    ``three hundred eighty-four million`` parses to; ``1.5 billion`` becomes
    ``1500000000``. The number-word stage runs first, so a bare scale word has
    already become its numeral (``1000000``) and is recognised as a scale too.
    ``and`` continues the number exactly as the number-word grammar does
    (``2 thousand and 5`` -> ``2005``), and a following scale multiplies the
    ``and`` part (``2 million and 300 thousand`` -> ``2300000``). Substituting
    the scale or any digit changes the result, so no real difference is hidden.
    """
    merged: list[_Piece] = []
    index = 0
    while index < len(pieces):
        value, surfaces, sources = pieces[index]
        scale = _scale_of(pieces[index + 1][0]) if index + 1 < len(pieces) else None
        if not (_is_number_like(value) and scale is not None):
            merged.append(pieces[index])
            index += 1
            continue
        try:
            total = Decimal(value) * scale
        except InvalidOperation:
            merged.append(pieces[index])
            index += 1
            continue
        chunk_surfaces = list(surfaces) + list(pieces[index + 1][1])
        chunk_sources = list(sources) + list(pieces[index + 1][2])
        index += 2
        # Continue the number the way the word grammar does: "and 5",
        # "5 hundred", or a bare digit after a scale ("2 thousand 5").
        while index < len(pieces):
            optional_and = pieces[index][0] == "and"
            candidate = index + 1 if optional_and else index
            if candidate >= len(pieces) or not _is_number_like(pieces[candidate][0]):
                break
            try:
                part = Decimal(pieces[candidate][0])
            except InvalidOperation:
                break
            taken = pieces[index : candidate + 1]
            index = candidate + 1
            while index < len(pieces) and (part_scale := _scale_of(pieces[index][0])) is not None:
                part *= part_scale
                taken.append(pieces[index])
                index += 1
            total += part
            for piece in taken:
                chunk_surfaces.extend(piece[1])
                chunk_sources.extend(piece[2])
        if total == total.to_integral_value():
            canonical = str(total.quantize(Decimal(1)))
        else:
            canonical = str(total.normalize())
        merged.append(
            (canonical, tuple(dict.fromkeys(chunk_surfaces)), tuple(sorted(set(chunk_sources))))
        )
    return merged


def _stage_merges(pieces: list[_Piece]) -> list[_Piece]:
    """Letter-run concatenation and digit/letter adjacency merges."""
    merged: list[_Piece] = []
    run_values: set[str] = set()  # values produced by letter-run concatenation
    index = 0
    while index < len(pieces):
        value, surfaces, sources = pieces[index]
        lookahead = index + 1
        if len(value) == 1 and value.isalpha():
            # Letter run: two or more adjacent single letters are one term.
            run = [value]
            run_surfaces = list(surfaces)
            run_sources = list(sources)
            while lookahead < len(pieces):
                nxt = pieces[lookahead][0]
                if len(nxt) == 1 and nxt.isalpha():
                    run.append(nxt)
                    run_surfaces.extend(pieces[lookahead][1])
                    run_sources.extend(pieces[lookahead][2])
                    lookahead += 1
                else:
                    break
            if len(run) >= 2:
                value = "".join(run)
                surfaces = tuple(run_surfaces)
                sources = tuple(run_sources)
                run_values.add(value)
        # digit/letter adjacency merges (3 + n -> 3n ; fp + 8 -> fp8)
        combined = value
        combined_surfaces = list(surfaces)
        combined_sources = list(sources)
        while lookahead < len(pieces):
            nxt_value = pieces[lookahead][0]
            spelled_out_letters = _is_letter_like(nxt_value) and (
                len(nxt_value) == 1 or nxt_value in run_values
            )
            adjacent = (_is_number_like(combined) and spelled_out_letters) or (
                _is_letter_like(combined)
                and (combined in run_values or len(combined) == 1)
                and _is_number_like(nxt_value)
            )
            if not adjacent:
                break
            combined += nxt_value
            combined_surfaces.extend(pieces[lookahead][1])
            combined_sources.extend(pieces[lookahead][2])
            lookahead += 1
        merged.append((combined, tuple(combined_surfaces), tuple(combined_sources)))
        index = lookahead
    return merged


def _stage_aliases(pieces: list[_Piece]) -> list[_Piece]:
    """Apply the explicit alias table (3-token spans first, then 2-token)."""
    for span in (3, 2):
        changed = True
        while changed:
            changed = False
            result: list[_Piece] = []
            index = 0
            while index < len(pieces):
                if index + span <= len(pieces):
                    joined = " ".join(piece[0] for piece in pieces[index : index + span])
                    if joined in _ALIASES:
                        chunk = pieces[index : index + span]
                        result.append(
                            (
                                _ALIASES[joined],
                                tuple(surface for piece in chunk for surface in piece[1]),
                                tuple(sorted({source for piece in chunk for source in piece[2]})),
                            )
                        )
                        index += span
                        changed = True
                        continue
                result.append(pieces[index])
                index += 1
            pieces = result
    return pieces


def normalize(text: str) -> list[CanonicalToken]:
    """Normalize text to comparable canonical tokens with source provenance."""
    pieces = _stage_tokens(text)
    pieces = _stage_number_words(pieces)
    pieces = _stage_digit_scales(pieces)
    pieces = _stage_merges(pieces)
    pieces = _stage_aliases(pieces)
    return [CanonicalToken(canonical, surfaces, sources) for canonical, surfaces, sources in pieces]


def canonical_text(text: str) -> str:
    """Debug helper: canonical tokens joined by spaces."""
    return " ".join(token.canonical for token in normalize(text))
