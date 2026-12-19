"""Pydantic request and response models matching docs/contracts/app.md."""

from typing import Any, Literal

from pydantic import BaseModel, Field


class SourceOut(BaseModel):
    id: str
    title: str
    url: str
    retrieved_at: str


class ClaimOut(BaseModel):
    id: str
    text: str
    status: Literal["sourced", "assumed", "disputed", "measured"]
    quote: str | None
    quote_verified: bool
    locator: str | None
    source: SourceOut | None


class MentalObjectOut(BaseModel):
    summary: str = ""
    mechanism: str = ""
    picture: str = ""
    maps_to: list[str] = Field(default_factory=list)
    breaks_at: list[str] = Field(default_factory=list)
    viewer_can_predict: list[str] = Field(default_factory=list)


class ProjectOut(BaseModel):
    id: str
    slug: str
    title: str
    goal: str
    state: Literal["researching", "producing", "ready", "idle", "archived"]
    status_line: str
    needs_you: bool
    updated_at: str
    suggested_revision_id: str | None
    suggestion: str | None


class TaskOut(BaseModel):
    id: str
    run_id: str
    project_id: str | None
    parent_id: str | None
    title: str
    goal: str
    capabilities: list[str]
    state: Literal["queued", "running", "done", "failed", "cancelled"]
    progress: float | None
    detail: str
    error: str | None
    started_at: str | None
    finished_at: str | None


class RevisionSummaryOut(BaseModel):
    id: str
    candidate_id: str
    number: int
    parent_ids: list[str]
    branch: bool
    state: Literal[
        "queued",
        "scripting",
        "voicing",
        "animating",
        "rendering",
        "checking",
        "ready",
        "failed",
    ]
    progress: float | None
    detail: str
    error: str | None
    duration_ms: int | None
    poster_url: str | None
    ready_at: str | None
    change_summary: str
    cause_quote: str | None
    approved_at: str | None
    # True when a queued revision has no workflow progress for over 10 min:
    # Retry is offered, as for a failed one (serializers.revision_is_stuck_queued).
    stuck_queued: bool


class CandidateOut(BaseModel):
    id: str
    project_id: str
    title: str
    idea: str
    position: int
    latest_ready_revision_id: str | None
    revisions: list[RevisionSummaryOut]


class ScriptLineOut(BaseModel):
    id: str
    written: str
    spoken: str
    start_ms: int
    end_ms: int
    scene_id: str
    claim_ids: list[str]


class SceneOut(BaseModel):
    id: str
    title: str
    start_ms: int
    end_ms: int
    showing: str
    simplifies: str


class CueOut(BaseModel):
    start_ms: int
    end_ms: int
    text: str


class RemarkOut(BaseModel):
    id: str
    revision_id: str
    at_ms: int
    text: str
    short: str
    panel: str | None
    capture_id: str | None


class RemarkTargetOut(BaseModel):
    """What one remark named (ADR 0020): the remark_targets artifact entry."""

    id: str
    at_ms: int
    quote: str
    short: str
    panel: str | None
    kind: str
    line_ids: list[str]
    # "quote" (the quote names sentences), "time" (the pin decides),
    # "whole" (the whole video) or "" (a words remark).
    target: str


class VoiceOut(BaseModel):
    model: str = ""
    voice: str = ""


class CheckOut(BaseModel):
    code: str
    label: str
    status: Literal["pass", "warn", "fail"]
    detail: str


class RevisionOut(RevisionSummaryOut):
    title: str
    mental_object: MentalObjectOut
    video_url: str | None
    poster_url: str | None
    srt_url: str | None
    vtt_url: str | None
    script: list[ScriptLineOut]
    scenes: list[SceneOut]
    cues: list[CueOut]
    claims: list[ClaimOut]
    remarks: list[RemarkOut]
    remark_targets: list[RemarkTargetOut]
    voice: VoiceOut
    checks: list[CheckOut]
    render_sha256: str | None


class CardOut(BaseModel):
    id: str
    kind: Literal[
        "question",
        "candidate_gallery",
        "evidence",
        "change_to_approve",
        "work_row",
        "idea",
        "fallback",
    ]
    version: Literal[1]
    project_id: str | None
    state: Literal["open", "answered", "dismissed", "invalid"]
    payload: dict[str, Any]
    answer: dict[str, Any] | None
    created_at: str


class TranscriptionStatusOut(BaseModel):
    state: Literal["pending", "running", "done", "failed"]
    progress: float | None
    #: One-line reason when the capture's transcription job failed.
    failure: str | None = None


class MessageOut(BaseModel):
    id: str
    role: Literal["owner", "director"]
    project_id: str | None
    text: str
    capture_id: str | None
    spoken_ms: int | None
    transcription: TranscriptionStatusOut | None
    cards: list[CardOut]
    created_at: str


class ArtifactOut(BaseModel):
    id: str
    project_id: str | None
    kind: str
    title: str
    mime_type: str | None
    content: dict[str, Any] | None
    media_url: str | None
    sha256: str | None
    created_at: str
