"""Reword the sentences the voice cannot say clearly - once, after retakes fail.

A sentence that still fails the word check after every retake is not the end
of the video: the voice really says it unclearly, and a slower take of the
same words does not help (seen on 2026-12-17: "Doesn't Engram's second layer
earn its cost?" was heard as "Doesn't Graham's ..." in the original and all
three retakes). One model call rephrases exactly those sentences with the
same replacement mechanism the writer uses for false sentences
(``REPLACEMENT_SYSTEM``, ``SentenceReplacements``, ``_apply_replacements``);
the changed sentences are narrated again and every other word of the script
stays word for word. If a reworded sentence still fails, the video fails as
before.

The model call is checkpointed (``reword_once``): a step restarted after a
SIGKILL keeps the rewording it already paid for and never rewords twice.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from studio.director.config import RuntimeModels
from studio.production.creative.schemas import ScreenScript
from studio.production.creative.scripting.calls import run_struct_agent
from studio.production.creative.scripting.prompts import REPLACEMENT_SYSTEM
from studio.production.creative.scripting.schemas import SentenceReplacements
from studio.production.creative.scripting.writer import _apply_replacements, split_commitment
from studio.production.creative.state import load_checkpoint, save_checkpoint

#: The step name of the one replacement call (role hint: scripting_narration_reword).
REWORD_STEP = "narration_reword"


class UnclearSentence(BaseModel):
    """One narration segment the voice said unclearly (still failing retakes)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    written: str = Field(min_length=1)
    #: What the recogniser(s) heard for the kept take (may be empty).
    heard: str = ""


def unclear_remark(sentences: list[UnclearSentence]) -> str:
    """The plain remark the writer's replacement mechanism gets."""
    parts: list[str] = []
    for sentence in sentences:
        if sentence.heard.strip():
            parts.append(
                f'The voice says "{sentence.written}" unclearly: '
                f'listeners hear "{sentence.heard.strip()}".'
            )
        else:
            parts.append(f'The voice says "{sentence.written}" unclearly.')
    return " ".join(parts) + (
        " Rephrase only each of these sentences with the same meaning and the"
        " same facts, so that any name is easy to say and to hear (not right"
        " after a contraction or a similar-sounding word). Change no other"
        " sentence and no other word."
    )


def build_reword_prompt(*, text: str, sentences: list[UnclearSentence]) -> str:
    """Draft + the unclear sentences, listed verbatim so the replacement can
    quote each old sentence exactly."""
    listed = "\n".join(
        f'{index}. "{sentence.written}"' for index, sentence in enumerate(sentences, 1)
    )
    return (
        f"The finished script:\n{text}\n\n"
        f'The producer remarked: "{unclear_remark(sentences)}"\n\n'
        f"The sentences the voice says unclearly:\n{listed}\n\n"
        "Return replacements for exactly these sentences: each old sentence"
        " verbatim, and the new sentence. Change no other word. A new sentence"
        " is never empty."
    )


async def reword_failed_sentences(
    *,
    screen: ScreenScript,
    sentences: list[UnclearSentence],
    models_cfg: RuntimeModels,
    model_name: str,
) -> dict[str, Any]:
    """One model call returns replacements for exactly the unclear sentences;
    code replaces them and everything else stays word for word.

    Returns ``{"screen": dict | None, "changes": [...], "warnings": [...],
    "usages": [...]}``. ``screen`` is None when no sentence could be reworded
    (the call failed, nothing matched, or the result does not validate): the
    caller then keeps the script and the video fails as before.
    """
    text = " ".join(line.text.strip() for line in screen.lines)
    warnings: list[str] = []
    usages: list[dict[str, Any]] = []
    try:
        output, usage = await run_struct_agent(
            system_prompt=REPLACEMENT_SYSTEM,
            user_prompt=build_reword_prompt(text=text, sentences=sentences),
            schema=SentenceReplacements,
            models_cfg=models_cfg,
            model_name=model_name,
            step=REWORD_STEP,
            effort="none",
            temperature=0.3,
        )
        usages.append(usage.model_dump())
    except Exception as exc:  # noqa: BLE001 - a failed rewording keeps the script
        warnings.append(f"the rewording call did not complete ({str(exc)[:160]}); kept the script")
        return {"screen": None, "changes": [], "warnings": warnings, "usages": usages}
    new_screen, changes, apply_warnings = apply_reword(
        screen, SentenceReplacements.model_validate(output.model_dump()), warnings
    )
    if new_screen is None or not changes:
        return {"screen": None, "changes": [], "warnings": warnings, "usages": usages}
    return {
        "screen": new_screen,
        "changes": changes,
        "warnings": [*warnings, *apply_warnings],
        "usages": usages,
    }


