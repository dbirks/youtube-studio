"""Typed contracts for the review-remarks pipeline (moments, items, plan)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

#: What a sentence's timing came from.
TimingSource = Literal["word", "word_model", "segment", "estimated", "none"]

#: Whether a remark is about one spot in the video or the whole video.
RemarkScope = Literal["spot", "overall"]

#: Item kinds the owner's speech turns into. Chatter stays in the transcript only.
ItemKind = Literal["change_request", "question", "praise", "chatter"]


class ReviewItem(BaseModel):
    """One thing the owner asked for, asked about, or praised.

    ``quote`` must be the exact words the owner spoke; code checks it against the
    transcript before anything is stored. ``candidate_id`` is optional: when
    absent, the item is pinned from the sentence moment instead.
    """

    kind: ItemKind
    quote: str = Field(min_length=1)
    short: str = ""
    candidate_id: str | None = None
    scope: RemarkScope = "spot"
    unclear: bool = False
    #: True only when the note clearly refers to one of the owner's existing
    #: videos (names its title or a close paraphrase, says "this/that video",
    #: "the one about ...", or quotes something said in it). A note asking for
    #: new videos or another try refers to nothing existing.
    refers_to_existing: bool = False
    #: The exact words from the transcript showing the reference; must occur
    #: verbatim in the transcript when ``refers_to_existing`` is true.
    evidence: str = ""
    #: For a 'question', the answer grounded in the revision's script/claims.
    #: Empty when the revision's notes do not explain it.
    answer: str = ""


class ReviewPlan(BaseModel):
    """The director model's plan for one review capture, in speaking order."""

    items: list[ReviewItem] = Field(min_length=1)
    reply_text: str = Field(min_length=1)


class SentenceMoment(BaseModel):
    """Where one sentence happened: recording time, video time, and what was on screen."""

    index: int
    text: str
    start_char: int
    end_char: int
    recording_ms: int = 0
    video_at_ms: int = 0
    candidate_id: str | None = None
    candidate_title: str | None = None
    revision_id: str | None = None
    revision_number: int | None = None
    project_id: str | None = None
    scene: str | None = None
    panel: str | None = None
    timing_source: TimingSource = "none"


class PinnedItem(BaseModel):
    """A plan item after code resolution: verified quote, moment, and pin.

    ``candidate_id`` is the candidate the item belongs to (the one the speaker
    meant, per the brief's attribution rules). ``on_screen_candidate_id`` is the
    candidate that was on screen where the sentence began; when it differs from
    ``candidate_id``, ``video_at_ms`` belongs to another video and is dropped
    (``video_time_valid=False``), so the remark carries no time (whole video).
    """

    kind: ItemKind
    quote: str
    short: str = ""
    scope: RemarkScope = "spot"
    unclear: bool = False
    sentence_index: int | None = None
    recording_ms: int | None = None
    video_at_ms: int | None = None
    video_time_valid: bool = True
    candidate_id: str | None = None
    candidate_title: str | None = None
    on_screen_candidate_id: str | None = None
    revision_id: str | None = None
    revision_number: int | None = None
    project_id: str | None = None
    scene: str | None = None
    panel: str | None = None
    timing_source: TimingSource | None = None
    answer: str = ""
    #: Copied from the plan item; demoted to False when ``evidence`` is not
    #: verbatim in the transcript (code re-checks the model's claim).
    refers_to_existing: bool = False
    evidence: str = ""
    withdrawn: bool = False
    withdrawn_by: str | None = None


class ReviewApplyResult(BaseModel):
    """What the store did with one review plan (also the artifact payload)."""

    capture_id: str
    mode: str = "review"
    moments: list[SentenceMoment] = Field(default_factory=list)
    items: list[PinnedItem] = Field(default_factory=list)
    withdrawn: list[dict] = Field(default_factory=list)
    remark_ids: list[str] = Field(default_factory=list)
    jobs: list[dict] = Field(default_factory=list)
    runs: list[dict] = Field(default_factory=list)
    reply_message_id: str | None = None
    unclear_quotes: list[str] = Field(default_factory=list)
