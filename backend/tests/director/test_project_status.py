"""A status update never undoes what somebody else changed in the meantime."""

from __future__ import annotations

import threading
import time
import uuid

from sqlalchemy import text

from studio.config import Settings
from studio.director.db import get_sync_engine, utcnow
from studio.director.db_work import update_project_status


def test_status_update_keeps_a_change_made_at_the_same_time(director_settings: Settings):
    project_id = uuid.uuid4()
    engine = get_sync_engine(director_settings.database_url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project "
                "(id, slug, title, goal, state, status_line, needs_you, created_at, updated_at) "
                "VALUES (:id, :slug, 'T', 'G', 'researching', 'old', true, :now, :now)"
            ),
            {"id": project_id, "slug": f"s-{project_id.hex[:8]}", "now": utcnow()},
        )

    worker = threading.Thread(
        target=update_project_status,
        args=(director_settings.database_url,),
        kwargs={
            "effect_key": f"test:{project_id}",
            "project_id": project_id,
            "status_line": "Writing the brief",
        },
    )
    # The owner's answer clears the flag; the director's status update arrives before it commits.
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE project SET needs_you = false, state = 'idle' WHERE id = :id"),
            {"id": project_id},
        )
        worker.start()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with engine.connect() as other:
                waiting = other.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                        "AND wait_event_type = 'Lock' AND query ILIKE '%UPDATE project%'"
                    )
                ).scalar_one()
            if waiting:
                break
            time.sleep(0.02)
        else:
            raise AssertionError("the status update never waited for the other change")
    worker.join(timeout=10)
    assert not worker.is_alive()

    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT state, status_line, needs_you FROM project WHERE id = :id"),
            {"id": project_id},
        ).one()
    assert tuple(row) == ("idle", "Writing the brief", False)
