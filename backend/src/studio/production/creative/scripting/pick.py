"""Pick (orchestrator 12:52 step 3): one pick among the finished texts.

The texts are numbered in random order; the choosing call sees the owner's
words, the idea and ALL facts, and answers which makes it click best (true to
the facts, concrete opening, every "it" and "that" pointing, a last question
that asks something new) plus any sentence still false. When the pick call
fails or returns no usable number, the first finished text is kept; a pick is
a preference, never a refusal.
"""

from __future__ import annotations

import random

from pydantic_ai import ModelRetry

from studio.director.config import RuntimeModels
from studio.production.creative.schemas import Usage

from .calls import run_struct_agent
from .prompts import PICK_PROMPT, build_pick_prompt
from .schemas import PickChoice


class PickFailed(RuntimeError):
    """The pick model never returned a usable number."""


async def pick_finished(
    *,
    drafts: list[tuple[str, str]],
    owner_words: str,
    idea: str,
    all_facts: list[tuple[str, str]],
    models_cfg: RuntimeModels,
    model_name: str,
) -> tuple[int, list[str], str, Usage]:
    """Return (chosen 0-based index, still-false sentences, reason, usage).

    ``drafts`` are ``(label, text)`` pairs in their own order; they are shown
    numbered in random order, and the answer's number is mapped back.
    """
    if len(drafts) == 1:
        return (
            0,
            [],
            "Only one finished text was produced.",
            Usage(step="scripting_pick", model=model_name, requests=0),
        )
    order = list(range(len(drafts)))
    random.shuffle(order)
    shown = [(drafts[i][0], drafts[i][1]) for i in order]
    drafts_text = "\n\n".join(
        f"[{number}]\n{text}" for number, (label, text) in enumerate(shown, start=1)
    )

    def validate(out: PickChoice) -> None:
        if not 1 <= out.choice <= len(shown):
            raise ModelRetry(
                f"The number must be between 1 and {len(shown)} "
                f"(the drafts are numbered 1 to {len(shown)})."
            )

    output, usage = await run_struct_agent(
        system_prompt=PICK_PROMPT,
        user_prompt=build_pick_prompt(
            owner_words=owner_words, idea=idea, facts=all_facts, drafts_text=drafts_text
        ),
        schema=PickChoice,
        models_cfg=models_cfg,
        model_name=model_name,
        step="pick",
        effort="none",
        temperature=0.0,
        validate=validate,
    )
    answer = PickChoice.model_validate(output.model_dump())
    chosen_position = answer.choice - 1
    chosen_index = order[chosen_position]
    label = shown[chosen_position][0]
    still_false = [sentence.strip() for sentence in answer.still_false if sentence.strip()]
    return (chosen_index, still_false, f"Pick chose {label}.", usage)
