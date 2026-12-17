"""Divide the videos of one project before any draft is written (11:52/13:42).

The orchestrator measured that ONE division damages the texts: an invented
motive can stand in the assigned idea and every writer then obeys it. So the
division runs FIVE times in parallel (each at most 60 seconds, go on when at
least two are back) and ONE pick call chooses the division the owner would be
happiest with; the pick also sees each division's list of questions. Every
division lists the owner's questions first, each with the number of the video
that answers it (orchestrator 13:42 point 1).

Validation is for shape only: one item per video, questions that point at a
video that exists, fact ids that are in the list. No ModelRetry for style —
a division whose title or idea is off is not retried, it is simply one of the
five the pick judges.

Nothing here names a topic: the division works on whatever facts and angles
it is given.
"""

from __future__ import annotations

import asyncio

from pydantic_ai import ModelRetry

from studio.director.config import RuntimeModels
from studio.production.creative.schemas import Usage

from .calls import run_struct_agent
from .prompts import (
    DIVIDE_SYSTEM,
    DIVISION_PICK_SYSTEM,
    build_divide_prompt,
    build_division_pick_prompt,
)
from .schemas import DivisionPickChoice, DivisionPlan
from .writer import DraftFailed

#: Orchestrator 13:42 point 2: five divisions in parallel, each at most 60 s,
#: go on when at least two are back.
DIVISION_ATTEMPTS = 5
DIVISION_SECONDS = 60.0
MIN_DIVISIONS = 2


async def divide_project(
    *,
    owner_words: str,
    facts: list[tuple[str, str]],
    angles: list[str],
    models_cfg: RuntimeModels,
    model_name: str,
    attempts: int = DIVISION_ATTEMPTS,
) -> tuple[DivisionPlan, Usage]:
    """Five divisions in parallel, then one pick: the division the owner would
    be happiest with, in angle order.

    Each division is validated for shape only (one item per video, every
    question points at a video that exists, fact ids in the list); a division
    that fails shape or times out is dropped. When fewer than two come back
    there is no usable answer at all and ``DraftFailed`` is raised (the only
    structural refusal, as always). When the pick fails or names no division,
    the first division is kept.
    """
    known_ids = {claim_id for claim_id, _ in facts}

    def validate(out: DivisionPlan) -> None:
        # Shape only (13:42): no ModelRetry for style.
        if len(out.items) != len(angles):
            raise ModelRetry(f"There must be exactly one item per video ({len(angles)} videos).")
        if not out.questions:
            raise ModelRetry("List every question the owner asked, with the video that answers it.")
        for question in out.questions:
            if question.video > len(out.items):
                raise ModelRetry(
                    f"Question {question.question!r} points at video {question.video}, "
                    f"but there are only {len(out.items)} videos."
                )
        for item in out.items:
            unknown = [cid for cid in item.claim_ids if cid not in known_ids]
            if unknown:
                raise ModelRetry("These fact ids are not in the list: " + ", ".join(unknown))

    async def one() -> tuple[DivisionPlan, Usage]:
        return await asyncio.wait_for(
            run_struct_agent(
                system_prompt=DIVIDE_SYSTEM,
                user_prompt=build_divide_prompt(
                    owner_words=owner_words, facts=facts, angles=angles
                ),
                schema=DivisionPlan,
                models_cfg=models_cfg,
                model_name=model_name,
                step="divide",
                effort="none",
                temperature=0.3,
                max_tokens=10000,
                validate=validate,
            ),
            DIVISION_SECONDS,
        )

    results = await asyncio.gather(*(one() for _ in range(attempts)), return_exceptions=True)
    plans = [result for result in results if isinstance(result, tuple)]
    if len(plans) < MIN_DIVISIONS:
        first_error = next((r for r in results if isinstance(r, BaseException)), None)
        raise DraftFailed(
            f"fewer than {MIN_DIVISIONS} divisions came back "
            f"({len(plans)} of {attempts}): {first_error}"
        )

    # One pick among the divisions; it also sees each division's questions.
    try:
        choice, pick_usage = await run_struct_agent(
            system_prompt=DIVISION_PICK_SYSTEM,
            user_prompt=build_division_pick_prompt(
                owner_words=owner_words, facts=facts, plans=[plan for plan, _ in plans]
            ),
            schema=DivisionPickChoice,
            models_cfg=models_cfg,
            model_name=model_name,
            step="divide_pick",
            effort="none",
            temperature=0.2,
        )
        if 1 <= choice.choice <= len(plans):
            return DivisionPlan.model_validate(plans[choice.choice - 1][0].model_dump()), pick_usage
    except Exception:
        pass  # a failed pick keeps the first division (deterministic)
    return DivisionPlan.model_validate(plans[0][0].model_dump()), plans[0][1]
