"""Typed contracts for the script-quality pipeline (orchestrator method,
2026-12-17 07:40/12:52).

The pipeline is: the owner's words + the claims as plain facts + the
treatment as angle -> the division's idea, facts and title -> five free
drafts at the same time -> one truth-only check per draft, and one rewrite
only where a draft has faults -> one pick among the finished texts -> one
replacement call for the sentences the pick still calls false -> a split call
that groups the finished lines into scenes and attaches claims without
changing a word -> form/claims validation. A line without a claim is normal.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

FaultKind = Literal["A", "B", "C", "D", "E"]


class CheckFault(BaseModel):
    """One real fault the checker found: its kind, the exact words, a fix."""

    model_config = ConfigDict(extra="forbid")

    kind: FaultKind
    quote: str = Field(min_length=3)
    correction: str = Field(default="", max_length=600)


class CheckReport(BaseModel):
    """The checker's whole report; empty ``faults`` means the text is clean."""

    model_config = ConfigDict(extra="forbid")

    faults: list[CheckFault] = Field(default_factory=list)

    def by_kind(self, kind: FaultKind) -> list[CheckFault]:
        return [fault for fault in self.faults if fault.kind == kind]

    def as_prompt_text(self) -> str:
        if not self.faults:
            return "(no faults found)"
        return "\n".join(
            f'{fault.kind}. "{fault.quote}" -> {fault.correction}' for fault in self.faults
        )


class DraftRecord(BaseModel):
    """One free draft: spoken words only, with how long it took.

    ``one_idea`` is the assigned one idea for this video (from the division),
    kept apart from the spoken text so the pick and the checker see only
    spoken words.
    """

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1)
    model: str = Field(min_length=1)
    text: str = Field(default="")
    one_idea: str = Field(default="")
    seconds: float = 0.0
    failed: str = ""


class FinishedDraft(BaseModel):
    """One draft after its own truth check and possible rewrite.

        ``text`` is the raw draft; ``finished`` is what the pick sees (the raw
    draft when the check found no faults, the rewrite when it did). ``faults``
        are the faults the draft's check found, kept as stored evidence.
    """

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1)
    model: str = Field(min_length=1)
    one_idea: str = Field(default="")
    text: str = Field(default="")
    finished: str = Field(default="")
    seconds: float = 0.0
    faults: list[CheckFault] = Field(default_factory=list)


class DivisionQuestion(BaseModel):
    """One question in the owner's words and the number of the video that
    answers it (orchestrator 13:42): the division lists every question of the
    owner first, so the code can check that each one has a video."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1)
    video: int = Field(ge=1)


class DivisionItem(BaseModel):
    """One video's share of the division: its title, idea, facts, question.

    ``title`` is the short plain title the app shows for the video (it is
    stored where the app reads a candidate's title). ``idea`` is the one idea
    in one sentence; ``claim_ids`` the facts it needs; ``owner_question`` the
    owner question it answers.
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="")
    idea: str = Field(min_length=1)
    claim_ids: list[str] = Field(default_factory=list)
    owner_question: str = Field(default="")


class DivisionPlan(BaseModel):
    """The whole project's division (orchestrator 13:42): the owner's questions
    FIRST (each with the number of the video that answers it), then one item
    per video, in angle order."""

    model_config = ConfigDict(extra="forbid")

    questions: list[DivisionQuestion] = Field(default_factory=list)
    items: list[DivisionItem] = Field(min_length=1)


class DivisionPickChoice(BaseModel):
    """The division pick's answer (orchestrator 13:42): the number of the best
    division and one sentence why."""

    model_config = ConfigDict(extra="forbid")

    choice: int = Field(ge=1)
    reason: str = Field(default="")


class PickChoice(BaseModel):
    """The pick's answer (orchestrator 12:52 step 3): the number of the best
    finished text, plus any sentence that is still false under the facts."""

    model_config = ConfigDict(extra="forbid")

    choice: int = Field(ge=1)
    still_false: list[str] = Field(default_factory=list)


class SentenceReplacement(BaseModel):
    """One old sentence and its new, true replacement (12:52 step 4).

    ``new_sentence`` may be empty only when the asked change removes whole
    sentences; code replaces the old sentence with the new one and keeps
    every other word.
    """

    model_config = ConfigDict(extra="forbid")

    old_sentence: str = Field(min_length=3)
    new_sentence: str = Field(default="")


class SentenceReplacements(BaseModel):
    """The whole replacement answer: replacements for exactly the sentences
    that were asked about."""

    model_config = ConfigDict(extra="forbid")

    replacements: list[SentenceReplacement] = Field(default_factory=list)


class SceneGroup(BaseModel):
    """One scene: what is shown, what is simplified, which numbered lines."""

    model_config = ConfigDict(extra="forbid")

    shown: str = Field(min_length=3, max_length=300)
    simplifies: str = Field(min_length=3, max_length=300)
    line_numbers: list[int] = Field(min_length=1)


class LineClaims(BaseModel):
    """The claim ids supporting one numbered line (a line without a claim is
    normal: a transition, a question, an opening)."""

    model_config = ConfigDict(extra="forbid")

    line_number: int = Field(ge=1)
    claim_ids: list[str] = Field(default_factory=list)
    states_fact: bool = False


class SplitAnswer(BaseModel):
    """The model's whole split answer: it groups lines, it never copies text.

    Code cut the finished text into numbered sentences; the model answers
    only with how the lines group into scenes (in order) and which claims
    support each line. Words can therefore never change.
    """

    model_config = ConfigDict(extra="forbid")

    scenes: list[SceneGroup] = Field(min_length=2, max_length=4)
    line_claims: list[LineClaims] = Field(min_length=1)


class SplitOutcome(BaseModel):
    """What the split achieved, for the stored evidence."""

    model_config = ConfigDict(extra="forbid")

    lines: int = 0
    grouping_fallback: bool = False
    attempts: int = 1
    warnings: list[str] = Field(default_factory=list)


class QualityReport(BaseModel):
    """Form/claims verdict plus every warning a reader should see."""

    model_config = ConfigDict(extra="forbid")

    form_passed: bool = True
    form_errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    drafts: int = 0
    draft_failures: list[str] = Field(default_factory=list)
    pick: str = ""
    seconds: float = 0.0


class FixedLine(BaseModel):
    """One rewritten narration line (ear-fix output)."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=5, max_length=220)


class DistinctnessFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    labels: tuple[str, str]
    dimension: Literal["text", "example", "object"]
    overlap: float = Field(ge=0.0, le=1.0)
    detail: str = Field(min_length=5)
