"""Narration takes (owner's own voice) and the narration.updated event.

Contract: docs/contracts/app.md, "Narration in the owner's own voice".

- ``narration_take``: one row per recorded take. The take row is also the
  durable check queue: ``check_state`` (pending -> running -> done/failed)
  drives the background word-check runner, so a server restart during a
  check loses nothing. ``state`` is the contract-facing state
  (checking/ok/differs/failed).
- ``narration_choice``: the owner's chosen take per segment (NULL take_id =
  back to the synthetic voice).
- ``narration_build``: the revision a narration build produced, if any.
- ``event``: the name constraint gains ``narration.updated``.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-18

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_EVENT_NAMES_OLD = (
    "'message.created', 'message.updated', 'project.updated', "
    "'task.updated', 'revision.updated', 'card.updated', 'capture.updated', "
    "'publish.updated'"
)


def upgrade() -> None:
    op.create_table(
        "narration_take",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("revision_id", sa.Uuid(), nullable=False),
        sa.Column("segment_id", sa.String(128), nullable=False),
        sa.Column("capture_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="checking"),
        sa.Column("check_state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("heard", sa.Text(), nullable=True),
        sa.Column(
            "differences",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("check_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("check_last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["revision_id"], ["revision.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["capture_id"], ["capture.id"], ondelete="CASCADE"),
        sa.CheckConstraint(
            "state IN ('checking', 'ok', 'differs', 'failed')", name="ck_narration_take_state"
        ),
        sa.CheckConstraint(
            "check_state IN ('pending', 'running', 'done', 'failed')",
            name="ck_narration_take_check_state",
        ),
        sa.UniqueConstraint("capture_id", name="uq_narration_take_capture"),
    )
    op.create_index(
        "ix_narration_take_revision_segment", "narration_take", ["revision_id", "segment_id"]
    )
    op.create_index(
        "ix_narration_take_pending_check",
        "narration_take",
        ["created_at"],
        postgresql_where=sa.text("check_state = 'pending'"),
    )

    op.create_table(
        "narration_choice",
        sa.Column("revision_id", sa.Uuid(), primary_key=True),
        sa.Column("segment_id", sa.String(128), primary_key=True),
        sa.Column("take_id", sa.Uuid(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["revision_id"], ["revision.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["take_id"], ["narration_take.id"], ondelete="SET NULL"),
    )

    op.create_table(
        "narration_build",
        sa.Column("revision_id", sa.Uuid(), primary_key=True),
        sa.Column("result_revision_id", sa.Uuid(), nullable=True),
        sa.Column(
            "built_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["revision_id"], ["revision.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["result_revision_id"], ["revision.id"], ondelete="SET NULL"),
    )

    op.drop_constraint("ck_event_name", "event", type_="check")
    op.create_check_constraint(
        "ck_event_name",
        "event",
        f"name IN ({_EVENT_NAMES_OLD}, 'narration.updated')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_event_name", "event", type_="check")
    op.create_check_constraint("ck_event_name", "event", f"name IN ({_EVENT_NAMES_OLD})")
    op.drop_table("narration_build")
    op.drop_table("narration_choice")
    op.drop_index("ix_narration_take_pending_check", table_name="narration_take")
    op.drop_index("ix_narration_take_revision_segment", table_name="narration_take")
    op.drop_table("narration_take")
