"""ORM models for transcripts, jobs, research, revisions, events, publishing, settings, guidance."""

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
    UniqueConstraint,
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


class Transcript(Base):
    __tablename__ = "transcript"
    __table_args__ = (
        CheckConstraint(
            "variant IN ('raw', 'cleaned', 'interpretation')",
            name="ck_transcript_variant",
        ),
        CheckConstraint(
            "state IN ('pending', 'running', 'done', 'failed')",
            name="ck_transcript_state",
        ),
        Index("ix_transcript_capture_variant", "capture_id", "variant"),
        Index("ix_transcript_search_tsv", "search_tsv", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    capture_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("capture.id", ondelete="CASCADE")
    )
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("message.id", ondelete="SET NULL"), default=None
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="SET NULL"), default=None
    )
    variant: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(16), default="pending")
    text: Mapped[str] = mapped_column(Text, default="")
    words: Mapped[list | None] = mapped_column(JSONB, default=None)
    model: Mapped[str | None] = mapped_column(String(128), default=None)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    search_tsv: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('english', coalesce(text, ''))", persisted=True),
    )


class JobOutbox(Base):
    __tablename__ = "job_outbox"
    __table_args__ = (
        CheckConstraint(
            "job_type IN ('start_transcription', 'start_explore', 'start_produce', "
            "'start_revise', 'stop_task', 'retry_task', 'card_answered', 'retry_revision', "
            "'stop_revision')",
            name="ck_job_outbox_type",
        ),
        CheckConstraint(
            "state IN ('pending', 'dispatched', 'done', 'failed')",
            name="ck_job_outbox_state",
        ),
        Index(
            "ix_job_outbox_pending",
            "created_at",
            postgresql_where=text("state = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    job_type: Mapped[str] = mapped_column(String(32))
    target_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, default=None)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    state: Mapped[str] = mapped_column(String(16), default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Source(Base):
    __tablename__ = "source"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="CASCADE"), default=None
    )
    title: Mapped[str] = mapped_column(String(512))
    url: Mapped[str] = mapped_column(Text)
    content_text: Mapped[str] = mapped_column(Text, default="")
    sha256: Mapped[str | None] = mapped_column(String(64), default=None)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Claim(Base):
    __tablename__ = "claim"
    __table_args__ = (
        CheckConstraint(
            "status IN ('sourced', 'assumed', 'disputed', 'measured', 'derived')",
            name="ck_claim_status",
        ),
        Index("ix_claim_project", "project_id"),
        Index("ix_claim_search_tsv", "search_tsv", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="CASCADE")
    )
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("source.id", ondelete="SET NULL"), default=None
    )
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="assumed")
    quote: Mapped[str | None] = mapped_column(Text, default=None)
    quote_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    locator: Mapped[str | None] = mapped_column(String(512), default=None)
    #: The exact subject the claim is about (paper/model/version); NULL on
    #: old rows reads as "unscoped".
    subject: Mapped[str | None] = mapped_column(Text, default=None)
    #: What the claim's numbers count (parameters, rows, layers, an index
    #: basis); NULL when the claim records no unit.
    unit: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    search_tsv: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('english', coalesce(text, '') || ' ' || coalesce(quote, ''))",
            persisted=True,
        ),
    )


