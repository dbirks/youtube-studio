"""Add processing state tracking, audio_problem, purged_at, nullable speech_ms.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-16

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("capture", sa.Column("audio_problem", postgresql.JSONB(), nullable=True))
    op.add_column("capture", sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "capture",
        sa.Column("join_attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("capture", sa.Column("join_last_error", sa.Text(), nullable=True))
    op.add_column(
        "capture",
        sa.Column("accept_gaps", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column("capture", sa.Column("finalize_last_seq", sa.Integer(), nullable=True))

    op.alter_column(
        "capture_chunk",
        "speech_ms",
        existing_type=sa.Integer(),
        nullable=True,
        server_default=None,
    )


def downgrade() -> None:
    op.alter_column(
        "capture_chunk",
        "speech_ms",
        existing_type=sa.Integer(),
        nullable=False,
        server_default="0",
    )
    op.drop_column("capture", "finalize_last_seq")
    op.drop_column("capture", "accept_gaps")
    op.drop_column("capture", "join_last_error")
    op.drop_column("capture", "join_attempts")
    op.drop_column("capture", "purged_at")
    op.drop_column("capture", "audio_problem")
