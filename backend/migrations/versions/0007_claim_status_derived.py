"""Add 'derived' to claim.status check constraint.

A claim worked out by code from named sourced claims gets status 'derived'
(instead of 'assumed' or 'measured', which remains for real measurements).
Downgrade maps 'derived' back to 'assumed' before restoring the constraint.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-17
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_claim_status", "claim", type_="check")
    op.create_check_constraint(
        "ck_claim_status",
        "claim",
        "status IN ('sourced', 'assumed', 'disputed', 'measured', 'derived')",
    )


def downgrade() -> None:
    op.execute("UPDATE claim SET status = 'assumed' WHERE status = 'derived'")
    op.drop_constraint("ck_claim_status", "claim", type_="check")
    op.create_check_constraint(
        "ck_claim_status",
        "claim",
        "status IN ('sourced', 'assumed', 'disputed', 'measured')",
    )
