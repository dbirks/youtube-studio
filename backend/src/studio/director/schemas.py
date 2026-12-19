"""Typed Pydantic contracts for director planning, triage, claims, and treatments."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class CleanTranscriptOut(BaseModel):
    """Cleaned transcript and plain-language interpretation of a voice note."""

    cleaned_text: str = Field(min_length=1)
    interpretation: str = Field(min_length=1)


class QuestionChoice(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=120)


class TriageQuestion(BaseModel):
    prompt: str = Field(min_length=1, max_length=400)
    choices: list[QuestionChoice] = Field(default_factory=list)
    assumption_so_far: str = Field(min_length=1, max_length=400)


class QuestionCheck(BaseModel):
    """Second-check verdict on whether a proposed triage question is needed."""

    answered_in_note: bool = False
    changes_work: bool = True
    reason: str = ""


class TriageItem(BaseModel):
    kind: Literal["new_project", "addition", "answer", "revision_request", "remark"]
    quote: str = Field(min_length=1)
    title: str = ""
    goal: str = ""
    project_id: str | None = None
    card_id: str | None = None
    choice_id: str | None = None
    revision_id: str | None = None
    short: str = ""
    unclear: bool = False
    assumption: str = ""
    question: TriageQuestion | None = None


class TriagePlan(BaseModel):
    items: list[TriageItem] = Field(min_length=1)
    reply_text: str = Field(min_length=1)
    #: Wishes about HOW the video is made, copied word for word from the note.
    style_wishes: list[str] = Field(default_factory=list)


class PlanTask(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    goal: str = Field(min_length=1)
    instructions: str = Field(min_length=1)
    capabilities: list[str] = Field(default_factory=list)
    needs_images: bool = False
    model: str | None = None
    expected_artifact: str = Field(min_length=1, max_length=200)


class DirectorPlan(BaseModel):
    tasks: list[PlanTask] = Field(min_length=1, max_length=8)
    rationale: str = ""


class RoundReview(BaseModel):
    needs_more_research: bool = False
    tasks: list[PlanTask] = Field(default_factory=list, max_length=8)
    summary: str = ""


class CalculationSpec(BaseModel):
    expression: str = Field(min_length=1)
    inputs: dict[str, float | int] = Field(default_factory=dict)
    result: float
    unit: str = ""
    derived_from: list[str] = Field(default_factory=list)


class DisputedSource(BaseModel):
    source_url: str = Field(min_length=1)
    quote: str = Field(min_length=1)


class ClaimEvidence(BaseModel):
    """One verbatim quote that shows (a part of) a claim, with its source.

    A claim may carry several: a comparison needs one quote for each side.
    The first entry is the claim's own quote, so stored fields and pages
    keep working with a single quote.
    """

    source_url: str = Field(min_length=1)
    quote: str = Field(min_length=1)
    locator: str = ""
    source_id: str | None = None


class ClaimProposal(BaseModel):
    text: str = Field(min_length=1)
    source_url: str | None = None
    quote: str | None = None
    calculation: CalculationSpec | None = None
    disputed_by: DisputedSource | None = None
    #: The exact subject the claim is about (paper/model/version, with its
    #: identifier, e.g. "Qwen3.8-Flash-Next (arXiv:2608.30320v1)"). Empty
    #: reads as "unscoped": the claim records no subject, and its numbers
    #: must not be attached to one specific model or paper downstream.
    subject: str = ""
    #: What the claim's numbers count (parameters, rows, layers, heads, a
    #: zero-based or one-based layer index). Empty when the claim records
    #: no unit.
    unit: str = ""
    #: Reason recorded when the support check finds the claim's subject,
    #: unit or scope does not match what its cited source covers; the claim
    #: is then disputed, never sourced, and the repair fixes it.
    scope_dispute: str = ""
    #: Quotes found by the claim support check, first entry = own quote.
    evidence: list[ClaimEvidence] = Field(default_factory=list)
    #: Reason recorded when the support check demotes the claim to assumed.
    support_note: str = ""


class MentalObjectSpec(BaseModel):
    summary: str = Field(min_length=1)
    mechanism: str = Field(min_length=1)
    picture: str = Field(min_length=1)
    maps_to: list[str] = Field(min_length=1)
    breaks_at: list[str] = Field(min_length=1)
    viewer_can_predict: list[str] = Field(min_length=1)


class TreatmentSpec(BaseModel):
    title: str = Field(min_length=1, max_length=180)
    mental_model: str = Field(min_length=1)
    spatial_representation: str = Field(min_length=1)
    what_moves_and_why: str = Field(min_length=1)
    where_it_breaks: str = Field(min_length=1)
    viewer_can_predict: str = Field(min_length=1)


class ExploreBrief(BaseModel):
    claims: list[ClaimProposal] = Field(min_length=1)
    mental_object: MentalObjectSpec
    treatments: list[TreatmentSpec] = Field(min_length=4, max_length=4)
    summary_reply: str = Field(min_length=1)


class DistinctnessJudgment(BaseModel):
    all_distinct: bool
    duplicate_pair: list[int] | None = None
    reason: str = ""


class TreatmentReplacement(BaseModel):
    replace_index: int = Field(ge=0, le=3)
    treatment: TreatmentSpec


class GroundingRepairOut(BaseModel):
    claims: list[ClaimProposal] = Field(min_length=1)
    mental_object: MentalObjectSpec
    treatments: list[TreatmentSpec] = Field(min_length=4, max_length=4)
    summary_reply: str | None = None


class CardAnswerResponse(BaseModel):
    reply_text: str = Field(min_length=1)
    corrected_assumption: str = Field(min_length=1)
    follow_up_goal: str | None = None
    needs_more_research: bool = False


class FallbackExtractionOut(BaseModel):
    summary: str = Field(min_length=1)
    findings: list[str] = Field(default_factory=list)
    claims: list[ClaimProposal] = Field(default_factory=list)
    coverage_complete: bool = True
    gaps_reason: str = ""


class EngineerComprehension(BaseModel):
    what_is_stored_or_happening: str = Field(min_length=1)
    why_it_helps: str = Field(min_length=1)
    unseen_example_prediction: str = Field(min_length=1)
    unclear_or_jargon: list[str] = Field(default_factory=list)


class MentalObjectGrade(BaseModel):
    passed: bool
    gaps: list[str] = Field(default_factory=list)
    feedback: str = ""


class MentalObjectRewrite(BaseModel):
    mental_object: MentalObjectSpec


class GuidanceWishEvidence(BaseModel):
    """One stored remark that supports a proposed guidance change.

    ``quote`` must be a verbatim fragment of that remark's stored text; the
    learning code drops evidence items whose quote cannot be verified.
    """

    remark_id: str = Field(min_length=1)
    quote: str = Field(min_length=1)


class GuidanceWishGroup(BaseModel):
    """One wish the owner's remarks repeat, grouped by meaning.

    ``text`` is the guide addition for teaching_guide/visual_guide; ``term``
    and ``pronunciation`` are required for pronunciation_glossary.
    ``standing_instruction`` marks a rule for future videos (the code still
    requires directive words in the remark). ``same_as`` names an earlier
    proposal whose wish this is; the code accepts that id only if it exists.
    """

    wish: str = Field(min_length=1, max_length=200)
    kind: Literal["teaching_guide", "visual_guide", "pronunciation_glossary"]
    title: str = Field(min_length=1, max_length=255)
    text: str = Field(default="", max_length=2000)
    term: str = Field(default="", max_length=200)
    pronunciation: str = Field(default="", max_length=200)
    standing_instruction: bool = False
    same_as: str = Field(default="", max_length=64)
    evidence: list[GuidanceWishEvidence] = Field(default_factory=list)


class GuidanceGrouping(BaseModel):
    """The model's grouping of stored remarks into repeated wishes."""

    groups: list[GuidanceWishGroup] = Field(default_factory=list)
