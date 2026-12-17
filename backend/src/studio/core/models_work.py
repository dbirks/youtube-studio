"""ORM models for projects, runs, tasks, messages, cards, artifacts, transcripts, and outbox."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from studio.models import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _new_id() -> uuid.UUID:
    return uuid.uuid4()


class Project(Base):
    __tablename__ = "project"
    __table_args__ = (
        CheckConstraint(
            "state IN ('researching', 'producing', 'ready', 'idle', 'archived')",
            name="ck_project_state",
        ),
        Index(
            "ix_project_active_updated",
            "updated_at",
            postgresql_where=text("state <> 'archived'"),
            postgresql_include=["slug", "title", "state", "needs_you"],
        ),
        Index(
            "ix_project_needs_you",
            "updated_at",
            postgresql_where=text("needs_you = true"),
        ),
        Index("ix_project_search_tsv", "search_tsv", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    slug: Mapped[str] = mapped_column(String(128), unique=True)
    title: Mapped[str] = mapped_column(String(255))
    goal: Mapped[str] = mapped_column(Text, default="")
    state: Mapped[str] = mapped_column(String(32), default="idle")
    status_line: Mapped[str] = mapped_column(String(512), default="")
    needs_you: Mapped[bool] = mapped_column(Boolean, default=False)
    suggested_revision_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("revision.id", ondelete="SET NULL", use_alter=True, name="fk_project_suggested"),
        default=None,
    )
    suggestion: Mapped[str | None] = mapped_column(Text, default=None)
    playlist: Mapped[str | None] = mapped_column(String(255), default=None)
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    search_tsv: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('english', coalesce(title, '') || ' ' || coalesce(goal, ''))",
            persisted=True,
        ),
    )


class Run(Base):
    __tablename__ = "run"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('transcribe', 'triage', 'explore', 'produce', 'revise', 'more', 'combine')",
            name="ck_run_kind",
        ),
        CheckConstraint(
            "state IN ('queued', 'running', 'done', 'failed', 'cancelled')",
            name="ck_run_state",
        ),
        Index(
            "ix_run_active",
            "state",
            "created_at",
            postgresql_where=text("state IN ('queued', 'running')"),
        ),
        Index("ix_run_project_created", "project_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="CASCADE"), default=None
    )
    kind: Mapped[str] = mapped_column(String(32), default="explore")
    state: Mapped[str] = mapped_column(String(16), default="queued")
    note: Mapped[str | None] = mapped_column(Text, default=None)
    workflow_id: Mapped[str | None] = mapped_column(String(255), unique=True, default=None)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Task(Base):
    __tablename__ = "task"
    __table_args__ = (
        CheckConstraint(
            "state IN ('queued', 'running', 'done', 'failed', 'cancelled')",
            name="ck_task_state",
        ),
        CheckConstraint(
            "progress IS NULL OR (progress >= 0.0 AND progress <= 1.0)",
            name="ck_task_progress",
        ),
        Index(
            "ix_task_active",
            "state",
            "created_at",
            postgresql_where=text("state IN ('queued', 'running')"),
            postgresql_include=["project_id", "title", "progress"],
        ),
        Index(
            "ix_task_project_created",
            "project_id",
            "created_at",
            postgresql_where=text("project_id IS NOT NULL"),
        ),
        Index("ix_task_run_id", "run_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("run.id", ondelete="CASCADE"))
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="CASCADE"), default=None
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("task.id", ondelete="SET NULL"), default=None
    )
    title: Mapped[str] = mapped_column(String(255))
    goal: Mapped[str] = mapped_column(Text, default="")
    capabilities: Mapped[list] = mapped_column(JSONB, default=list)
    state: Mapped[str] = mapped_column(String(16), default="queued")
    progress: Mapped[float | None] = mapped_column(Float, default=None)
    detail: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str | None] = mapped_column(Text, default=None)
    workflow_id: Mapped[str | None] = mapped_column(String(255), default=None)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Message(Base):
    __tablename__ = "message"
    __table_args__ = (
        CheckConstraint("role IN ('owner', 'director')", name="ck_message_role"),
        CheckConstraint(
            "transcription_state IS NULL OR "
            "transcription_state IN ('pending', 'running', 'done', 'failed')",
            name="ck_message_transcription_state",
        ),
        CheckConstraint(
            "transcription_progress IS NULL OR "
            "(transcription_progress >= 0.0 AND transcription_progress <= 1.0)",
            name="ck_message_transcription_progress",
        ),
        Index("ix_message_created_id", "created_at", "id"),
        Index(
            "ix_message_project_created",
            "project_id",
            "created_at",
            "id",
            postgresql_where=text("project_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    role: Mapped[str] = mapped_column(String(16))
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="SET NULL"), default=None
    )
    text: Mapped[str] = mapped_column(Text, default="")
    capture_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("capture.id", ondelete="SET NULL"), default=None
    )
    spoken_ms: Mapped[int | None] = mapped_column(Integer, default=None)
    transcription_state: Mapped[str | None] = mapped_column(String(16), default=None)
    transcription_progress: Mapped[float | None] = mapped_column(Float, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Card(Base):
    __tablename__ = "card"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('question', 'candidate_gallery', 'evidence', "
            "'change_to_approve', 'work_row', 'idea', 'fallback')",
            name="ck_card_kind",
        ),
        CheckConstraint(
            "state IN ('open', 'answered', 'dismissed', 'invalid')",
            name="ck_card_state",
        ),
        Index(
            "ix_card_open_kind",
            "kind",
            "created_at",
            postgresql_where=text("state = 'open'"),
            postgresql_include=["project_id", "state"],
        ),
        Index(
            "ix_card_project_created",
            "project_id",
            "created_at",
            postgresql_where=text("project_id IS NOT NULL"),
        ),
        Index(
            "ix_card_message_id",
            "message_id",
            postgresql_where=text("message_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("message.id", ondelete="SET NULL"), default=None
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="CASCADE"), default=None
    )
    kind: Mapped[str] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer, default=1)
    state: Mapped[str] = mapped_column(String(16), default="open")
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    answer: Mapped[dict | None] = mapped_column(JSONB, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Artifact(Base):
    __tablename__ = "artifact"
    __table_args__ = (
        CheckConstraint("content IS NOT NULL OR path IS NOT NULL", name="ck_artifact_body"),
        Index("ix_artifact_project_kind", "project_id", "kind", "created_at"),
        Index("ix_artifact_search_tsv", "search_tsv", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="CASCADE"), default=None
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("run.id", ondelete="SET NULL"), default=None
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("task.id", ondelete="SET NULL"), default=None
    )
    revision_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("revision.id", ondelete="SET NULL", use_alter=True, name="fk_artifact_revision"),
        default=None,
    )
    kind: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(255), default="")
    mime_type: Mapped[str | None] = mapped_column(String(128), default=None)
    content: Mapped[dict | None] = mapped_column(JSONB, default=None)
    path: Mapped[str | None] = mapped_column(String(512), default=None)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)
    sha256: Mapped[str | None] = mapped_column(String(64), default=None)
    search_text: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    search_tsv: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('english', coalesce(title, '') || ' ' || coalesce(search_text, ''))",
            persisted=True,
        ),
    )
