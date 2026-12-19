"""Do the words on the screen belong to what is being said?

The renderer reports every word it drew in each sampled frame, so nobody has to read them from a
picture: a model that sees images overlooked a wrong name in a small card, a text model given the
words finds it at once.
"""

from __future__ import annotations

import asyncio
import math
import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, NamedTuple

from pydantic import BaseModel, Field

from studio.director.config import RuntimeModels, run_with_doubled_budget
from studio.production.creative.schemas import Usage
from studio.production.creative.scripting.calls import run_struct_agent

#: Words fainter than this are on their way in or out.
MIN_ALPHA = 0.35

SCREEN_WORDS_PROMPT = (
    "A short video is spoken and shown at the same time. For each sentence you get what is said "
    "and the words that stand on the screen during it. Objects without words are not in the list.\n"
    "Stories like this use examples: a name, a phrase, a case. Find only this one fault: the voice "
    "has moved on to a NEW example, and the screen gives that new example the name or the answer "
    "of an OLDER one. The viewer then believes that the two belong together, which is untrue.\n"
    "An example stays in use until the voice names another one: a sentence without an example of "
    "its own goes on with the last one, and its words may stay on the screen. Two examples side "
    "by side because the voice compares them are fine. So are general words, marks, counters, "
    "addresses, numbers, question marks, the order of the pieces, and everything that is missing. "
    "Most scenes do not have the fault; then return an empty list.\n"
    "For each fault give the sentence number, spoken_example (the example the voice is at), "
    "shown_example (the older one the screen gives as its name or answer) and why in one short "
    "sentence."
)


class WrongWords(BaseModel):
    sentence: int
    spoken_example: str = ""
    shown_example: str = ""
    why: str = ""


class WrongWordsOut(BaseModel):
    wrong: list[WrongWords] = Field(default_factory=list)


def _frame_words(frame: dict[str, Any]) -> str:
    """The words in the order the scene made them: at an angle, positions do not read in order.

    The tiles of one line of words (``groupId``) are read as that line.
    """
    texts: list[str] = []
    last_group = None
    for item in frame.get("items") or []:
        text = " ".join(str(item.get("text") or "").split())
        if item.get("kind") == "caption" or not text or float(item.get("alpha", 1)) < MIN_ALPHA:
            continue
        group = item.get("groupId")
        if group is not None and group == last_group:
            texts[-1] += f" {text}"
        else:
            texts.append(text)
        last_group = group
    return " | ".join(texts)


def words_on_screen(report: dict[str, Any], sentences: list[dict[str, Any]]) -> list[list[str]]:
    """For every sentence (``at_ms`` = its middle) what its sampled frames say, each text once."""
    shown: list[list[str]] = [[] for _ in sentences]
    if not sentences:
        return shown
    for frame in sorted(report.get("problem_frames") or [], key=lambda f: float(f["t_ms"])):
        at = float(frame["t_ms"])
        nearest = min(range(len(sentences)), key=lambda i: abs(float(sentences[i]["at_ms"]) - at))
        words = _frame_words(frame)
        if words and words not in shown[nearest]:
            shown[nearest].append(words)
    return shown


def _quoted_phrases(sentences: list[str]) -> list[str]:
    """Phrases put in quotation marks by the narration (not apostrophes in words)."""
    text = " ".join(sentences)
    pattern = re.compile(
        r"""\"([^\"]+)\"|“([^”]+)”|(?<![A-Za-z0-9])'([^']+)'(?![A-Za-z0-9])|‘([^’]+)’"""
    )
    phrases: list[str] = []
    for match in pattern.finditer(text):
        phrase = next((group for group in match.groups() if group is not None), "")
        if phrase and phrase not in phrases:
            phrases.append(phrase)
    return phrases


