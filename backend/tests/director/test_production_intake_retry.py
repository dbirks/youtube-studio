"""Retry workflow ids are per Retry press.

``production_workflow_id`` used to return ``retry-{revision_id}`` for every
retry: after a first retry finished, a second Retry press enqueued the same
workflow id, DBOS handed back the old result, and the revision stayed "Queued
to try again" forever. The retry id now carries the outbox row id (unique per
press, stable across restarts), every place that finds production workflows by
id or prefix still works (stop cancels all of a revision's retry workflows),
and a double-click collapses to one workflow.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from tests.director.test_production_intake_support import (
    count_rows,
    new_executor_id,
    spawn_real_worker,
    wait_outbox_rows,
    wait_requeued,
    wait_state_async,
)
from tests.production_creative.helpers import (
    add_outbox,
    close_worker,
    make_run,
    revision_row,
    seed_base,
    start_fake_renderer,
    stop_proc,
    wait_outbox_state,
)

from studio.director.db import get_sync_engine, utcnow
from studio.director.production_intake import production_workflow_id


@pytest.fixture
async def api_base(database_url: str, tmp_path: Path) -> AsyncIterator[str]:
    from tests.director.test_production_intake_support import serve_api

    async with serve_api(database_url, tmp_path) as url:
        yield url


def _mark_failed(database_url: str, revision_id: str) -> None:
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "UPDATE revision SET state = 'failed', error = 'first attempt failed', "
                "detail = 'Failed to finish the video', updated_at = now() WHERE id = :rid"
            ),
            {"rid": uuid.UUID(revision_id)},
        )


def _retry_workflow_rows(database_url: str, dbos_schema: str, revision_id: str) -> list[tuple]:
    eng = get_sync_engine(database_url)
    base = f"retry-{revision_id}"
    with eng.connect() as conn:
        return conn.execute(
            text(
                f"SELECT workflow_uuid, status FROM {dbos_schema}.workflow_status "
                "WHERE workflow_uuid = :base OR workflow_uuid LIKE :pattern ORDER BY 1"
            ),
            {"base": base, "pattern": base + "-%"},
        ).all()


async def _wait_retry_rows(
    database_url: str, dbos_schema: str, revision_id: str, count: int, *, timeout_s: float = 30.0
) -> list[tuple]:
    """Poll until *count* retry workflows exist and all settled SUCCESS.

    The workflow's SUCCESS write lands a moment after its last step marked the
    outbox row, so a one-shot read races it.
    """
    deadline = time.time() + timeout_s
    rows = _retry_workflow_rows(database_url, dbos_schema, revision_id)
    while time.time() < deadline:
        if len(rows) >= count and all(row[1] == "SUCCESS" for row in rows):
            return rows
        await asyncio.sleep(0.2)
        rows = _retry_workflow_rows(database_url, dbos_schema, revision_id)
    raise TimeoutError(f"retry workflows never settled; rows={rows}")


def test_production_workflow_id_retry_is_per_press() -> None:
    """Retry ids differ per outbox row and are stable per row; produce and
    revise ids keep their revision-derived shape."""
    revision_id = uuid.uuid4()
    payload = {"revision_id": str(revision_id)}
    press_one, press_two = str(uuid.uuid4()), str(uuid.uuid4())
    first = production_workflow_id("retry_revision", revision_id, None, payload, press_one)
    again = production_workflow_id("retry_revision", revision_id, None, payload, press_two)
    same = production_workflow_id("retry_revision", revision_id, None, payload, press_one)
    assert first.startswith(f"retry-{revision_id}-")
    assert first != again and first == same  # per press, stable per row
    assert (
        production_workflow_id("start_produce", revision_id, None, payload, press_one)
        == f"produce-{revision_id}"
    )
    from studio.production.creative.workflows_revise import revise_revision_id

    run_id = uuid.uuid4()
    assert (
        production_workflow_id("start_revise", revision_id, run_id, payload, press_one)
        == f"revise-{revise_revision_id(str(revision_id), str(run_id), None)}"
    )


async def test_second_retry_runs_after_the_first_finished(
    database_url: str, dbos_schema: str, tmp_path: Path, api_base: str
) -> None:
    """Retry #1 fails the revision; a second Retry press is a new workflow
    (not the old stored result) and finishes the video."""
    ids = seed_base(database_url)
    _mark_failed(database_url, ids["revision_id"])
    run_id = make_run(database_url, ids["project_id"], kind="produce", note="Produce it")
    first_outbox = add_outbox(
        database_url,
        job_type="retry_revision",
        target_id=ids["revision_id"],
        run_id=run_id,
        payload={"revision_id": ids["revision_id"]},
    )
    spool = tmp_path / "spool"
    work_dir = tmp_path / "work"

    # Worker 1 has no inference key: the retry workflow runs and fails plainly.
    worker1 = spawn_real_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=work_dir,
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id=new_executor_id("prodintake-retry1"),
        setup_hook="tests.director.test_production_intake_support:setup_no_key",
        log_path=tmp_path / "w1.log",
    )
    try:
        await asyncio.to_thread(wait_outbox_state, database_url, first_outbox, "failed", 90)
        rows = await _wait_retry_rows(
            database_url, dbos_schema, ids["revision_id"], 1, timeout_s=30
        )
        assert len(rows) == 1, rows  # the workflow ran and settled (old code: same id, no new run)
    finally:
        close_worker(worker1)

    # Worker 2 (happy pipeline + renderer): the second press must run again.
    renderer = start_fake_renderer(spool)
    worker2 = None
    try:
        async with httpx.AsyncClient(base_url=api_base, timeout=20) as client:
            resp = await client.post(f"/api/revisions/{ids['revision_id']}/retry")
            assert resp.status_code == 202, resp.text
        worker2 = spawn_real_worker(
            database_url=database_url,
            media_dir=tmp_path / "media",
            work_dir=work_dir,
            spool=spool,
            dbos_schema=dbos_schema,
            executor_id=new_executor_id("prodintake-retry2"),
            log_path=tmp_path / "w2.log",
        )
        second_outbox = (await wait_outbox_rows(database_url, "retry_revision", 2))[1]
        ready = await wait_state_async(
            database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=150
        )
        assert ready["state"] == "ready", ready.get("error")
        assert ready["render_sha256"]
        await asyncio.to_thread(
            wait_outbox_state, database_url, str(second_outbox["id"]), "done", 30
        )

        # Two distinct retry workflows ran - the old id would have returned the
        # first one's stored result instead of running.
        rows = await _wait_retry_rows(
            database_url, dbos_schema, ids["revision_id"], 2, timeout_s=30
        )
        ids_seen = sorted(row[0] for row in rows)
        assert len(ids_seen) == 2, rows
        assert len(set(ids_seen)) == 2
    except Exception as exc:
        from tests.director.test_production_intake_support import worker_log_tail

        raise AssertionError(
            f"{exc!r}\nworker log tail:\n{worker_log_tail(worker2 or worker1)}"
        ) from exc
    finally:
        if worker2 is not None:
            close_worker(worker2)
        stop_proc(renderer)


async def test_double_click_retry_runs_once(
    database_url: str, dbos_schema: str, tmp_path: Path, api_base: str
) -> None:
    """Two sequential Retry presses: the second hits the state guard (the
    revision is no longer failed) and only one workflow runs."""
    ids = seed_base(database_url)
    _mark_failed(database_url, ids["revision_id"])
    spool = tmp_path / "spool"
    renderer = start_fake_renderer(spool)
    worker = spawn_real_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id=new_executor_id("prodintake-dblclick"),
        log_path=tmp_path / "worker.log",
    )
    try:
        async with httpx.AsyncClient(base_url=api_base, timeout=20) as client:
            resp = await client.post(f"/api/revisions/{ids['revision_id']}/retry")
            assert resp.status_code == 202, resp.text
            # The first press committed (the outbox row exists); the second
            # press must be refused, not queued behind it.
            await wait_outbox_rows(database_url, "retry_revision", 1, timeout_s=15)
            await wait_requeued(database_url, ids["revision_id"])
            resp2 = await client.post(f"/api/revisions/{ids['revision_id']}/retry")
            assert resp2.status_code == 409, resp2.text

        ready = await wait_state_async(
            database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=150
        )
        assert ready["state"] == "ready", ready.get("error")
        assert ready["render_sha256"]
        assert (
            count_rows(
                database_url,
                "SELECT count(*) FROM job_outbox WHERE job_type = 'retry_revision'",
            )
            == 1
        )
        rows = await _wait_retry_rows(
            database_url, dbos_schema, ids["revision_id"], 1, timeout_s=30
        )
        assert len(rows) == 1, rows
    except Exception as exc:
        from tests.director.test_production_intake_support import worker_log_tail

        raise AssertionError(f"{exc!r}\nworker log tail:\n{worker_log_tail(worker)}") from exc
    finally:
        close_worker(worker)
        stop_proc(renderer)


async def test_concurrent_double_click_rows_collapse_to_one_workflow(
    database_url: str, dbos_schema: str, tmp_path: Path
) -> None:
    """If the API state guard races and two retry rows exist at once, the
    worker starts only one retry workflow while the first is still active."""
    from tests.director.test_production_intake_render import _start_slow_renderer

    ids = seed_base(database_url)
    # The API retry transition leaves the revision queued ("Queued to try
    # again"); the workflow then moves it on. Two presses raced past the
    # guard, so both rows are pending at once.
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "UPDATE revision SET state = 'queued', progress = 0.0, "
                "detail = 'Queued to try again', updated_at = :now WHERE id = :rid"
            ),
            {"rid": uuid.UUID(ids["revision_id"]), "now": utcnow()},
        )
    row_ids: list[str] = []
    with eng.begin() as conn:
        for step in (0, 1):
            row_id = str(uuid.uuid4())
            row_ids.append(row_id)
            conn.execute(
                text(
                    "INSERT INTO job_outbox "
                    "(id, job_type, target_id, run_id, payload, state, created_at) "
                    "VALUES (:id, 'retry_revision', :tid, NULL, "
                    "CAST(:payload AS jsonb), 'pending', :created)"
                ),
                {
                    "id": uuid.UUID(row_id),
                    "tid": uuid.UUID(ids["revision_id"]),
                    "payload": json.dumps({"revision_id": ids["revision_id"]}),
                    "created": utcnow() + timedelta(seconds=step),
                },
            )
    spool = tmp_path / "spool"
    renderer = _start_slow_renderer(spool, 6000)
    worker = spawn_real_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id=new_executor_id("prodintake-racedblclick"),
        log_path=tmp_path / "worker.log",
    )
    try:
        # The first row runs to completion; the duplicate row was failed at
        # claim time instead of starting a second workflow.
        await asyncio.to_thread(wait_outbox_state, database_url, row_ids[0], "done", 90)
        ready = await wait_state_async(
            database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=30
        )
        assert ready["state"] == "ready", ready.get("error")
        # Exactly one retry workflow ran.
        rows = await _wait_retry_rows(
            database_url, dbos_schema, ids["revision_id"], 1, timeout_s=30
        )
        assert len(rows) == 1, rows
        states = sorted(row[0] for row in _outbox_states(database_url))
        assert states == ["done", "failed"], states
    except Exception as exc:
        from tests.director.test_production_intake_support import worker_log_tail

        with eng.connect() as conn:
            rev = conn.execute(
                text("SELECT state, error, detail FROM revision WHERE id = :rid"),
                {"rid": uuid.UUID(ids["revision_id"])},
            ).first()
            outs = conn.execute(text("SELECT id, state FROM job_outbox ORDER BY created_at")).all()
            wfs = conn.execute(
                text(
                    f"SELECT workflow_uuid, status, executor_id FROM {dbos_schema}.workflow_status"
                )
            ).all()
        close_worker(worker)
        stop_proc(renderer)
        raise AssertionError(
            f"{exc!r}\nrevision: {rev}\noutbox: {outs}\nworkflows: {wfs}\n"
            f"worker log tail:\n{worker_log_tail(worker)}"
        ) from exc
    finally:
        close_worker(worker)
        stop_proc(renderer)


def _outbox_states(database_url: str) -> list[tuple]:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        return conn.execute(
            text("SELECT state FROM job_outbox WHERE job_type = 'retry_revision'")
        ).all()


async def test_stop_during_a_retry_cancels_the_suffixed_workflow_and_retry_works(
    database_url: str, dbos_schema: str, tmp_path: Path, api_base: str
) -> None:
    """Stop finds a retry workflow by id prefix even though its id carries the
    per-press outbox suffix, cancels it, and a later Retry press runs again
    (the cancelled workflow does not block the new one)."""
    ids = seed_base(database_url)
    add_outbox(
        database_url,
        job_type="retry_revision",
        target_id=ids["revision_id"],
        run_id=None,
        payload={"revision_id": ids["revision_id"]},
    )
    spool = tmp_path / "spool"
    renderer = start_fake_renderer(spool)
    worker = spawn_real_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id=new_executor_id("prodintake-retrystop"),
        log_path=tmp_path / "worker.log",
    )
    try:
        # Wait until the retry workflow has started (the revision left 'queued'
        # for one of the stoppable in-flight states).
        deadline = time.time() + 90
        state = "queued"
        while time.time() < deadline:
            row = await asyncio.to_thread(revision_row, database_url, ids["revision_id"])
            state = str(row["state"]) if row else "queued"
            if state not in ("queued", "failed", "ready"):
                break
            await asyncio.sleep(0.1)
        assert state not in ("queued", "failed", "ready"), state

        async with httpx.AsyncClient(base_url=api_base, timeout=20) as client:
            resp = await client.post(f"/api/revisions/{ids['revision_id']}/stop")
            assert resp.status_code == 202, resp.text
        row = await wait_state_async(
            database_url, ids["revision_id"], {"failed", "ready"}, timeout_s=30
        )
        assert row["state"] == "failed", row
        assert row["error"] == "Stopped by owner", row["error"]

        # The suffixed retry workflow was cancelled: the stop found it by id
        # prefix in the DBOS system tables.
        base = f"retry-{ids['revision_id']}"
        eng = get_sync_engine(database_url)
        with eng.connect() as conn:
            wf_rows = conn.execute(
                text(
                    f"SELECT workflow_uuid, status FROM {dbos_schema}.workflow_status "
                    "WHERE workflow_uuid = :base OR workflow_uuid LIKE :pattern"
                ),
                {"base": base, "pattern": base + "-%"},
            ).all()
        statuses = {str(wfid): str(status) for wfid, status in wf_rows}
        assert statuses, "the retry workflow row is gone"
        assert all(s == "CANCELLED" for s in statuses.values()), statuses
        assert any(wfid != base for wfid in statuses), statuses

        # A later Retry press runs again to a ready revision.
        async with httpx.AsyncClient(base_url=api_base, timeout=20) as client:
            resp = await client.post(f"/api/revisions/{ids['revision_id']}/retry")
            assert resp.status_code == 202, resp.text
        await wait_requeued(database_url, ids["revision_id"])
        ready = await wait_state_async(
            database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=150
        )
        assert ready["state"] == "ready", ready.get("error")
        # One cancelled and one successful retry workflow.
        deadline = time.time() + 30
        while time.time() < deadline:
            rows = _retry_workflow_rows(database_url, dbos_schema, ids["revision_id"])
            settled = len(rows) == 2 and all(
                row[1] in ("SUCCESS", "CANCELLED", "ERROR") for row in rows
            )
            if settled:
                break
            await asyncio.sleep(0.2)
        assert sorted(row[1] for row in rows) == ["CANCELLED", "SUCCESS"], rows
    except Exception as exc:
        from tests.director.test_production_intake_support import worker_log_tail

        raise AssertionError(f"{exc!r}\nworker log tail:\n{worker_log_tail(worker)}") from exc
    finally:
        close_worker(worker)
        stop_proc(renderer)
