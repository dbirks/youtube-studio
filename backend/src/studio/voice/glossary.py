"""Glossary: approved written text mapped to spoken/preprocessed text.

The pipeline keeps three textual layers (docs/media-pipeline.md): canonical
written script, spoken input (pronunciation overrides), and caption text linked
by token/span mapping. A ``Glossary`` holds the pronunciation overrides and
produces both the spoken text and the written-word -> spoken-word span map that
captions and alignment need.

Matching ignores case on the written form with word boundaries (scripts may
vary in case; a silent miss would be worse than a loose match). Entries may
span multiple written words (``KV cache`` -> ``K V cache``); the longest
written phrase wins at each position.

A glossary term may carry a trailing possessive or plural inflection that is
not part of the entry (``Qwen's``, ``Qwen’s``, ``Qwens``, ``Qwens'``):
the inflection is matched after the term and stays attached to the last
spoken token (``Qwen's`` -> ``Q WEN's``), so the spoken form keeps the
ending a listener hears. Matching stays whole-word: ``Qwenly`` or
``DeepSeeker`` do not match. The span map still ties the spoken tokens back
to the full written word (``Qwen's``).
"""

from __future__ import annotations

import bisect
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from studio.voice.textnorm import tokenize_with_positions


@dataclass(frozen=True)
class GlossaryEntry:
    written: str
    spoken: str
    note: str = ""
    #: Reviewed spellings the ASR recognisers commonly hear this term as.
    #: A difference matching one of these is a warning (the term was said,
    #: but the ASR prefers a different writing), never a silent pass. E.g.
    #: "Engram" heard as "n-gram" is warn because the two terms mean
    #: different things in our videos.
    heard_as: tuple[str, ...] = ()


@dataclass(frozen=True)
class WrittenSpan:
    """Where one written word's spoken form lives in the spoken token list.

    ``spoken_start``/``spoken_end`` index the spoken-token source positions -
    the space of ``studio.voice.textnorm.normalize``'s ``source_indices``,
    the aligner's token space - so spans and alignment never disagree about
    token indices even though normalization drops punctuation-only tokens and
    merges surface tokens (``P L E`` -> one canonical token). A written word
    whose spoken form is entirely dropped (a lone punctuation word, e.g.
    ``—``) gets a zero-width span: ``spoken_end == spoken_start`` at the
    insertion point where it would sit.
    """

    written_index: int
    written_surface: str
    spoken_start: int  # inclusive, spoken-token source index
    spoken_end: int  # exclusive
    matched_entry: str | None = None  # glossary written form, if this word was part of a match


@dataclass(frozen=True)
class SpokenExpansion:
    spoken_text: str
    #: Exactly one entry per written whitespace token (punctuation stays attached).
    #: ``spoken_start``/``spoken_end`` are spoken-token source indices (see
    #: :class:`WrittenSpan`), not raw whitespace-token positions; for
    #: multi-word glossary matches the spoken tokens are split as evenly as
    #: possible across the matched written words.
    spans: list[WrittenSpan]
    #: Written tokens that were part of a glossary match.
    matched_written_indices: frozenset[int]


_WORD_TOKEN_RE = re.compile(r"\S+")
#: Punctuation that may wrap a word without being part of the glossary match.
_WRAP = ".,;:!?\"'()[]{}…—–-"
#: Trailing possessive or plural inflections that may attach to a term:
#: ``'s``, ``’s``, ``s`` (plural), ``s'`` and ``s’``. The inflection is not
#: part of the term; it stays attached to the last spoken token.
_INFLECTION_RE = re.compile(r"(?:['\u2019]s|s['\u2019]?)$")


def _bare(word: str) -> str:
    return word.strip(_WRAP)


def _word_parts(word: str) -> tuple[str, str, str, str]:
    """Split a written word into (wrap prefix, base, inflection, wrap suffix).

    ``base`` is the matchable core with wrapping punctuation removed; the
    trailing possessive/plural inflection (``Qwen's``, ``Qwens``, ``Qwens'``)
    is detected on the raw word *before* wrapping stripping, so the
    apostrophe of ``Qwens'`` is not mistaken for wrapping punctuation. A
    bare plural ``s`` is only an inflection when the base does not end in
    ``s`` (``Boss`` is the term, not ``bos`` + ``s``; ``class`` stays
    ``class``); an apostrophed form always wins (``Boss's`` -> ``Boss`` +
    ``'s``). A lone ``'s`` is not an inflection (empty base).
    """
    prefix_len = len(word) - len(word.lstrip(_WRAP))
    suffix_len = len(word) - len(word.rstrip(_WRAP))
    prefix = word[:prefix_len]
    wrap_suffix = word[len(word) - suffix_len :] if suffix_len else ""
    core = word[prefix_len : len(word) - suffix_len]
    match = _INFLECTION_RE.search(core)
    if match and match.start() > 0:
        base = _bare(core[: match.start()])
        inflection = match.group(0)
        if base and ("'" in inflection or "\u2019" in inflection or not base.endswith("s")):
            trailing = _bare(core[match.end() :])
            return prefix, base, inflection, trailing + wrap_suffix
    return prefix, _bare(core), "", wrap_suffix


