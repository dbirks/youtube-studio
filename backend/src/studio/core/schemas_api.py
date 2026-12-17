"""Endpoint request and response schemas for studio.core."""

from typing import Any, Literal

from pydantic import BaseModel, Field

from studio.core.schemas import (
    ArtifactOut,
    CandidateOut,
    CardOut,
    MessageOut,
    ProjectOut,
    TaskOut,
)


class ActivityOut(BaseModel):
    """One piece of work the studio is doing right now (services/shell.py)."""

    kind: Literal["task", "transcription", "phase"]
    id: str
    label: str
    detail: str = ""
    state: str
    started_at: str | None
    project_id: str | None
    project_title: str | None
    task_id: str | None
    progress: float | None


class ShellResponse(BaseModel):
    badge: int
    active_projects: list[ProjectOut]
    running_tasks: int
    #: The single "what is running" list the header, panel and sidebar read.
    activity: list[ActivityOut] = []
    #: Honest expectation from finished runs of this studio, else null.
    expectation: str | None = None


class ReadyProjectOut(BaseModel):
    project: ProjectOut
    candidates: list[CandidateOut]


class BannerOut(BaseModel):
    code: str
    text: str


class HomeResponse(BaseModel):
    ready: ReadyProjectOut | None
    questions: list[CardOut]
    ideas: list[CardOut]
    messages: list[MessageOut]
    tasks: list[TaskOut]
    banners: list[BannerOut]
    #: Same single activity list as /api/shell (one computation, two doors).
    activity: list[ActivityOut] = []
    expectation: str | None = None


class MessagesResponse(BaseModel):
    messages: list[MessageOut]
    has_more: bool


class CreateMessageRequest(BaseModel):
    text: str
    project_id: str | None = None


class ProjectsResponse(BaseModel):
    projects: list[ProjectOut]


class ProjectDetailResponse(BaseModel):
    project: ProjectOut
    candidates: list[CandidateOut]
    tasks: list[TaskOut]
    cards: list[CardOut]
    messages: list[MessageOut]
    research: list[ArtifactOut]


class RestoreRevisionRequest(BaseModel):
    as_: Literal["revision", "branch"] = Field(alias="as")

    model_config = {"populate_by_name": True}


class CombineRevisionsRequest(BaseModel):
    visuals_revision_id: str
    script_revision_id: str
    note: str | None = None


class MoreRequest(BaseModel):
    note: str


class MoreResponse(BaseModel):
    run_id: str


class CardActionRequest(BaseModel):
    intent: str
    args: dict[str, Any] = Field(default_factory=dict)


class LibraryProjectOut(BaseModel):
    id: str
    title: str
    meta: str
    poster_url: str | None
    action_label: str
    action_href: str
    action_external: bool
    category: Literal["published", "draft", "research"]


class LibraryHitOut(BaseModel):
    kind: Literal["research", "voice_note", "script", "claim"]
    project_id: str
    title: str
    before: str
    match: str
    after: str
    where: str
    revision_id: str | None = None
    candidate_id: str | None = None
    at_ms: int | None = None


class LibraryResponse(BaseModel):
    projects: list[LibraryProjectOut]
    hits: list[LibraryHitOut]
    playlists: list[str]


class SecretStatusOut(BaseModel):
    configured: bool


class SettingResponse(BaseModel):
    section: str
    data: dict[str, Any]
    secrets: dict[str, SecretStatusOut]
    updated_at: str | None


class GuidanceVersionOut(BaseModel):
    id: str
    version: int
    teaching_guide: str
    visual_guide: str
    pronunciation_glossary: dict[str, Any]
    accepted_at: str


class GuidanceProposalOut(BaseModel):
    id: str
    project_id: str | None
    base_version_id: str | None
    applied_version_id: str | None
    kind: str
    title: str
    reason: str
    diff_text: str
    proposed_content: dict[str, Any]
    evidence: list[Any]
    state: str
    created_at: str
    resolved_at: str | None


class GuidanceResponse(BaseModel):
    current: GuidanceVersionOut | None
    versions: list[GuidanceVersionOut]
    proposals: list[GuidanceProposalOut]


class GuidanceEditRequest(BaseModel):
    title: str | None = None
    diff_text: str | None = None
    proposed_content: dict[str, Any] | None = None
    apply: bool = True


class GuidanceProjectOnlyRequest(BaseModel):
    project_id: str | None = None


class GuidanceActionResponse(BaseModel):
    proposal: GuidanceProposalOut
    version: GuidanceVersionOut | None = None
