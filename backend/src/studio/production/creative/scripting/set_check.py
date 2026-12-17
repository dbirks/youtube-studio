"""The set check (orchestrator 10:30/12:52): one video is one idea.

After every video of a project is written, this compares them as a set. Each
video carries its one idea in a sentence; one call asks whether two videos
could be swapped without anybody noticing, and names the weaker of each
swappable pair. The weaker video then gets at most one NEW PICK from its
OTHER finished drafts (orchestrator 12:52 step 7), with the other video's
text as already told — never a rewrite.

Nothing here names a topic: the check works on whatever the videos say.
"""

from __future__ import annotations

from pydantic import BaseModel, Field
from pydantic_ai import ModelRetry

from studio.director.config import RuntimeModels
from studio.production.creative.schemas import Usage

from .calls import run_struct_agent, run_text_agent
from .prompts import (
    SET_CHECK_SYSTEM,
    build_one_idea_prompt,
    build_repick_prompt,
    build_set_check_prompt,
)
from .schemas import PickChoice


class SetScriptRecord(BaseModel):
    """One written video of the set: its label, one idea, spoken text."""

    label: str = Field(min_length=1)
    one_idea: str = Field(default="")
    spoken_text: str = Field(min_length=1)


class SwapFinding(BaseModel):
    """Two videos that could be swapped; the weaker one is rewritten."""

    labels: list[str] = Field(min_length=2, max_length=2)
    weaker: str = Field(min_length=1)
    reason: str = Field(default="")


class SetCheckAnswer(BaseModel):
    """The set check's structured answer: swappable pairs, if any."""

    findings: list[SwapFinding] = Field(default_factory=list)


async def derive_one_idea(
    *, spoken_text: str, models_cfg: RuntimeModels, model_name: str
) -> tuple[str, Usage]:
    """One sentence a video did not state for itself."""
    text, usage = await run_text_agent(
        system_prompt=SET_CHECK_SYSTEM,
        user_prompt=build_one_idea_prompt(spoken_text),
        models_cfg=models_cfg,
        model_name=model_name,
        step="set_one_idea",
        effort="none",
        temperature=0.3,
    )
    return text.strip().splitlines()[0].strip(), usage


async def check_script_set(
    *,
    records: list[SetScriptRecord],
    models_cfg: RuntimeModels,
    model_name: str,
) -> tuple[list[SwapFinding], list[Usage]]:
    """Ask whether any two videos of the set could be swapped.

    Returns the swappable findings and the usages of the calls made. A failed
    check costs only itself: the caller keeps the set as it is.
    """
    usages: list[Usage] = []
    # Fill in a missing one idea so the check can compare what each teaches.
    filled: list[SetScriptRecord] = []
    for record in records:
        if record.one_idea.strip():
            filled.append(record)
            continue
        try:
            idea, usage = await derive_one_idea(
                spoken_text=record.spoken_text, models_cfg=models_cfg, model_name=model_name
            )
            usages.append(usage)
            filled.append(record.model_copy(update={"one_idea": idea}))
        except Exception:  # a missing idea costs only the derivation
            filled.append(record)

    if len(filled) < 2:
        return [], usages

    labels = {record.label for record in filled}
    try:
        answer, usage = await run_struct_agent(
            system_prompt=SET_CHECK_SYSTEM,
            user_prompt=build_set_check_prompt(
                [(r.label, r.one_idea, r.spoken_text) for r in filled]
            ),
            schema=SetCheckAnswer,
            models_cfg=models_cfg,
            model_name=model_name,
            step="set_check",
        )
        usages.append(usage)
    except Exception:
        return [], usages

    findings: list[SwapFinding] = []
    for finding in answer.findings:
        known = [label for label in finding.labels if label in labels]
        if len(known) != 2 or finding.weaker not in known:
            continue
        findings.append(SwapFinding(labels=known, weaker=finding.weaker, reason=finding.reason))
    return findings, usages


async def repick_from_finished_drafts(
    *,
    one_idea: str,
    already_told: str,
    alternatives: list[tuple[str, str]],
    models_cfg: RuntimeModels,
    model_name: str,
) -> tuple[str, str, Usage]:
    """At most one new pick from the weaker video's OTHER finished drafts.

    ``alternatives`` are ``(label, finished text)`` pairs; the call sees the
    sibling's text as already told and answers which draft to keep. Returns
    the chosen label, the reason, and the usage. With fewer than two
    alternatives there is nothing to pick and the caller keeps the text.
    """
    if len(alternatives) < 2:
        return (
            alternatives[0][0] if alternatives else "",
            "No other finished draft to pick from.",
            Usage(step="scripting_set_repick", model=model_name, requests=0),
        )
    drafts_text = "\n\n".join(
        f"[{number}]\n{text}" for number, (label, text) in enumerate(alternatives, start=1)
    )

    def validate(out: PickChoice) -> None:
        if not 1 <= out.choice <= len(alternatives):
            raise ModelRetry(f"The number must be between 1 and {len(alternatives)}.")

    output, usage = await run_struct_agent(
        system_prompt=SET_CHECK_SYSTEM,
        user_prompt=build_repick_prompt(
            one_idea=one_idea, already_told=already_told, drafts_text=drafts_text
        ),
        schema=PickChoice,
        models_cfg=models_cfg,
        model_name=model_name,
        step="set_repick",
        effort="none",
        temperature=0.0,
        validate=validate,
    )
    answer = PickChoice.model_validate(output.model_dump())
    label = alternatives[answer.choice - 1][0]
    return (label, f"Re-pick chose {label}.", usage)