def canonical_token_coverage(text: str) -> list[tuple[int, int]]:
    """Spoken-token coverage of every raw whitespace token of ``text``.

    ``result[i]`` is a half-open ``(start, end)`` range of spoken-token source
    indices for the i-th ``\\S+`` token: the indices in the space of
    ``normalize``'s ``source_indices`` (the aligner's token space). A kept
    token covers exactly its own source index; a token normalization drops
    (punctuation-only, e.g. a lone ``—``) gets a zero-width range at the
    insertion point where it would sit, so callers can tell "said but silent"
    from a real spoken word.
    """
    kept = tokenize_with_positions(text)
    raw_to_kept = {position: index for index, (_token, position) in enumerate(kept)}
    kept_positions = [position for _token, position in kept]
    coverage: list[tuple[int, int]] = []
    for position in range(len(text.split())):
        kept_index = raw_to_kept.get(position)
        if kept_index is None:
            point = bisect.bisect_left(kept_positions, position)
            coverage.append((point, point))
        else:
            coverage.append((kept_index, kept_index + 1))
    return coverage


def _canonicalize_spans(spoken_text: str, spans: list[WrittenSpan]) -> list[WrittenSpan]:
    """Remap surface-indexed spans onto canonical-token indices.

    :meth:`Glossary.expand` builds spans while walking raw whitespace tokens,
    but the aligner indexes spoken tokens by the canonical list ``normalize``
    produces (punctuation-only tokens dropped, surface tokens merged). Both
    must agree or a written word references a spoken token the alignment never
    saw (observed live: span ``'up?' -> 225:226`` raised IndexError and failed
    the video). A written word with no canonical coverage (pure punctuation)
    keeps a zero-width span at its insertion point; projection gives it its
    neighbour's time instead of failing.
    """
    coverage = canonical_token_coverage(spoken_text)
    total = len(coverage)
    remapped: list[WrittenSpan] = []
    for span in spans:
        start = max(0, span.spoken_start)
        end = max(start, span.spoken_end)
        first: int | None = None
        last: int | None = None
        for position in range(start, min(end, total)):
            range_start, range_end = coverage[position]
            if range_end > range_start:
                first = range_start if first is None else min(first, range_start)
                last = range_end if last is None else max(last, range_end)
        if first is not None and last is not None:
            remapped.append(
                WrittenSpan(
                    span.written_index, span.written_surface, first, last, span.matched_entry
                )
            )
        else:
            point = coverage[min(start, total - 1)][0] if total else 0
            remapped.append(
                WrittenSpan(
                    span.written_index, span.written_surface, point, point, span.matched_entry
                )
            )
    return remapped