class Candidate(Base):
    __tablename__ = "candidate"
    __table_args__ = (Index("ix_candidate_project_pos", "project_id", "position", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="CASCADE")
    )
    title: Mapped[str] = mapped_column(String(255))
    idea: Mapped[str] = mapped_column(Text, default="")
    position: Mapped[int] = mapped_column(Integer, default=0)
    latest_ready_revision_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "revision.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_candidate_latest_ready",
        ),
        default=None,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Revision(Base):
    __tablename__ = "revision"
    __table_args__ = (
        UniqueConstraint("candidate_id", "number", name="uq_revision_candidate_number"),
        CheckConstraint(
            "state IN ('queued', 'scripting', 'voicing', 'animating', "
            "'rendering', 'checking', 'ready', 'failed')",
            name="ck_revision_state",
        ),
        CheckConstraint(
            "progress IS NULL OR (progress >= 0.0 AND progress <= 1.0)",
            name="ck_revision_progress",
        ),
        Index("ix_revision_candidate_num", "candidate_id", "number"),
        Index(
            "ix_revision_in_flight",
            "state",
            "updated_at",
            postgresql_where=text("state NOT IN ('ready', 'failed')"),
        ),
        Index("ix_revision_search_tsv", "search_tsv", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    candidate_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("candidate.id", ondelete="CASCADE")
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="CASCADE")
    )
    number: Mapped[int] = mapped_column(Integer)
    parent_ids: Mapped[list] = mapped_column(JSONB, default=list)
    branch: Mapped[bool] = mapped_column(Boolean, default=False)
    state: Mapped[str] = mapped_column(String(16), default="queued")
    progress: Mapped[float | None] = mapped_column(Float, default=None)
    detail: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str | None] = mapped_column(Text, default=None)
    duration_ms: Mapped[int | None] = mapped_column(Integer, default=None)
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    change_summary: Mapped[str] = mapped_column(Text, default="")
    cause_quote: Mapped[str | None] = mapped_column(Text, default=None)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    title: Mapped[str] = mapped_column(String(255), default="")
    mental_object: Mapped[dict] = mapped_column(JSONB, default=dict)
    video_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("artifact.id", ondelete="SET NULL"), default=None
    )
    poster_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("artifact.id", ondelete="SET NULL"), default=None
    )
    srt_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("artifact.id", ondelete="SET NULL"), default=None
    )
    vtt_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("artifact.id", ondelete="SET NULL"), default=None
    )
    script: Mapped[list] = mapped_column(JSONB, default=list)
    scenes: Mapped[list] = mapped_column(JSONB, default=list)
    cues: Mapped[list] = mapped_column(JSONB, default=list)
    claim_ids: Mapped[list] = mapped_column(JSONB, default=list)
    voice: Mapped[dict] = mapped_column(JSONB, default=dict)
    checks: Mapped[list] = mapped_column(JSONB, default=list)
    render_sha256: Mapped[str | None] = mapped_column(String(64), default=None)
    guidance_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("guidance_version.id", ondelete="SET NULL"), default=None
    )
    script_text: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    search_tsv: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('english', coalesce(title, '') || ' ' || coalesce(script_text, ''))",
            persisted=True,
        ),
    )