def apply_reword(
    screen: ScreenScript,
    replacements: SentenceReplacements,
    warnings: list[str],
) -> tuple[dict[str, Any] | None, list[dict[str, str]], list[str]]:
    """Code replaces exactly the unclear sentences; every other word stays.

    One narration line is one spoken segment, so a rewording may not remove a
    sentence (an empty new sentence is a warning and the sentence is kept).
    Markers whose phrase no longer occurs in a reworded line are dropped with
    a warning, because the timing and claim checks validate marker phrases
    against the line text; a phrase that now occurs several times gets
    ``occurrence`` 1. Returns (new screen dict or None, changes, own warnings).
    """
    apply_warnings: list[str] = []
    # A replacement that cannot produce a spoken sentence never enters the
    # text: an empty line would break the script (one line per segment).
    kept = []
    for rep in replacements.replacements:
        raw_new = rep.new_sentence.strip()
        _, new = split_commitment(raw_new)
        new = new.strip()
        if not new:
            if raw_new:
                apply_warnings.append(
                    "a rewording spoke only the commitment line; kept the sentence"
                )
            else:
                apply_warnings.append(
                    f'the rewording for "{rep.old_sentence.strip()[:50]}" was empty;'
                    " a spoken sentence cannot be removed here; kept it"
                )
            continue
        kept.append(rep)
    new_texts: dict[str, str] = {}
    changes: list[dict[str, str]] = []
    matched_olds: set[str] = set()
    for line in screen.lines:
        matching = SentenceReplacements(
            replacements=[
                rep
                for rep in kept
                if rep.old_sentence.strip() and rep.old_sentence.strip() in line.text
            ]
        )
        if not matching.replacements:
            continue
        new_text = _apply_replacements(line.text, matching, apply_warnings)
        if new_text == line.text:
            continue
        new_texts[line.id] = new_text
        for rep in matching.replacements:
            matched_olds.add(rep.old_sentence.strip())
            _, new = split_commitment(rep.new_sentence.strip())
            changes.append({"id": line.id, "old": rep.old_sentence.strip(), "new": new.strip()})
    for rep in kept:
        old = rep.old_sentence.strip()
        if old and old not in matched_olds:
            apply_warnings.append(
                f'the rewording for "{old[:50]}" found no exact match; kept the sentence'
            )
    data = screen.model_dump(mode="json")
    for line in data["lines"]:
        if line["id"] in new_texts:
            line["text"] = new_texts[line["id"]]
    data["markers"] = _markers_after_reword(data, new_texts, apply_warnings)
    try:
        validated = ScreenScript.model_validate(data)
    except Exception as exc:  # noqa: BLE001 - an invalid rewording keeps the script
        apply_warnings.append(f"the reworded script does not validate ({str(exc)[:160]}); kept it")
        return None, [], apply_warnings
    return validated.model_dump(mode="json"), changes, apply_warnings


def _markers_after_reword(
    data: dict[str, Any], new_texts: dict[str, str], warnings: list[str]
) -> list[dict[str, Any]]:
    from studio.production.media.script import phrase_positions

    lines_by_id = {str(line["id"]): line for line in data["lines"]}
    kept: list[dict[str, Any]] = []
    for marker in data["markers"]:
        line = lines_by_id.get(str(marker["line_id"]))
        if line is None:
            kept.append(marker)
            continue
        text = str(new_texts.get(str(marker["line_id"]), line["text"]))
        positions = phrase_positions(text, str(marker["phrase"]))
        if not positions:
            warnings.append(
                f"marker '{marker['name']}': its phrase no longer occurs in reworded"
                f" line '{marker['line_id']}'; the marker was dropped"
            )
            continue
        if len(positions) > 1 and marker.get("occurrence") is None:
            marker["occurrence"] = 1
            warnings.append(
                f"marker '{marker['name']}': the phrase occurs {len(positions)} times"
                " after the rewording; occurrence set to 1"
            )
        kept.append(marker)
    return kept


async def reword_once(
    workdir: Path,
    *,
    screen: ScreenScript,
    sentences: list[UnclearSentence],
    models_cfg: RuntimeModels,
    model_name: str,
) -> dict[str, Any]:
    """The durable rewording: checkpointed, so a restarted step never rewords
    twice. Only a rewording that actually changed a sentence is stored; a
    failed or empty one is retried by a restart (nothing was reworded yet)."""
    cached = load_checkpoint(workdir, "reword")
    if cached is not None:
        return cached
    outcome = await reword_failed_sentences(
        screen=screen, sentences=sentences, models_cfg=models_cfg, model_name=model_name
    )
    if outcome.get("screen") is not None:
        save_checkpoint(workdir, "reword", outcome)
    return outcome


_REWORD_SENTENCE_RE = re.compile(r'^\d+\. "(.*)"$', re.M)


def reword_sentences_from_prompt(prompt: str) -> list[str]:
    """The sentences a rewording prompt listed (used by the offline tests)."""
    return [match.group(1) for match in _REWORD_SENTENCE_RE.finditer(prompt)]