class Glossary:
    def __init__(self, entries: list[GlossaryEntry]) -> None:
        # Longest written phrase first so multi-word terms win over sub-phrases.
        self._entries = sorted(entries, key=lambda e: len(e.written.split()), reverse=True)
        self._by_written = {entry.written: entry for entry in entries}

    @classmethod
    def from_pairs(cls, pairs: list[tuple[str, str]]) -> Glossary:
        return cls([GlossaryEntry(written=w, spoken=s) for w, s in pairs])

    def entry_for_written(self, written: str) -> GlossaryEntry | None:
        """Exact (case-insensitive) lookup of an entry by written form."""
        key = written.strip().lower()
        for entry in self._entries:
            if entry.written.strip().lower() == key:
                return entry
        return None

    @property
    def entries(self) -> list[GlossaryEntry]:
        return list(self._entries)

    def __len__(self) -> int:
        return len(self._entries)

    def expand(self, written_text: str) -> SpokenExpansion:
        """Apply the glossary to written text; return spoken text and span map."""
        tokens = _WORD_TOKEN_RE.findall(written_text)
        spoken_parts: list[str] = []
        spans: list[WrittenSpan] = []
        matched: set[int] = set()
        index = 0
        while index < len(tokens):
            match_length = self._match_at(tokens, index)
            token = tokens[index]
            if match_length is None:
                spans.append(WrittenSpan(index, token, len(spoken_parts), len(spoken_parts) + 1))
                spoken_parts.append(token)  # keep punctuation for TTS
                index += 1
                continue
            entry = self._matched_entry(tokens, index, match_length)
            spoken_tokens = entry.spoken.split()
            # Keep the wrapping punctuation and the trailing inflection of
            # the matched written words around the spoken form (e.g.
            # "Qwen's." -> "Q WEN's.", "(FP8)" -> "(F P eight)").
            first_prefix = tokens[index][: len(tokens[index]) - len(tokens[index].lstrip(_WRAP))]
            _, _, inflection, trailing = _word_parts(tokens[index + match_length - 1])
            if spoken_tokens:
                if first_prefix:
                    spoken_tokens[0] = first_prefix + spoken_tokens[0]
                if inflection or trailing:
                    spoken_tokens[-1] += inflection + trailing
            start = len(spoken_parts)
            spoken_parts.extend(spoken_tokens)
            # Split the spoken tokens evenly across the matched written words.
            whole, remainder = divmod(len(spoken_tokens), match_length)
            cursor = start
            for offset in range(match_length):
                take = whole + (1 if offset < remainder else 0)
                spans.append(
                    WrittenSpan(
                        index + offset,
                        tokens[index + offset],
                        cursor,
                        cursor + take,
                        entry.written,
                    )
                )
                cursor += take
            matched.add(index)
            index += match_length
        spoken_text = " ".join(spoken_parts)
        return SpokenExpansion(
            spoken_text=spoken_text,
            spans=_canonicalize_spans(spoken_text, spans),
            matched_written_indices=frozenset(matched),
        )

    def _phrase_bases(self, tokens: list[str], index: int, length: int) -> list[str]:
        """Lowercased matchable bases of the written words at ``index``.

        The last word of the phrase may carry a trailing possessive or
        plural inflection (``Qwen's``, ``Qwens``, ``Qwens'``); the
        inflection is stripped for matching and stays attached to the spoken
        form (see :func:`_word_parts`).
        """
        bases: list[str] = []
        for offset in range(length):
            word = tokens[index + offset]
            if offset == length - 1:
                bases.append(_word_parts(word)[1].lower())
            else:
                bases.append(_bare(word).lower())
        return bases

    def _match_at(self, tokens: list[str], index: int) -> int | None:
        """Longest glossary phrase (in written words) starting at ``index``."""
        best: int | None = None
        for entry in self._entries:
            phrase = entry.written.split()
            length = len(phrase)
            if index + length > len(tokens):
                continue
            if best is not None and length <= best:
                continue
            window = self._phrase_bases(tokens, index, length)
            if window == [part.lower() for part in phrase]:
                best = length
        return best

    def _matched_entry(self, tokens: list[str], index: int, length: int) -> GlossaryEntry:
        phrase = " ".join(self._phrase_bases(tokens, index, length))
        for entry in self._entries:
            if " ".join(entry.written.split()).lower() == phrase:
                return entry
        raise KeyError(f"no glossary entry for phrase {phrase!r}")


def spoken_from_written(written_text: str, glossary: Glossary | None) -> str:
    """Convenience: spoken text for a written string, glossary applied if given."""
    if glossary is None:
        return written_text
    return glossary.expand(written_text).spoken_text


def glossary_with_overrides(base: Glossary, overrides: Mapping[str, str]) -> Glossary:
    """``base`` with the owner's *overrides* merged on top; an override wins.

    The accepted guidance glossary is written over the shipped one at every
    narration call: a term the owner gave a pronunciation for is spoken that
    way even when the default glossary has another entry for it. Written
    forms are compared case-insensitively without surrounding whitespace,
    the same way :meth:`Glossary.entry_for_written` matches.
    """
    if not overrides:
        return base
    overridden = {str(written).strip().lower() for written in overrides}
    entries = [entry for entry in base.entries if entry.written.strip().lower() not in overridden]
    entries.extend(
        GlossaryEntry(written=str(written), spoken=str(spoken))
        for written, spoken in overrides.items()
    )
    return Glossary(entries)


#: Default glossary shipped with the module (package data).
DEFAULT_GLOSSARY_FILENAME = "default_glossary.json"


def default_glossary_path() -> Path:
    return Path(__file__).resolve().parent / DEFAULT_GLOSSARY_FILENAME


def load_default_glossary(path: str | Path | None = None) -> Glossary:
    """Load the default glossary JSON (see ``default_glossary.json``).

    Schema: ``{"version": int, "updated": str, "entries": [{"written",
    "spoken", "note"?, "heard_as"?}, ...]}``. Unknown keys are ignored; a
    missing ``written``/``spoken`` is an error (a silent skip would produce
    unexpanded terms).
    """
    data = json.loads(Path(path or default_glossary_path()).read_text())
    entries: list[GlossaryEntry] = []
    for item in data.get("entries", []):
        written = item.get("written")
        spoken = item.get("spoken")
        if not written or not spoken:
            raise ValueError(f"glossary entry needs written and spoken: {item!r}")
        entries.append(
            GlossaryEntry(
                written=written,
                spoken=spoken,
                note=item.get("note", ""),
                heard_as=tuple(item.get("heard_as") or ()),
            )
        )
    return Glossary(entries)
