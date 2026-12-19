"""Rewrite old "Research stopped: …" project status lines into plain sentences.

The explore workflow used to put the raw exception text into the project's
status line ("Research stopped: Could not grade mental-object comprehension.
(model=qwen4-35b-a3b, elapsed=40.08s)"); the owner reads that line on Home
and the research page, with no "Show details" to fall back on. failure_summary
now maps known technical errors to one plain sentence, and the workflow
writes it; this migration gives the rows already stored the same plain
reading. Every statement is conditional: a line that already reads plainly
is left alone, so running the migration again - or on a fresh database -
changes nothing.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-20
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

from studio.director.db_ops import failure_summary

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None

PREFIX = "Research stopped:"


def upgrade() -> None:
    bind = op.get_bind()
    now = datetime.now(UTC)
    rows = bind.execute(
        sa.text("SELECT id, status_line FROM project WHERE status_line LIKE 'Research stopped:%'")
    ).all()
    for row in rows:
        rest = str(row.status_line)[len(PREFIX) :].strip()
        if not rest:
            continue
        line = f"{PREFIX} {failure_summary(rest)}"
        if line != str(row.status_line):
            bind.execute(
                sa.text("UPDATE project SET status_line = :line, updated_at = :now WHERE id = :id"),
                {"line": line, "now": now, "id": row.id},
            )


def downgrade() -> None:
    # A data repair: the plain lines cannot be told apart from new healthy
    # ones afterwards, so the downgrade restores nothing.
    pass
