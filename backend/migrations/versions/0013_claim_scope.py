"""Claim subject and unit: a number is never attached to the wrong model.

Every claim records the exact subject it is about (paper/model/version,
e.g. 'Qwen3.8-Flash-Next (arXiv:2608.30320v1)') and the unit of its numbers
(parameters, rows, layers, a zero-/one-based index). Old rows keep NULL and
read as 'unscoped': the claim records no subject, and its numbers must not
be attached to one specific model downstream.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("claim", sa.Column("subject", sa.Text(), nullable=True))
    op.add_column("claim", sa.Column("unit", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("claim", "unit")
    op.drop_column("claim", "subject")