class Remark(Base):
    __tablename__ = "remark"
    __table_args__ = (Index("ix_remark_revision_at", "revision_id", "at_ms"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    revision_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("revision.id", ondelete="CASCADE")
    )
    capture_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("capture.id", ondelete="SET NULL"), default=None
    )
    at_ms: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    short: Mapped[str] = mapped_column(String(128))
    panel: Mapped[str | None] = mapped_column(String(64), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Event(Base):
    __tablename__ = "event"
    __table_args__ = (
        CheckConstraint(
            "name IN ('message.created', 'message.updated', 'project.updated', "
            "'task.updated', 'revision.updated', 'card.updated', 'capture.updated', "
            "'publish.updated')",
            name="ck_event_name",
        ),
    )

    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(64))
    project_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, default=None)
    entity_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Approval(Base):
    __tablename__ = "approval"
    __table_args__ = (
        CheckConstraint(
            "state IN ('active', 'invalidated', 'consumed', 'revoked')",
            name="ck_approval_state",
        ),
        Index(
            "ix_approval_active",
            "revision_id",
            postgresql_where=text("state = 'active'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    revision_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("revision.id", ondelete="CASCADE")
    )
    render_sha256: Mapped[str] = mapped_column(String(64))
    intent_digest: Mapped[str] = mapped_column(String(64))
    intent: Mapped[dict] = mapped_column(JSONB, default=dict)
    state: Mapped[str] = mapped_column(String(16), default="active")
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    invalidated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class PublishOperation(Base):
    __tablename__ = "publish_operation"
    __table_args__ = (
        CheckConstraint(
            "state IN ('draft', 'requested', 'uploading', 'processing', 'processed', "
            "'published', 'scheduled', 'failed', 'unknown')",
            name="ck_publish_operation_state",
        ),
        Index("ix_publish_project_state", "project_id", "state"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    revision_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("revision.id", ondelete="CASCADE")
    )
    approval_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("approval.id", ondelete="RESTRICT"), default=None
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="CASCADE")
    )
    state: Mapped[str] = mapped_column(String(32), default="draft")
    intent: Mapped[dict] = mapped_column(JSONB, default=dict)
    intent_digest: Mapped[str | None] = mapped_column(String(64), default=None)
    youtube_video_id: Mapped[str | None] = mapped_column(String(64), default=None)
    youtube_url: Mapped[str | None] = mapped_column(Text, default=None)
    playlist_ids: Mapped[list] = mapped_column(JSONB, default=list)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    #: Publisher lease (ADR 0009 / migration 0004): the holder identity and
    #: the expiry in epoch seconds on the *database* clock, so an application
    #: clock jump cannot steal or extend a lease.
    lease_holder: Mapped[str | None] = mapped_column(Text, default=None)
    lease_expires_at: Mapped[float | None] = mapped_column(Float, default=None)
    #: Compare-and-set version of the state document (see PostgresOperationStore).
    version: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    #: The resumable publisher state document (OperationState.to_dict()).
    state_doc: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    #: The owner asked to continue a halted upload (migration 0006).
    resume_requested: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    #: No runner takes the row before this time: claim guard and retry pause.
    not_before: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))


class PublishDraft(Base):
    """The publish fields the owner last saved, one row per revision (migration 0006)."""

    __tablename__ = "publish_draft"

    revision_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("revision.id", ondelete="CASCADE", name="fk_publish_draft_revision"),
        primary_key=True,
    )
    fields: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=text("now()")
    )


class PublishClaim(Base):
    """One-upload-per-approval registry (migration 0004).

    Claims used to be synthetic ``publish_operation`` rows; they polluted the
    Publishing/Library pages. A row is either a *digest claim* (channel_id and
    render_sha256 both NULL, unique on ``intent_digest``) or a *render claim*
    (both set, unique on ``(channel_id, render_sha256)`` unless the approved
    intent allows a duplicate render). ``video_id``/``completed`` record the
    produced video so a lost operation state cannot re-upload as if nothing
    existed. ``project_id`` cascades with the project the publish belonged to.
    """

    __tablename__ = "publish_claim"
    __table_args__ = (
        CheckConstraint(
            "(channel_id IS NULL AND render_sha256 IS NULL)"
            " OR (channel_id IS NOT NULL AND render_sha256 IS NOT NULL)",
            name="ck_publish_claim_shape",
        ),
        Index(
            "uq_publish_claim_digest",
            "intent_digest",
            unique=True,
            postgresql_where=text("channel_id IS NULL AND render_sha256 IS NULL"),
        ),
        Index(
            "uq_publish_claim_render",
            "channel_id",
            "render_sha256",
            unique=True,
            postgresql_where=text("channel_id IS NOT NULL AND render_sha256 IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="CASCADE")
    )
    intent_digest: Mapped[str] = mapped_column(String(64))
    channel_id: Mapped[str | None] = mapped_column(String(64), default=None)
    render_sha256: Mapped[str | None] = mapped_column(String(64), default=None)
    operation_id: Mapped[str] = mapped_column(Text)
    video_id: Mapped[str | None] = mapped_column(String(64), default=None)
    youtube_url: Mapped[str | None] = mapped_column(Text, default=None)
    completed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    claimed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
