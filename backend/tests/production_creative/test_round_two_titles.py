"""The division's titles land on the candidates that actually exist.

``apply_candidate_titles`` used to recompute the legacy deterministic id
``candidate:<project>:<position>`` for every division item. A second research
round adds its own candidates with run-scoped ids (seen live 2026-12-19), so
the step now reads the project's stored candidate rows in position order and
never guesses an id: items beyond the candidates are skipped, and candidates
beyond the plan keep the title the research wrote them.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text

from studio.director.db import det_uuid, get_sync_engine, utcnow
from studio.production.creative.scripting.owner import apply_candidate_titles

from .helpers import seed_base


def _titles(database_url: str, pid: uuid.UUID) -> list[str]:
    with get_sync_engine(database_url).connect() as conn:
        rows = conn.execute(
            text(
                "SELECT title FROM candidate WHERE project_id = :pid "
                "ORDER BY position ASC, created_at ASC"
            ),
            {"pid": pid},
        ).all()
    return [str(row[0]) for row in rows]


def test_apply_candidate_titles_maps_items_to_the_stored_candidates(database_url) -> None:
    """Five candidates (one legacy, four run-scoped from a second round): a
    division of five items titles them in position order; a four-item division
    made before the second round touches only the first four."""
    seeded = seed_base(database_url)
    pid = uuid.UUID(seeded["project_id"])
    run_id = uuid.uuid4()
    with get_sync_engine(database_url).begin() as conn:
        for pos in range(1, 5):
            conn.execute(
                text(
                    "INSERT INTO candidate (id, project_id, title, idea, position, "
                    "created_at, updated_at) VALUES (:id, :pid, :title, 'idea', :pos, "
                    ":now, :now)"
                ),
                {
                    "id": det_uuid(f"candidate:{pid}:{run_id}:{pos - 1}"),
                    "pid": pid,
                    "title": f"Round two {pos - 1}",
                    "pos": pos,
                    "now": utcnow(),
                },
            )

    apply_candidate_titles(
        database_url,
        pid,
        {"items": [{"title": f"Division {i}"} for i in range(5)]},
    )
    assert _titles(database_url, pid) == [f"Division {i}" for i in range(5)]

    # Re-applying the older four-item division: the first four take its
    # titles, the second round's candidate keeps its own (no id is guessed
    # for a position the plan does not cover).
    apply_candidate_titles(
        database_url,
        pid,
        {"items": [{"title": "Old division"} for _ in range(4)]},
    )
    assert _titles(database_url, pid) == ["Old division"] * 4 + ["Division 4"]
