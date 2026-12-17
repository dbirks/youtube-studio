"""ORM models for settings and editorial guidance, plus unified exports."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from studio.core.models_content import (
    Approval,
    Candidate,
    Claim,
    Event,
    JobOutbox,
    PublishOperation,
    Remark,
    Revision,
    Source,
    Transcript,
)
from studio.core.models_work import Artifact, Card, Message, Project, Run, Task
from studio.models import Base

PROJECT_STATES = ("researching", "producing", "ready", "idle", "archived")
RUN_KINDS = ("transcribe", "triage", "explore", "produce", "revise", "more", "combine")
RUN_STATES = ("queued", "running", "done", "failed", "cancelled")
TASK_STATES = ("queued", "running", "done", "failed", "cancelled")
MESSAGE_ROLES = ("owner", "director")
TRANSCRIPTION_STATES = ("pending", "running", "done", "failed")
CARD_KINDS = (
    "question",
    "candidate_gallery",
    "evidence",
    "change_to_approve",
    "work_row",
    "idea",
    "fallback",
)
CARD_STATES = ("open", "answered", "dismissed", "invalid")
CLAIM_STATUSES = ("sourced", "assumed", "disputed", "measured")
REVISION_STATES = (
    "queued",
    "scripting",
    "voicing",
    "animating",
    "rendering",
    "checking",
    "ready",
    "failed",
)
TRANSCRIPT_VARIANTS = ("raw", "cleaned", "interpretation")
EVENT_NAMES = (
    "message.created",
    "message.updated",
    "project.updated",
    "task.updated",
    "revision.updated",
    "card.updated",
    "capture.updated",
    "publish.updated",
    "narration.updated",
)
APPROVAL_STATES = ("active", "invalidated", "consumed", "revoked")
PUBLISH_STATES = (
    "draft",
    "requested",
    "uploading",
    "processing",
    "processed",
    "published",
    "scheduled",
    "failed",
    "unknown",
)
SETTING_SECTIONS = ("voices", "models", "proactive", "limits", "channel")
GUIDANCE_KINDS = ("teaching_guide", "visual_guide", "pronunciation_glossary")
GUIDANCE_PROPOSAL_STATES = ("pending", "accepted", "rejected", "project_only")
JOB_TYPES = (
    "start_transcription",
    "start_explore",
    "start_produce",
    "start_revise",
    "stop_task",
    "retry_task",
)
JOB_OUTBOX_STATES = ("pending", "dispatched", "done", "failed")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _new_id() -> uuid.UUID:
    return uuid.uuid4()


class Setting(Base):
    __tablename__ = "setting"
    __table_args__ = (
        CheckConstraint(
            "section IN ('voices', 'models', 'proactive', 'limits', 'channel')",
            name="ck_setting_section",
        ),
    )

    section: Mapped[str] = mapped_column(String(32), primary_key=True)
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
    secrets: Mapped[dict] = mapped_column(JSONB, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class GuidanceVersion(Base):
    __tablename__ = "guidance_version"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    version: Mapped[int] = mapped_column(Integer, unique=True)
    teaching_guide: Mapped[str] = mapped_column(Text, default="")
    visual_guide: Mapped[str] = mapped_column(Text, default="")
    pronunciation_glossary: Mapped[dict] = mapped_column(JSONB, default=dict)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class GuidanceProposal(Base):
    __tablename__ = "guidance_proposal"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('teaching_guide', 'visual_guide', 'pronunciation_glossary')",
            name="ck_guidance_proposal_kind",
        ),
        CheckConstraint(
            "state IN ('pending', 'accepted', 'rejected', 'project_only')",
            name="ck_guidance_proposal_state",
        ),
        Index(
            "ix_guidance_proposal_pending",
            "created_at",
            postgresql_where=text("state = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="SET NULL"), default=None
    )
    base_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("guidance_version.id", ondelete="SET NULL"), default=None
    )
    applied_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("guidance_version.id", ondelete="SET NULL"), default=None
    )
    kind: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(255))
    reason: Mapped[str] = mapped_column(Text, default="")
    diff_text: Mapped[str] = mapped_column(Text, default="")
    proposed_content: Mapped[dict] = mapped_column(JSONB, default=dict)
    evidence: Mapped[list] = mapped_column(JSONB, default=list)
    state: Mapped[str] = mapped_column(String(24), default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


__all__ = [
    "APPROVAL_STATES",
    "Approval",
    "Artifact",
    "CARD_KINDS",
    "CARD_STATES",
    "CLAIM_STATUSES",
    "Candidate",
    "Card",
    "Claim",
    "EVENT_NAMES",
    "Event",
    "GUIDANCE_KINDS",
    "GUIDANCE_PROPOSAL_STATES",
    "GuidanceProposal",
    "GuidanceVersion",
    "JOB_OUTBOX_STATES",
    "JOB_TYPES",
    "JobOutbox",
    "MESSAGE_ROLES",
    "Message",
    "PROJECT_STATES",
    "PUBLISH_STATES",
    "Project",
    "PublishOperation",
    "REVISION_STATES",
    "RUN_KINDS",
    "RUN_STATES",
    "Remark",
    "Revision",
    "Run",
    "SETTING_SECTIONS",
    "Setting",
    "Source",
    "TASK_STATES",
    "TRANSCRIPTION_STATES",
    "TRANSCRIPT_VARIANTS",
    "Task",
    "Transcript",
]