def _norm_words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+(?:'[a-z0-9]+)?", re.sub(r"[’‘]", "'", text.casefold()))


def spoken_words_not_shown(report: dict[str, Any], sentences: list[dict[str, Any]]) -> list[str]:
    """One plain line for every phrase quoted by the voice that is not on screen while it is said.

    That the words are somewhere in the scene is not enough: a name that appears one sentence late
    leaves the viewer with blank blocks while the voice speaks about it.
    """
    if not report.get("problem_frames"):
        return []
    facts: list[str] = []
    for sentence, shown in zip(sentences, words_on_screen(report, sentences), strict=True):
        on_screen = set(_norm_words(" ".join(shown)))
        for phrase in _quoted_phrases([str(sentence["text"])]):
            words = _norm_words(phrase)
            if words and sum(word in on_screen for word in words) * 2 < len(words):
                facts.append(
                    f'Sentence {sentence["line_id"]}: the speaker says "{phrase}", but these '
                    "words are not on screen during this sentence. Write them on the things they "
                    "belong to."
                )
    return facts


LANGUAGE_PROMPT = (
    "These lines of words stand on the screen of a short explainer video. Some are example "
    "sentences the viewer is meant to read. Name only the lines that a native speaker would call "
    "broken: words in an order no one would write, or a sentence that stops in the middle of a "
    "thought. A line that is only a piece of a sentence is broken too: two or three words cut "
    "out of it, or a verb with nothing after it ('scalar recovers'). A short name label is not "
    "broken ('Engram', 'PLE', 'row 42'). Names, labels, short phrases, numbers and questions "
    "are fine, and so is a sentence that is plain or odd but correct. Most lines are fine; "
    "then return an empty list. For each broken line give the line exactly as written and one "
    "short corrected line that keeps the same key words."
)


class BrokenLine(BaseModel):
    line: str
    better: str = ""


class BrokenLinesOut(BaseModel):
    broken: list[BrokenLine] = Field(default_factory=list)


def screen_lines(report: dict[str, Any]) -> list[str]:
    """Every distinct text of two words or more on the screen, lines of words read as one.

    Two-word lines are included because a clause fragment is often that short
    ("scalar recovers"): the language check decides whether a short line is a
    broken piece of a sentence or a fine name label.
    """
    seen: list[str] = []
    for frame in report.get("problem_frames") or []:
        for text in _frame_words(frame).split(" | "):
            text = " ".join(text.replace(" ,", ",").replace(" .", ".").split())
            if len(text.split()) >= 2 and text not in seen:
                seen.append(text)
    # A line that builds up word by word is read whole, not each of its beginnings.
    return [text for text in seen if not any(o != text and o.startswith(text) for o in seen)]


async def run_language_check(
    report: dict[str, Any], *, models_cfg: RuntimeModels, model: str
) -> tuple[list[str], list[Usage]]:
    """One plain line for every example sentence on screen that is not correct language."""
    lines = screen_lines(report)
    if not lines:
        return [], []

    async def once(budget: int) -> tuple[BrokenLinesOut, Usage]:
        return await run_struct_agent(
            system_prompt=LANGUAGE_PROMPT,
            user_prompt="\n".join(f"- {line}" for line in lines),
            schema=BrokenLinesOut,
            models_cfg=models_cfg,
            model_name=model,
            step="screen_language",
            effort="none",
            max_tokens=budget,
            retries=1,
        )

    # Reasoning can leak past effort="none" on the endpoint (seen live 2026-12-18);
    # a starved answer is retried once with double the budget, not failed.
    out, usage = await run_with_doubled_budget(once, budget=800)
    known = {line.casefold() for line in lines}
    return [
        f'"{item.line}" on screen is not correct language. Write it as a real sentence, '
        f'for example "{item.better}".'
        for item in out.broken  # type: ignore[attr-defined]
        if item.line.casefold().strip() in known
    ], [usage]


async def run_screen_words_check(
    report: dict[str, Any],
    sentences: list[dict[str, Any]],
    *,
    models_cfg: RuntimeModels,
    model: str,
) -> tuple[list[str], list[Usage]]:
    """One plain line for every sentence whose words on screen belong to something else.

    Measured on 14 real scenes, three times each: five with the fault were caught 12 of 15 times,
    nine without it were flagged 6 of 27 times. So a line may ask for a correction or become a
    warning; it never rejects a scene. Asked twice at the same moment, a call takes a second.
    """
    shown = words_on_screen(report, sentences)
    if not any(shown):
        return [], []
    prompt = "\n".join(
        f"{i}. Said: {sentence['text']}\n   On screen: {'; then: '.join(words) or '(no words)'}"
        for i, (sentence, words) in enumerate(zip(sentences, shown, strict=True), start=1)
    )

    async def ask() -> tuple[BaseModel, Usage]:
        async def once(budget: int) -> tuple[BaseModel, Usage]:
            return await run_struct_agent(
                system_prompt=SCREEN_WORDS_PROMPT,
                user_prompt=prompt,
                schema=WrongWordsOut,
                models_cfg=models_cfg,
                model_name=model,
                step="screen_words",
                effort="none",
                max_tokens=budget,
                retries=1,
            )

        # The 1500-token budget died once on live reasoning (2026-12-18, Docker app):
        # retry once with double the budget before giving the check up.
        return await run_with_doubled_budget(once, budget=1500)

    found: dict[int, WrongWords] = {}
    usages: list[Usage] = []
    for out, usage in await asyncio.gather(ask(), ask()):
        assert isinstance(out, WrongWordsOut)
        usages.append(usage)
        for item in out.wrong:
            if 1 <= item.sentence <= len(sentences) and shown[item.sentence - 1]:
                found.setdefault(item.sentence, item)
    lines = [
        f'While the speaker says "{sentences[number - 1]["text"]}", the screen says '
        f'"{item.shown_example}": {item.why}'
        for number, item in sorted(found.items())
    ]
    return lines, usages


# ---------------------------------------------------------------------------
# Numbers on screen
#
# Every number the renderer drew (cards, labels, counters) must be a number the
# video states - in the narration of this video or in a cited claim - or a value
# the scene itself marks as illustrative: a hash (0x7F3A), a toy index ("row
# 42"), a live counter ("17 of 28 cells read"), or a numeric literal the scene
# code computes (grid sizes, constants). The round-2 v4 video showed cards
# reading "18,165,452 rows" and "144,201 rows" while the script says "about
# three hundred and eighty-four million rows": numbers in no script line and no
# cited claim. This check is deterministic - the scene source and the renderer's
# layout report are the whole evidence; no model is asked.
# ---------------------------------------------------------------------------

_SCALAR_SUFFIXES = {"k": 1e3, "m": 1e6, "b": 1e9, "t": 1e12}

#: Singular nouns whose following number is a position in the picture, not a
#: quantity of the world: "row 42", "cell 14", "layer 3".
_INDEX_NOUNS = frozenset(
    {
        "row",
        "col",
        "column",
        "cell",
        "layer",
        "entry",
        "slot",
        "item",
        "step",
        "index",
        "position",
        "token",
    }
)

_ONES = {
    "zero": 0.0,
    "one": 1.0,
    "two": 2.0,
    "three": 3.0,
    "four": 4.0,
    "five": 5.0,
    "six": 6.0,
    "seven": 7.0,
    "eight": 8.0,
    "nine": 9.0,
    "ten": 10.0,
    "eleven": 11.0,
    "twelve": 12.0,
    "thirteen": 13.0,
    "fourteen": 14.0,
    "fifteen": 15.0,
    "sixteen": 16.0,
    "seventeen": 17.0,
    "eighteen": 18.0,
    "nineteen": 19.0,
}
_TENS = {
    "twenty": 20.0,
    "thirty": 30.0,
    "forty": 40.0,
    "fifty": 50.0,
    "sixty": 60.0,
    "seventy": 70.0,
    "eighty": 80.0,
    "ninety": 90.0,
}
_SCALES = {
    "hundred": 1e2,
    "thousand": 1e3,
    "million": 1e6,
    "billion": 1e9,
    "trillion": 1e12,
}
_FILLERS = {"and", "a", "an"}

_EDGE_PUNCT = " \t\n\r.,;:!?()[]{}\"'`#*…\u2014\u2013|/\\"
_HEX_TOKEN_RE = re.compile(r"^0[xX][0-9a-fA-F]+$")
_DIGIT_TOKEN_RE = re.compile(r"^\d[\d,]*(?:\.\d+)?[kKmMbBtT]?$")
_WORD_PARTS_RE = re.compile(r"[-\u2019']+")


class ScreenNumber(NamedTuple):
    """One number found in text: its surface form, its value, and what marks
    it as an illustrative value (a toy index label, a live counter)."""

    raw: str
    value: float
    kind: str  # "digits" | "hex" | "words"
    index: bool
    counter: bool


def _token_core(token: str) -> str:
    return token.strip(_EDGE_PUNCT)


def _digit_value(core: str) -> float | None:
    """The value of a digit token: separators dropped, an attached k/M/B/T
    suffix read as a scalar multiplier ("384M" -> 384_000_000)."""
    suffix = core[-1].lower()
    multiplier = _SCALAR_SUFFIXES.get(suffix, 1.0)
    digits = core[:-1] if suffix in _SCALAR_SUFFIXES else core
    if not re.fullmatch(r"\d[\d,]*(?:\.\d+)?", digits):
        return None
    return float(digits.replace(",", "")) * multiplier


def _words_to_number(words: list[str]) -> float | None:
    """The value of a run of English number words ("three hundred and
    eighty-four million" -> 384_000_000), or None when it is not one."""
    total = 0.0
    current = 0.0
    seen = False
    for word in words:
        for part in _WORD_PARTS_RE.split(word.casefold()):
            if not part:
                continue
            if part in _FILLERS:
                if not seen and total == 0.0 and current == 0.0:
                    current = 1.0  # "a hundred"
                continue
            if part in _ONES:
                current += _ONES[part]
            elif part in _TENS:
                current += _TENS[part]
            elif part == "hundred":
                current = (current or 1.0) * 100
            elif part in _SCALES:
                total += (current or 1.0) * _SCALES[part]
                current = 0.0
            else:
                return None
            seen = True
    value = total + current
    return value if seen else None


def parse_screen_numbers(text: str) -> list[ScreenNumber]:
    """Every number in *text*: digit runs with separators and attached
    multipliers, hex hashes, spoken forms ("ten million"), and the marks that
    say a number is illustrative (an index label, a live counter). Words with
    digits inside them ("Qwen4", "1080x1920", "h264") are names, not numbers,
    and are skipped."""
    numbers: list[ScreenNumber] = []
    cores = [core for token in text.split() if (core := _token_core(token))]
    run: list[str] = []

    def flush() -> None:
        if run:
            value = _words_to_number(run)
            if value is not None:
                numbers.append(ScreenNumber(" ".join(run), value, "words", False, False))
            run.clear()

    skip_next = False
    for position, core in enumerate(cores):
        if skip_next:
            skip_next = False
            continue
        if _HEX_TOKEN_RE.match(core):
            flush()
            numbers.append(ScreenNumber(core, float(int(core[2:], 16)), "hex", False, False))
            continue
        if _DIGIT_TOKEN_RE.match(core):
            flush()
            value = _digit_value(core)
            if value is None:
                continue
            index_mark = position > 0 and cores[position - 1].casefold() in _INDEX_NOUNS
            counter = False
            if position + 1 < len(cores):
                following = cores[position + 1].casefold()
                if following in _SCALES:
                    value *= _SCALES[following]
                    skip_next = True
                elif following == "of":
                    counter = True
            numbers.append(ScreenNumber(core, value, "digits", index_mark, counter))
            continue
        parts = [part for part in _WORD_PARTS_RE.split(core) if part]
        if (
            parts
            and all(part.isalpha() for part in parts)
            and all(
                part.casefold() in _ONES
                or part.casefold() in _TENS
                or part.casefold() in _SCALES
                or part.casefold() in _FILLERS
                for part in parts
            )
        ):
            run.append(core)
            continue
        flush()
    flush()
    return numbers


_TS_LITERAL_RE = re.compile(
    r"0[xX][0-9a-fA-F_]+|(?:\d[\d_]*(?:\.\d[\d_]*)?)(?:[eE][+-]?\d+)?|\.\d[\d_]*"
)


def _literal_value(raw: str) -> float:
    cleaned = raw.replace("_", "")
    try:
        if cleaned[:2].lower() == "0x":
            return float(int(cleaned[2:], 16))
        return float(cleaned)
    except ValueError:
        return 0.0


class _SceneFrame(NamedTuple):
    """One lexical frame of the scene-source scan: code (with its brace depth
    inside a template interpolation), a template literal, a quote (the quote
    character rides in the kind), or a line/block comment."""

    kind: str
    depth: int


def scene_literal_values(scene_ts: str) -> set[float]:
    """Numeric literals the scene code computes: hashes, grid sizes, toy
    indices, constants. Values inside string literals are label text, not
    computed scene values, and are skipped: a fabricated number written into a
    label is exactly what this check must catch. Comments are skipped too."""
    values: set[float] = set()
    frames: list[_SceneFrame] = [_SceneFrame("code", 0)]
    i, n = 0, len(scene_ts)
    while i < n:
        frame = frames[-1]
        ch = scene_ts[i]
        nxt = scene_ts[i + 1] if i + 1 < n else ""
        if frame.kind == "line_comment":
            if ch == "\n":
                frames.pop()
            i += 1
            continue
        if frame.kind == "block_comment":
            if ch == "*" and nxt == "/":
                frames.pop()
                i += 1
            else:
                i += 1
            continue
        if frame.kind.startswith("quote"):
            if ch == "\\":
                i += 2
                continue
            if ch == frame.kind[5:]:
                frames.pop()
            i += 1
            continue
        if frame.kind == "template":
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                frames.pop()
            elif ch == "$" and nxt == "{":
                frames.append(_SceneFrame("code", 0))
                i += 2
                continue
            i += 1
            continue
        if ch == "/" and nxt == "/":
            frames.append(_SceneFrame("line_comment", 0))
            i += 2
            continue
        if ch == "/" and nxt == "*":
            frames.append(_SceneFrame("block_comment", 0))
            i += 2
            continue
        if ch in "\"'":
            frames.append(_SceneFrame(f"quote{ch}", 0))
            i += 1
            continue
        if ch == "`":
            frames.append(_SceneFrame("template", 0))
            i += 1
            continue
        if ch == "{":
            frames[-1] = _SceneFrame("code", frame.depth + 1)
            i += 1
            continue
        if ch == "}":
            if frame.depth == 0 and len(frames) > 1 and frames[-2].kind == "template":
                frames.pop()
            elif frame.depth > 0:
                frames[-1] = _SceneFrame("code", frame.depth - 1)
            i += 1
            continue
        if ch.isdigit() or (ch == "." and nxt.isdigit()):
            previous = scene_ts[i - 1] if i else ""
            if not (previous.isalnum() or previous in "_$"):
                match = _TS_LITERAL_RE.match(scene_ts, i)
                if match:
                    values.add(_literal_value(match.group(0)))
                    i = match.end()
                    continue
        i += 1
    return values


class StatedNumber(NamedTuple):
    """One number the video states: its surface form, value, where it is
    stated (a spoken line or a cited claim), the whole text that states it,
    its content words (to tell the correction which stated number belongs to
    the flagged label), and the middle of the spoken line it comes from (a
    claim reads as far away in time)."""

    raw: str
    value: float
    source: str
    source_text: str
    words: frozenset[str]
    at_ms: float = -1.0


def _content_words(text: str) -> frozenset[str]:
    return frozenset(re.findall(r"[a-z]{4,}", text.casefold()))


def _rounds_to(value: float, stated: float) -> bool:
    """True when *value* is *stated* rounded to a power of ten (or kept exact):
    384_000_000 rounds 384_006_168, 18_200_000 rounds 18_165_452."""
    if stated == value:
        return True
    if stated == 0:
        return False
    for power in range(0, 16):
        step = 10.0**power
        scaled = Decimal(repr(stated)) / Decimal(repr(step))
        rounded = float(scaled.quantize(Decimal(1), rounding=ROUND_HALF_UP)) * step
        if abs(rounded - value) <= max(abs(value), 1.0) * 1e-9:
            return True
    return False


def _closest_stated(
    label: str, value: float, stated: list[StatedNumber], at_ms: float
) -> StatedNumber:
    """The stated number the flagged label most likely means: first the one
    whose text shares the most words with the label ("rows"), then the one
    spoken nearest the moment the label stands (a card at 2 s belongs to the
    sentence said at 2 s, not to a claim about another model), then the one of
    the closest order of magnitude."""
    label_words = _content_words(label)

    def score(item: StatedNumber) -> tuple[int, float, float]:
        overlap = -len(label_words & item.words)
        temporal = abs(at_ms - item.at_ms)
        if item.value <= 0 or value <= 0:
            distance = 0.0 if item.value == value else 99.0
        else:
            distance = abs(math.log10(value) - math.log10(item.value))
        return (overlap, temporal, distance)

    return min(stated, key=score)


def _number_fact(label: str, number: ScreenNumber, stated: list[StatedNumber], at_ms: float) -> str:
    label_short = " ".join(label.split())[:120]
    if not stated:
        return (
            f'On screen, "{label_short}" shows {number.raw}, a number that is in no spoken '
            "sentence, cited claim or scene value; this video states no numbers, so show "
            "none (a hash like 0x7F3A or a row index is fine)."
        )
    best = _closest_stated(label, number.value, stated, at_ms)
    source = " ".join(best.source_text.split())[:160]
    return (
        f'On screen, "{label_short}" shows {number.raw}, a number that is in no spoken '
        f"sentence, cited claim or scene value; the closest number the video states is "
        f'"{best.raw}" in "{source}" ({best.source}). Use a number the video states, or '
        "show no number at all."
    )


#: Facts are plain lines the scene correction reads; a scene never carries many
#: distinct unexplained numbers, so the list stays small enough to edit.
MAX_NUMBER_FACTS = 12


def screen_number_facts(
    report: dict[str, Any],
    *,
    scene_ts: str = "",
    sentences: list[dict[str, Any]] | None = None,
    claim_texts: list[str] | None = None,
) -> list[str]:
    """One plain line for every number on screen that no spoken line, cited
    claim or scene value carries, each with the closest number the video does
    state so the scene correction can use it. Deterministic: the scene source
    and the renderer's layout report are the whole evidence.

    Illustrative values are allowed by their form: a hash (0x7F3A), a toy index
    ("row 42"), a live counter ("17 of 28 cells read"), or a numeric literal
    the scene code computes (grid sizes, constants).
    """
    stated: list[StatedNumber] = []
    for sentence in sentences or []:
        text = str(sentence.get("text") or "")
        line_id = str(sentence.get("line_id") or "?")
        at_ms = float(sentence.get("at_ms", -1.0))
        for number in parse_screen_numbers(text):
            stated.append(
                StatedNumber(
                    number.raw,
                    number.value,
                    f"line {line_id}",
                    text,
                    _content_words(text),
                    at_ms,
                )
            )
    for text in claim_texts or []:
        for number in parse_screen_numbers(text):
            stated.append(
                StatedNumber(number.raw, number.value, "a cited claim", text, _content_words(text))
            )
    stated_values = {item.value for item in stated}
    literals = scene_literal_values(scene_ts) if scene_ts else set()
    facts: list[str] = []
    seen: set[tuple[str, str]] = set()
    for frame in report.get("problem_frames") or []:
        frame_at = float(frame.get("t_ms") or 0)
        for line_text in _frame_words(frame).split(" | "):
            for number in parse_screen_numbers(line_text):
                if number.kind == "hex" or number.index or number.counter:
                    continue
                if number.value in stated_values or number.value in literals:
                    continue
                if any(_rounds_to(number.value, value) for value in stated_values):
                    continue
                key = (line_text, number.raw)
                if key in seen:
                    continue
                seen.add(key)
                facts.append(_number_fact(line_text, number, stated, frame_at))
                if len(facts) >= MAX_NUMBER_FACTS:
                    return facts
    return facts
