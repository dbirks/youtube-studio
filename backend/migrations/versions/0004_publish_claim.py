"""Move publish claims out of publish_operation into publish_claim.

The publisher's claim rows used to live in ``publish_operation`` as
synthetic rows (``intent->>'kind' = 'claim'``) with states ``requested``
or ``published``; those rows polluted the Publishing/Library pages, which
must show real operations only. This revision:

- creates ``publish_claim``: one row per intent digest (digest claim) and
  one row per ``(channel_id, render_sha256)`` (render claim), each with a
  partial unique index, a video id / completion marker and the holding
  operation;
- gives ``publish_operation`` real columns for the lease (``lease_holder``,
  ``lease_expires_at`` — epoch seconds on the database clock), the save
  ``version`` and the resumable ``state_doc`` document, replacing the
  ``intent`` JSONB packing;
- migrates any existing claim rows into ``publish_claim`` (aggregated per
  digest; the ``(channel, render)`` pair of a legacy render claim is not
  recoverable from its uuid5 row id, so legacy rows keep only digest-level
  protection) and deletes them from ``publish_operation``;
- migrates any existing lease/version/state document out of ``intent``.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-17

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # --- publish_operation: real lease / version / state columns -----------
    op.add_column(
        "publish_operation",
        sa.Column("lease_holder", sa.Text(), nullable=True),
    )
    op.add_column(
        "publish_operation",
        sa.Column("lease_expires_at", sa.Float(), nullable=True),
    )
    op.add_column(
        "publish_operation",
        sa.Column(
            "version",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "publish_operation",
        sa.Column(
            "state_doc",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    # Carry any existing packed document forward (no-op on a fresh table).
    op.execute(
        """
        UPDATE publish_operation
        SET lease_holder = intent->'lease'->>'holder',
            lease_expires_at = (intent->'lease'->>'expires_at')::double precision,
            version = COALESCE((intent->>'version')::bigint, 0),
            state_doc = COALESCE(intent->'doc', '{}'::jsonb)
        WHERE intent ? 'lease' OR intent ? 'doc' OR intent ? 'version'
        """
    )

    # --- publish_claim ------------------------------------------------------
    op.create_table(
        "publish_claim",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("project.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("intent_digest", sa.String(64), nullable=False),
        sa.Column("channel_id", sa.String(64), nullable=True),
        sa.Column("render_sha256", sa.String(64), nullable=True),
        sa.Column("operation_id", sa.Text(), nullable=False),
        sa.Column("video_id", sa.String(64), nullable=True),
        sa.Column("youtube_url", sa.Text(), nullable=True),
        sa.Column("completed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "claimed_at",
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
        sa.CheckConstraint(
            "(channel_id IS NULL AND render_sha256 IS NULL)"
            " OR (channel_id IS NOT NULL AND render_sha256 IS NOT NULL)",
            name="ck_publish_claim_shape",
        ),
    )
    # One claim per intent digest ...
    op.create_index(
        "uq_publish_claim_digest",
        "publish_claim",
        ["intent_digest"],
        unique=True,
        postgresql_where=sa.text("channel_id IS NULL AND render_sha256 IS NULL"),
    )
    # ... and one per (channel, render); legacy rows carry no channel/render
    # pair, so they never collide with the partial index.
    op.create_index(
        "uq_publish_claim_render",
        "publish_claim",
        ["channel_id", "render_sha256"],
        unique=True,
        postgresql_where=sa.text("channel_id IS NOT NULL AND render_sha256 IS NOT NULL"),
    )

    # --- migrate legacy claim rows out of publish_operation ----------------
    # Legacy render-claim rows cannot recover their (channel, render) pair
    # from the uuid5 row id, so rows are aggregated per digest and kept as
    # digest claims: the one-upload-per-digest guard survives, while the
    # render-level guard for pre-migration data does not.
    op.execute(
        """
        INSERT INTO publish_claim
            (id, project_id, intent_digest, operation_id, video_id, youtube_url,
             completed, claimed_at, updated_at)
        SELECT
            min(claim_rows.id::text)::uuid,
            claim_rows.project_id,
            claim_rows.intent_digest,
            min(claim_rows.operation_id),
            max(claim_rows.video_id),
            max(claim_rows.youtube_url),
            bool_or(claim_rows.completed),
            min(claim_rows.claimed_at),
            max(claim_rows.updated_at)
        FROM (
            SELECT
                id,
                project_id,
                intent_digest,
                intent->>'operation_id' AS operation_id,
                intent->>'video_id' AS video_id,
                intent->>'youtube_url' AS youtube_url,
                COALESCE((intent->>'completed')::boolean, false) AS completed,
                created_at AS claimed_at,
                updated_at
            FROM publish_operation
            WHERE intent->>'kind' = 'claim'
              AND intent_digest IS NOT NULL
        ) AS claim_rows
        GROUP BY claim_rows.project_id, claim_rows.intent_digest
        ON CONFLICT DO NOTHING
        """
    )
    op.execute("DELETE FROM publish_operation WHERE intent->>'kind' = 'claim'")


def downgrade() -> None:
    op.drop_table("publish_claim")
    op.drop_column("publish_operation", "state_doc")
    op.drop_column("publish_operation", "version")
    op.drop_column("publish_operation", "lease_expires_at")
    op.drop_column("publish_operation", "lease_holder")
