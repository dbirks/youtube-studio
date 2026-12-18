"""Production intake through the real `studio worker` process and real HTTP API.

Covers: the three production outbox rows starting their workflow exactly once
in the same DBOS instance as the director, the research -> first-video handoff
(never twice per run), malformed rows never blocking the queue, and plain
failures with working retries. Crash behaviour lives in
test_production_intake_crash.py; the render gate in test_production_intake_render.py.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from tests.director.test_production_intake_support import (
    count_rows,
    expected_script_line_count,
    new_executor_id,
    spawn_real_worker,
    wait_outbox_rows,
    wait_state_async,
)
from tests.production_creative.helpers import (
    CLAIMS,
    MENTAL_OBJECT,
    TREATMENTS,
    add_outbox,
    close_worker,
    make_run,
    seed_base,
    start_fake_renderer,
    stop_proc,
    wait_outbox_state,
)

from studio.director.db import get_sync_engine
from studio.director.production_intake import sweep_research_handoffs


@pytest.fixture
async def api_base(database_url: str, tmp_path: Path) -> AsyncIterator[str]:
    from tests.director.test_production_intake_support import serve_api

    async with serve_api(database_url, tmp_path) as url:
        yield url


def _produce_payload(ids: dict[str, str]) -> dict[str, str]:
    return {
        "project_id": ids["project_id"],
        "candidate_id": ids["candidate_id"],
        "revision_id": ids["revision_id"],
    }


def _seed_research_done(database_url: str, *, n_treatments: int = 4) -> dict[str, str]:
    """Project with finished research: claims, mental object, treatments and a
    done explore run - but no candidates, revisions or jobs yet."""
    from tests.production_creative.helpers import utcnow

    eng = get_sync_engine(database_url)
    project_id = uuid.uuid4()
    now = utcnow()
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project (id, slug, title, goal, state, status_line, "
                "created_at, updated_at) VALUES (:id, :slug, :title, :goal, 'researching', "
                "'Research done', :now, :now)"
            ),
            {
                "id": project_id,
                "slug": f"prodintake-{project_id.hex[:8]}",
                "title": "N-gram lookup explainer",
                "goal": "Explain how n-gram lookup tables feed selected layers.",
                "now": now,
            },
        )
        for claim_id, body, status in CLAIMS:
            conn.execute(
                text(
                    "INSERT INTO claim (id, project_id, text, status, created_at) "
                    "VALUES (:id, :pid, :body, :status, :now)"
                ),
                {
                    "id": uuid.UUID(claim_id),
                    "pid": project_id,
                    "body": body,
                    "status": status,
                    "now": now,
                },
            )
        conn.execute(
            text(
                "INSERT INTO artifact (id, project_id, kind, title, mime_type, content, "
                "search_text, created_at) VALUES (:id, :pid, 'mental_object', 'Mental object', "
                "'application/json', CAST(:content AS jsonb), 'mental object', :now)"
            ),
            {
                "id": uuid.uuid4(),
                "pid": project_id,
                "content": json.dumps(MENTAL_OBJECT),
                "now": now,
            },
        )
        conn.execute(
            text(
                "INSERT INTO artifact (id, project_id, kind, title, mime_type, content, "
                "search_text, created_at) VALUES (:id, :pid, 'treatments', 'Treatments', "
                "'application/json', CAST(:content AS jsonb), 'treatments', :now)"
            ),
            {
                "id": uuid.uuid4(),
                "pid": project_id,
                "content": json.dumps({"treatments": TREATMENTS[:n_treatments]}),
                "now": now,
            },
        )
        conn.execute(
            text(
                "INSERT INTO run (id, project_id, kind, state, note, created_at, updated_at) "
                "VALUES (:id, :pid, 'explore', 'done', 'Explored', :now, :now)"
            ),
            {"id": uuid.uuid4(), "pid": project_id, "now": now},
        )
    return {"project_id": str(project_id)}


async def test_start_produce_runs_to_ready_through_real_worker_and_http(
    database_url: str, dbos_schema: str, tmp_path: Path, api_base: str
) -> None:
    """One start_produce row -> exactly one workflow -> one ready revision,
    observed through the real HTTP API."""
    ids = seed_base(database_url)
    run_id = make_run(database_url, ids["project_id"], kind="produce", note="Produce it")
    outbox = add_outbox(
        database_url,
        job_type="start_produce",
        target_id=ids["revision_id"],
        run_id=run_id,
        payload=_produce_payload(ids),
    )
    spool = tmp_path / "spool"
    renderer = start_fake_renderer(spool)
    worker = spawn_real_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id=new_executor_id("prodintake-e2e"),
        log_path=tmp_path / "worker.log",
    )
    try:
        row = await wait_state_async(
            database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=180
        )
        assert row["state"] == "ready", row.get("error")
        assert len(row["script"]) == expected_script_line_count()
        assert row["render_sha256"]
        await asyncio.to_thread(wait_outbox_state, database_url, outbox, "done")

        async with httpx.AsyncClient(base_url=api_base, timeout=20) as client:
            resp = await client.get(f"/api/revisions/{ids['revision_id']}")
            assert resp.status_code == 200
            body = resp.json()
            assert body["state"] == "ready"
            assert body["render_sha256"]
            assert len(body["script"]) == expected_script_line_count()
            assert body["video_url"]
    except Exception as exc:
        from tests.director.test_production_intake_support import worker_log_tail

        raise AssertionError(f"{exc!r}\nworker log tail:\n{worker_log_tail(worker)}") from exc
    finally:
        close_worker(worker)
        stop_proc(renderer)


async def test_research_handoff_creates_first_videos_exactly_once(
    database_url: str, dbos_schema: str, tmp_path: Path
) -> None:
    """End of research creates one candidate + first revision per picked
    treatment (<=4) with its outbox row, in one transaction, never twice."""
    seeded = _seed_research_done(database_url)
    project_id = seeded["project_id"]
    spool = tmp_path / "spool"
    worker = spawn_real_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id=new_executor_id("prodintake-handoff"),
        setup_hook="tests.director.test_production_intake_support:setup_no_key",
        log_path=tmp_path / "worker.log",
    )
    try:
        rows = await wait_outbox_rows(database_url, "start_produce", 4, timeout_s=30)
        assert len(rows) == 4
        assert (
            count_rows(
                database_url,
                "SELECT count(*) FROM candidate WHERE project_id = :pid",
                pid=uuid.UUID(project_id),
            )
            == 4
        )
        assert (
            count_rows(
                database_url,
                "SELECT count(*) FROM revision WHERE project_id = :pid",
                pid=uuid.UUID(project_id),
            )
            == 4
        )
        assert (
            count_rows(
                database_url,
                "SELECT count(*) FROM run WHERE project_id = :pid AND kind = 'produce'",
                pid=uuid.UUID(project_id),
            )
            == 4
        )
        assert (
            count_rows(
                database_url,
                "SELECT count(*) FROM event WHERE name = 'revision.updated' AND project_id = :pid",
                pid=uuid.UUID(project_id),
            )
            == 4
        )
        # Every job targets exactly one revision that belongs to this project.
        for row in rows:
            assert (
                count_rows(
                    database_url,
                    "SELECT count(*) FROM revision WHERE id = :rid AND project_id = :pid",
                    rid=uuid.UUID(str(row["target_id"])),
                    pid=uuid.UUID(project_id),
                )
                == 1
            )
        # The worker's no-key models fail each produce workflow with a plain reason.
        for row in rows:
            failed = await wait_state_async(
                database_url, str(row["target_id"]), {"failed"}, timeout_s=60
            )
            error = failed.get("error") or ""
            assert error, "no-key revision failed without a plain reason"
            assert "Traceback" not in error and len(error) <= 500, error
        # Never twice: a direct sweep finds nothing new, and a restarted worker
        # does not duplicate the handoff.
        assert sweep_research_handoffs(database_url) == 0
    finally:
        close_worker(worker)
    worker2 = spawn_real_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id=new_executor_id("prodintake-handoff2"),
        setup_hook="tests.director.test_production_intake_support:setup_no_key",
        log_path=tmp_path / "worker2.log",
    )
    try:
        await asyncio.sleep(2.0)  # let the sweep and recovery run
        assert (
            count_rows(
                database_url,
                "SELECT count(*) FROM revision WHERE project_id = :pid",
                pid=uuid.UUID(project_id),
            )
            == 4
        )
        assert (
            count_rows(
                database_url,
                "SELECT count(*) FROM job_outbox WHERE job_type = 'start_produce'",
            )
            == 4
        )
    finally:
        close_worker(worker2)


async def test_malformed_production_rows_stay_pending_without_blocking(
    database_url: str, dbos_schema: str, tmp_path: Path
) -> None:
    """Rows without the ids the workflow needs stay pending and never block
    the well-formed rows behind them."""
    ids = seed_base(database_url)
    run_id = make_run(database_url, ids["project_id"], kind="produce", note="Produce it")
    malformed: list[str] = []
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        for job_type in ("start_produce", "start_revise", "retry_revision"):
            row_id = str(uuid.uuid4())
            conn.execute(
                text(
                    "INSERT INTO job_outbox (id, job_type, target_id, run_id, payload, state) "
                    "VALUES (:id, :jt, :tid, NULL, '{}'::jsonb, 'pending')"
                ),
                {"id": uuid.UUID(row_id), "jt": job_type, "tid": uuid.UUID(ids["revision_id"])},
            )
            malformed.append(row_id)
    outbox = add_outbox(
        database_url,
        job_type="start_produce",
        target_id=ids["revision_id"],
        run_id=run_id,
        payload=_produce_payload(ids),
    )
    worker = spawn_real_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=tmp_path / "spool",
        dbos_schema=dbos_schema,
        executor_id=new_executor_id("prodintake-malformed"),
        setup_hook="tests.director.test_production_intake_support:setup_no_key",
        log_path=tmp_path / "worker.log",
    )
    try:
        await wait_state_async(database_url, ids["revision_id"], {"failed"}, timeout_s=60)
        await asyncio.to_thread(wait_outbox_state, database_url, outbox, "failed")
        states = {
            row_id: count_rows(
                database_url,
                "SELECT count(*) FROM job_outbox WHERE id = :id AND state = 'pending'",
                id=uuid.UUID(row_id),
            )
            for row_id in malformed
        }
        assert all(state == 1 for state in states.values()), states
    finally:
        close_worker(worker)
