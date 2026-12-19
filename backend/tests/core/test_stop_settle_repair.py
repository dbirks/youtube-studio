"""The 0010 data repair: rows stranded by the stop/settle gap end with their videos.

Seen live: two revisions stopped via the API were failed with the plain stop
detail, but their ``run`` rows stayed ``state='running'`` forever, the project
stayed ``producing`` although all four videos were ready or failed, and a
ready revision kept "Running final checks" as its detail. The repair migration
ends those runs, settles those projects and fixes those details - and is
idempotent (running it again changes nothing).
"""

from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import text

from studio.director.db import det_uuid, get_sync_engine

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "migrations"
    / "versions"
    / "0010_settle_stopped_runs_projects.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_0010", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_repair(database_url: str) -> None:
    """Run the migration's upgrade against the test database (its op proxy
    only needs get_bind)."""
    module = _load_migration()
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        module.op = SimpleNamespace(get_bind=lambda: conn)
        module.upgrade()


def _seed_stuck_rows(database_url: str) -> dict[str, str]:
    """The rows the live app had after two stops: runs active on settled
    revisions, a producing project with nothing running, a ready revision with
    a stale stage detail, and a project whose video is still being made (the
    repair must not touch it)."""
    now = datetime.now(UTC)
    old = now - timedelta(hours=4)
    ids = {
        "p_settled": str(uuid.uuid4()),
        "p_making": str(uuid.uuid4()),
        "p_all_failed": str(uuid.uuid4()),
        "rev_ready": str(uuid.uuid4()),
        "rev_stopped": str(uuid.uuid4()),
        "rev_making": str(uuid.uuid4()),
        "rev_failed": str(uuid.uuid4()),
        "run_stopped": str(uuid.uuid4()),
        "run_ready": str(uuid.uuid4()),
        "run_making": str(uuid.uuid4()),
    }
    # A produce run that never started carries the deterministic row id.
    ids["run_never_started"] = str(det_uuid(f"produce-run:{ids['rev_failed']}"))
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        for key in ("p_settled", "p_making", "p_all_failed"):
            conn.execute(
                text(
                    "INSERT INTO project (id, slug, title, goal, state, status_line, "
                    "created_at, updated_at) VALUES (:id, :slug, :title, '', :state, :line, "
                    ":now, :now)"
                ),
                {
                    "id": uuid.UUID(ids[key]),
                    "slug": f"repair-{key}",
                    "title": f"Repair {key}",
                    "state": "producing",
                    "line": "Producing the videos from the research treatments",
                    "now": old,
                },
            )
        for key, project, position in (
            ("cand_ready", "p_settled", 0),
            ("cand_stopped", "p_settled", 1),
            ("cand_making", "p_making", 0),
            ("cand_failed", "p_all_failed", 0),
        ):
            ids[key] = str(uuid.uuid4())
            conn.execute(
                text(
                    "INSERT INTO candidate (id, project_id, title, idea, position, "
                    "created_at, updated_at) VALUES (:id, :pid, :title, '', :pos, :now, :now)"
                ),
                {
                    "id": uuid.UUID(ids[key]),
                    "pid": uuid.UUID(ids[project]),
                    "title": f"Candidate {key}",
                    "pos": position,
                    "now": old,
                },
            )

        def revision(rid: str, cand: str, project: str, state: str, detail: str, error: str | None):
            conn.execute(
                text(
                    "INSERT INTO revision (id, candidate_id, project_id, number, parent_ids, "
                    "branch, state, progress, detail, error, mental_object, voice, "
                    "created_at, updated_at) VALUES (:id, :cid, :pid, 1, '[]'::jsonb, false, "
                    ":state, 0.5, :detail, :error, '{}'::jsonb, '{}'::jsonb, :now, :now)"
                ),
                {
                    "id": uuid.UUID(rid),
                    "cid": uuid.UUID(ids[cand]),
                    "pid": uuid.UUID(ids[project]),
                    "state": state,
                    "detail": detail,
                    "error": error,
                    "now": old,
                },
            )

        revision(ids["rev_ready"], "cand_ready", "p_settled", "ready", "Running final checks", None)
        revision(
            ids["rev_stopped"],
            "cand_stopped",
            "p_settled",
            "failed",
            "Stopped. What was finished is kept; you can continue it.",
            "Stopped by owner",
        )
        revision(
            ids["rev_making"], "cand_making", "p_making", "rendering", "Rendering scene 2", None
        )
        revision(
            ids["rev_failed"],
            "cand_failed",
            "p_all_failed",
            "failed",
            "Render failed",
            "Model failed",
        )

        for rid, project, kind, state, wfid in (
            (ids["run_stopped"], "p_settled", "revise", "running", f"revise-{ids['rev_stopped']}"),
            (ids["run_ready"], "p_settled", "produce", "running", f"produce-{ids['rev_ready']}"),
            (ids["run_making"], "p_making", "produce", "running", f"produce-{ids['rev_making']}"),
            (ids["run_never_started"], "p_all_failed", "produce", "queued", None),
        ):
            conn.execute(
                text(
                    "INSERT INTO run (id, project_id, kind, state, note, workflow_id, "
                    "started_at, finished_at, created_at, updated_at) "
                    "VALUES (:id, :pid, :kind, :state, NULL, :wfid, :started, NULL, :now, :now)"
                ),
                {
                    "id": uuid.UUID(rid),
                    "pid": uuid.UUID(ids[project]),
                    "kind": kind,
                    "state": state,
                    "wfid": wfid,
                    "started": old,
                    "now": old,
                },
            )
    return ids


