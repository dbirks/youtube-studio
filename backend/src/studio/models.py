"""Database tables for durable voice capture.

Tables: capture, capture_chunk, capture_event, transcription_job.
See docs/contracts/capture-api.md for the HTTP contract these back.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

CAPTURE_STATES = ("recording", "processing", "finalized", "no_speech", "discarded")
# "narration" recordings are owner-voiced takes (docs/contracts/app.md,
# "Narration in the owner's own voice"); they never become messages or director runs.
CAPTURE_KINDS = ("note", "review", "narration")
EVENT_TYPES = (
    "candidate",
    "revision",
    "playhead",
    "scene",
    "play",
    "pause",
    "seek",
    "panel",
    "card",
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _new_id() -> uuid.UUID:
    return uuid.uuid4()


class Base(DeclarativeBase):
    pass


class Capture(Base):
    __tablename__ = "capture"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    client_id: Mapped[uuid.UUID] = mapped_column(Uuid, unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(16), default="recording")
    mime_type: Mapped[str] = mapped_column(String(128))
    device_label: Mapped[str | None] = mapped_column(String(255), default=None)

    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)

    # Progress over stored chunks. next_seq is the lowest seq not in the contiguous
    # run from 0; saved_through_ms covers only that contiguous run; highest_seq is
    # the largest stored seq (or -1 when no chunks are stored).
    next_seq: Mapped[int] = mapped_column(Integer, default=0)
    saved_through_ms: Mapped[int] = mapped_column(Integer, default=0)
    highest_seq: Mapped[int] = mapped_column(Integer, default=-1)

    audio_problem: Mapped[dict | None] = mapped_column(JSONB, default=None)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    join_attempts: Mapped[int] = mapped_column(Integer, default=0)
    join_last_error: Mapped[str | None] = mapped_column(Text, default=None)
    accept_gaps: Mapped[bool] = mapped_column(Boolean, default=False)
    finalize_last_seq: Mapped[int | None] = mapped_column(Integer, default=None)


class CaptureChunk(Base):
    __tablename__ = "capture_chunk"
    __table_args__ = (UniqueConstraint("capture_id", "seq", name="uq_capture_chunk_capture_seq"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    capture_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("capture.id", ondelete="CASCADE")
    )
    seq: Mapped[int] = mapped_column(Integer)
    segment: Mapped[int] = mapped_column(Integer, default=0)
    start_ms: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    speech_ms: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    #: Storage path relative to the media dir; always derived from server ids, never client strings.
    path: Mapped[str] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class CaptureEvent(Base):
    __tablename__ = "capture_event"
    __table_args__ = (
        UniqueConstraint("capture_id", "client_seq", name="uq_capture_event_capture_client_seq"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    capture_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("capture.id", ondelete="CASCADE")
    )
    client_seq: Mapped[int] = mapped_column(Integer)
    at_ms: Mapped[int] = mapped_column(Integer)
    type: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class TranscriptionJob(Base):
    __tablename__ = "transcription_job"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_id)
    capture_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("capture.id", ondelete="CASCADE"), unique=True, index=True
    )
    state: Mapped[str] = mapped_column(String(16), default="pending")
    #: One-line summary of why a ``failed`` job failed (first line of the
    #: exception); null in every other state. Shown to the owner next to the
    #: note's "Try again".
    failure: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
