"""Publish drafts, the durable resume flag, and the retry clock.

- ``publish_draft``: the owner's saved publish fields per revision (the
  ``PUT /api/revisions/{id}/publish`` draft), so drafting survives a
  restart and the page can start from what the owner last typed. One row
  per revision; the fields are a JSONB document mirroring PublishFields.
- ``publish_operation.resume_requested``: the owner asked to continue a
  halted operation (``POST /api/revisions/{id}/publish/resume``). The
  durable publish runner claims such rows, calls ``PublishOperation.resume()``
  and clears the flag, so a resume that survives a server restart still
  happens exactly once.
- ``publish_operation.not_before``: the runner's claim sets it to
  ``now() + 60 s`` in the same UPDATE that claims the row, so a PUT cannot
  sneak between the claim and the run, and a crash between claim and lease
  is picked up again only after ``not_before`` passes. Mid-run failures
  retry with growing pauses stored here (5 s, 30 s, 2 min, 10 min).
- ``publish_operation.attempts``: how many retries a mid-run failure has
  been given; at most 6, then the row stops with ``needs_attention``.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-19

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "publish_draft",
        sa.Column("revision_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "fields",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revision.id"],
            ondelete="CASCADE",
            name="fk_publish_draft_revision",
        ),
    )
    op.add_column(
        "publish_operation",
        sa.Column(
            "resume_requested",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    # The claim sets not_before to now() + 60 s in the same UPDATE; mid-run
    # failures store their growing retry pause here.
    op.add_column(
        "publish_operation",
        sa.Column("not_before", sa.DateTime(timezone=True), nullable=True),
    )
    # How many retries a mid-run failure has been given (at most 6).
    op.add_column(
        "publish_operation",
        sa.Column(
            "attempts",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )


def downgrade() -> None:
    op.drop_column("publish_operation", "attempts")
    op.drop_column("publish_operation", "not_before")
    op.drop_column("publish_operation", "resume_requested")
    op.drop_table("publish_draft")
