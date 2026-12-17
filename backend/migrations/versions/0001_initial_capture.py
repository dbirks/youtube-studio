"""Initial capture schema.

Revision ID: 0001
Revises:
Create Date: 2026-12-16

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "capture",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="recording"),
        sa.Column("mime_type", sa.String(128), nullable=False),
        sa.Column("device_label", sa.String(255), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finalized_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_seq", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("saved_through_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("highest_seq", sa.Integer(), nullable=False, server_default="-1"),
    )
    op.create_index("ix_capture_client_id", "capture", ["client_id"], unique=True)

    op.create_table(
        "capture_chunk",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "capture_id",
            sa.Uuid(),
            sa.ForeignKey("capture.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("segment", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("start_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("speech_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("path", sa.String(512), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("capture_id", "seq", name="uq_capture_chunk_capture_seq"),
    )

    op.create_table(
        "capture_event",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "capture_id",
            sa.Uuid(),
            sa.ForeignKey("capture.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("client_seq", sa.Integer(), nullable=False),
        sa.Column("at_ms", sa.Integer(), nullable=False),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("capture_id", "client_seq", name="uq_capture_event_capture_client_seq"),
    )

    op.create_table(
        "transcription_job",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "capture_id",
            sa.Uuid(),
            sa.ForeignKey("capture.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_transcription_job_capture_id", "transcription_job", ["capture_id"], unique=True
    )


def downgrade() -> None:
    op.drop_table("transcription_job")
    op.drop_table("capture_event")
    op.drop_table("capture_chunk")
    op.drop_table("capture")