def _row(database_url: str, sql: str, row_id: uuid.UUID):
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        return conn.execute(text(sql), {"id": row_id}).mappings().one()


def _run_row(database_url: str, run_id: str):
    return _row(
        database_url,
        "SELECT state, started_at, finished_at, error FROM run WHERE id = :id",
        uuid.UUID(run_id),
    )


def _project_row(database_url: str, project_id: str):
    return _row(
        database_url,
        "SELECT state, status_line FROM project WHERE id = :id",
        uuid.UUID(project_id),
    )


async def test_repair_ends_stranded_runs_settles_projects_and_fixes_details(database_url):
    ids = _seed_stuck_rows(database_url)
    _run_repair(database_url)

    stopped_run = _run_row(database_url, ids["run_stopped"])
    assert stopped_run["state"] == "cancelled"
    assert stopped_run["finished_at"] is not None

    ready_run = _run_row(database_url, ids["run_ready"])
    assert ready_run["state"] == "done"
    assert ready_run["finished_at"] is not None

    failed_run = _run_row(database_url, ids["run_never_started"])
    assert failed_run["state"] == "failed"
    assert failed_run["finished_at"] is not None

    # The video still being made keeps its running run and its project.
    making_run = _run_row(database_url, ids["run_making"])
    assert making_run["state"] == "running"
    assert making_run["finished_at"] is None
    making_project = _project_row(database_url, ids["p_making"])
    assert making_project["state"] == "producing"
    assert making_project["status_line"] == "Producing the videos from the research treatments"

    # The settled project leaves 'producing' with the count line; a ready
    # revision says "Ready"; the all-failed project is idle.
    settled = _project_row(database_url, ids["p_settled"])
    assert settled["state"] == "ready"
    assert settled["status_line"] == "1 video ready, 1 failed"
    ready_detail = _row(
        database_url,
        "SELECT detail FROM revision WHERE id = :id",
        uuid.UUID(ids["rev_ready"]),
    )
    assert ready_detail["detail"] == "Ready"
    all_failed = _project_row(database_url, ids["p_all_failed"])
    assert all_failed["state"] == "idle"
    assert all_failed["status_line"] == "No videos ready, 1 failed"


async def test_repair_is_idempotent(database_url):
    ids = _seed_stuck_rows(database_url)
    _run_repair(database_url)
    run_keys = ("run_stopped", "run_ready", "run_never_started", "run_making")
    before = {key: dict(_run_row(database_url, ids[key])) for key in run_keys}
    _run_repair(database_url)
    after = {key: dict(_run_row(database_url, ids[key])) for key in run_keys}
    assert after == before
    settled = _project_row(database_url, ids["p_settled"])
    assert settled["state"] == "ready"
    assert settled["status_line"] == "1 video ready, 1 failed"
