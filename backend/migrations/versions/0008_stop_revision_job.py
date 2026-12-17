"""Add the 'stop_revision' job type to the job_outbox check constraint.

The owner can stop a video that is being made: POST /api/revisions/{id}/stop
writes a ``stop_revision`` outbox row that the worker turns into a durable
cancel job (the API process does not run workflows). Downgrade restores the
previous constraint after clearing any pending rows of the new type.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-18
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_TYPES = (
    "job_type IN ('start_transcription', 'start_explore', 'start_produce', "
    "'start_revise', 'stop_task', 'retry_task', 'card_answered', 'retry_revision'"
)


def upgrade() -> None:
    op.drop_constraint("ck_job_outbox_type", "job_outbox", type_="check")
    op.create_check_constraint(
        "ck_job_outbox_type",
        "job_outbox",
        f"{_TYPES}, 'stop_revision')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM job_outbox WHERE job_type = 'stop_revision'")
    op.drop_constraint("ck_job_outbox_type", "job_outbox", type_="check")
    op.create_check_constraint(
        "ck_job_outbox_type",
        "job_outbox",
        f"{_TYPES})",
    )
