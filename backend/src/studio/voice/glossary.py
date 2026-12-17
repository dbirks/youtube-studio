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
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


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
    """Where one written word's spoken form lives in the spoken token list."""

    written_index: int
    written_surface: str
    spoken_start: int  # inclusive, index into spoken whitespace tokens
    spoken_end: int  # exclusive
    matched_entry: str | None = None  # glossary written form, if this word was part of a match


@dataclass(frozen=True)
class SpokenExpansion:
    spoken_text: str
    #: Exactly one entry per written whitespace token (punctuation stays attached).
    #: ``spoken_start``/``spoken_end`` are the spoken token indices covering the
    #: written word; for multi-word glossary matches the spoken tokens are split
    #: as evenly as possible across the matched written words.
    spans: list[WrittenSpan]
    #: Written tokens that were part of a glossary match.
    matched_written_indices: frozenset[int]


_WORD_TOKEN_RE = re.compile(r"\S+")
#: Punctuation that may wrap a word without being part of the glossary match.
_WRAP = ".,;:!?\"'()[]{}…—–-"


def _bare(word: str) -> str:
    return word.strip(_WRAP)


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
            # Re-attach trailing punctuation of the last matched written word
            # (e.g. "FP8." -> "F P eight.") so the spoken text keeps its stops.
            last_written = tokens[index + match_length - 1]
            trailing = last_written[len(_bare(last_written)) :]
            if trailing and spoken_tokens:
                spoken_tokens[-1] += trailing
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
        return SpokenExpansion(
            spoken_text=" ".join(spoken_parts),
            spans=spans,
            matched_written_indices=frozenset(matched),
        )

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
            window = [_bare(tokens[index + offset]).lower() for offset in range(length)]
            if window == [part.lower() for part in phrase]:
                best = length
        return best

    def _matched_entry(self, tokens: list[str], index: int, length: int) -> GlossaryEntry:
        phrase = " ".join(_bare(tokens[index + offset]).lower() for offset in range(length))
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
