"""Add a nullable ``failure`` column to ``transcription_job``.

When a capture's transcription workflow fails (a model endpoint returned
404, the worker died mid-pipeline, ...), the failure marker keeps the
first line of the exception. The capture and message read models expose
it as a one-line ``failure`` summary so the owner sees what happened and
POST /api/captures/{id}/retry can queue the note again.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("transcription_job", sa.Column("failure", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("transcription_job", "failure")
