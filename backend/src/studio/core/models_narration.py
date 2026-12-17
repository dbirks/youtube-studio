"""ORM models for narration takes in the owner's own voice (migration 0005).

Contract: docs/contracts/app.md, "Narration in the owner's own voice". A take
is a finalized capture of kind ``narration`` bound to one script segment of a
revision. The take row doubles as the durable word-check queue: ``check_state``
drives the background runner (pending -> running -> done/failed), so a restart
during a check cannot lose it, while ``state`` is the contract-facing state
(``checking``/``ok``/``differs``/``failed``).
"""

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
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from studio.models import Base

NARRATION_TAKE_STATES = ("checking", "ok", "differs", "failed")
NARRATION_CHECK_STATES = ("pending", "running", "done", "failed")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _new_id() -> uuid.UUID:
    return uuid.uuid4()


class NarrationTake(Base):
    __tablename__ = "narration_take"
    __table_args__ = (
        UniqueConstraint("capture_id", name="uq_narration_take_capture"),
        CheckConstraint(
            "state IN ('checking', 'ok', 'differs', 'failed')",
            name="ck_narration_take_state",
        ),
        CheckConstraint(
            "check_state IN ('pending', 'running', 'done', 'failed')",
            name="ck_narration_take_check_state",
        ),
        Index("ix_narration_take_revision_segment", "revision_id", "segment_id"),
        Index(
            "ix_narration_take_pending_check",
            "created_at",
            postgresql_where=text("check_state = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    revision_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("revision.id", ondelete="CASCADE")
    )
    segment_id: Mapped[str] = mapped_column(String(128))
    #: The capture is globally unique per take: the same capture posted again
    #: returns the same take (contract).
    capture_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("capture.id", ondelete="CASCADE"), unique=True
    )
    state: Mapped[str] = mapped_column(String(16), default="checking")
    #: Durable background word-check queue state (independent of ``state``).
    check_state: Mapped[str] = mapped_column(String(16), default="pending")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    #: What the recogniser heard, once the check finished.
    heard: Mapped[str | None] = mapped_column(Text, default=None)
    #: Contract shape: [{"expected": str|null, "heard": str|null}, ...].
    differences: Mapped[list] = mapped_column(JSONB, default=list)
    problem: Mapped[str | None] = mapped_column(Text, default=None)
    check_attempts: Mapped[int] = mapped_column(Integer, default=0)
    check_last_error: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class NarrationChoice(Base):
    """The owner's chosen take per segment; NULL ``take_id`` means the
    synthetic voice plays for that segment."""

    __tablename__ = "narration_choice"

    revision_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("revision.id", ondelete="CASCADE"), primary_key=True
    )
    segment_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    take_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("narration_take.id", ondelete="SET NULL"), default=None
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class NarrationBuild(Base):
    """The revision a narration build produced for a source revision."""

    __tablename__ = "narration_build"

    revision_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("revision.id", ondelete="CASCADE"), primary_key=True
    )
    result_revision_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("revision.id", ondelete="SET NULL"), default=None
    )
    built_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


__all__ = [
    "NARRATION_CHECK_STATES",
    "NARRATION_TAKE_STATES",
    "NarrationBuild",
    "NarrationChoice",
    "NarrationTake",
]
