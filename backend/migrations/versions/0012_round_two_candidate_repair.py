"""Repair the round-two candidate collision and re-arm the research handoff.

A second research note used to overwrite the first round's candidates (the
ids were keyed by project + position only), so produced videos showed the
new treatments' titles and the handoff queued nothing for the new round
(seen live 2026-12-19, "Lookup tables in DeepSeek and Qwen models"). This
migration, generically and idempotently - no hard-coded ids:

- restores, for every candidate that already has a revision but whose idea
  no longer matches the project's earliest treatments artifact at its
  position, the title of its first revision and the idea rebuilt from that
  artifact (the run that originally created the candidate read it);
- clears the ``produce_handoff:<run>`` effect of finished runs that handed
  off zero revisions because of the collision, so the sweep hands them off
  again under the run-scoped rule (a stored ``candidates:<run>`` result that
  disagrees with the deterministic scheme is ignored by the handoff, so the
  new round produces its own candidates).

Every statement is conditional, so running the migration again - or on a
fresh database - changes nothing.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-20
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

from studio.director.policy import plain_style

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def _idea_text(treatment: dict) -> str:
    # The same shape the research step writes into candidate.idea
    # (explore_steps._upsert_candidates / production_intake._candidate_idea).
    return (
        f"Mental model: {treatment.get('mental_model', '')}\n"
        f"Spatial representation: {treatment.get('spatial_representation', '')}\n"
        f"What moves and why: {treatment.get('what_moves_and_why', '')}\n"
        f"Where it breaks: {treatment.get('where_it_breaks', '')}\n"
        f"Viewer can predict: {treatment.get('viewer_can_predict', '')}"
    )


def _restore_project(bind: sa.engine.Connection, project_id, now: datetime) -> int:
    """One project: give produced candidates back their round-one words."""
    artifact = bind.execute(
        sa.text(
            "SELECT content FROM artifact WHERE project_id = :pid AND kind = 'treatments' "
            "ORDER BY created_at ASC, id ASC LIMIT 1"
        ),
        {"pid": project_id},
    ).first()
    treatments: list = []
    if artifact is not None and isinstance(artifact[0], dict):
        treatments = [t for t in artifact[0].get("treatments") or [] if isinstance(t, dict)]
    if not treatments:
        return 0
    candidates = bind.execute(
        sa.text(
            "SELECT id, position, idea FROM candidate WHERE project_id = :pid "
            "AND EXISTS (SELECT 1 FROM revision WHERE revision.candidate_id = candidate.id)"
        ),
        {"pid": project_id},
    ).all()
    repaired = 0
    for cand in candidates:
        cid, position, idea = cand
        if position >= len(treatments):
            continue
        expected = plain_style(_idea_text(treatments[position]))
        if idea == expected:
            continue  # untouched by the collision: leave it alone
        first_title = bind.execute(
            sa.text(
                "SELECT title FROM revision WHERE candidate_id = :cid "
                "ORDER BY number ASC, created_at ASC, id ASC LIMIT 1"
            ),
            {"cid": cid},
        ).scalar_one_or_none()
        fallback = plain_style(str(treatments[position].get("title") or ""), max_len=250)
        bind.execute(
            sa.text(
                "UPDATE candidate SET title = :title, idea = :idea, updated_at = :now "
                "WHERE id = :cid"
            ),
            {"title": first_title or fallback, "idea": expected, "now": now, "cid": cid},
        )
        repaired += 1
    return repaired


def _clear_stalled_handoffs(bind: sa.engine.Connection) -> int:
    """Drop handoff effects that queued nothing, so the sweep retries them.

    Only finished research runs and only effects that stored created=0; a
    retry under the new rule either queues the missing videos or stores
    created=0 again, never a duplicate (deterministic ids, one revision per
    candidate).
    """
    if bind.execute(sa.text("SELECT to_regclass('director_effect')")).scalar_one() is None:
        return 0
    result = bind.execute(
        sa.text(
            "DELETE FROM director_effect "
            "WHERE key IN (SELECT 'produce_handoff:' || r.id::text FROM run r "
            "WHERE r.kind IN ('explore', 'more') AND r.state = 'done') "
            "AND (result->>'created') = '0'"
        )
    )
    return int(result.rowcount or 0)


def upgrade() -> None:
    bind = op.get_bind()
    now = datetime.now(UTC)
    project_ids = [row[0] for row in bind.execute(sa.text("SELECT id FROM project")).all()]
    for project_id in project_ids:
        _restore_project(bind, project_id, now)
    _clear_stalled_handoffs(bind)


def downgrade() -> None:
    # A data repair: the restored words cannot be told apart from new healthy
    # ones afterwards, so the downgrade restores nothing.
    pass
