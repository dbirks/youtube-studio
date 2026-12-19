"""Do the words on the screen belong to what is being said?

The renderer reports every word it drew in each sampled frame, so nobody has to read them from a
picture: a model that sees images overlooked a wrong name in a small card, a text model given the
words finds it at once.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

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
    "thought. Names, labels, short phrases, numbers and questions are fine, and so is a sentence "
    "that is plain or odd but correct. Most lines are fine; then return an empty list. For each "
    "broken line give the line exactly as written and one short corrected line that keeps the "
    "same key words."
)


class BrokenLine(BaseModel):
    line: str
    better: str = ""


class BrokenLinesOut(BaseModel):
    broken: list[BrokenLine] = Field(default_factory=list)


def screen_lines(report: dict[str, Any]) -> list[str]:
    """Every distinct text of three words or more on the screen, lines of words read as one."""
    seen: list[str] = []
    for frame in report.get("problem_frames") or []:
        for text in _frame_words(frame).split(" | "):
            text = " ".join(text.replace(" ,", ",").replace(" .", ".").split())
            if len(text.split()) >= 3 and text not in seen:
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
