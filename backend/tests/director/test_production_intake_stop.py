"""Stop behaviour for a running video, through the real worker and HTTP API.

"Stop" must settle within 10 seconds, keep the completed work (checkpoints),
mark the revision failed with a plain reason, and the retry endpoint must
continue from the saved work without redoing finished stages.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from tests.director.test_production_intake_render import _start_slow_renderer
from tests.director.test_production_intake_support import (
    kill_worker,
    new_executor_id,
    spawn_real_worker,
    wait_requeued,
    wait_state_async,
)
from tests.production_creative.helpers import (
    add_outbox,
    close_worker,
    make_run,
    revision_row,
    seed_base,
    stop_proc,
)

from studio.director.production_intake import stop_production_revision


@pytest.fixture
async def api_base(database_url: str, tmp_path: Path) -> AsyncIterator[str]:
    from tests.director.test_production_intake_support import serve_api

    async with serve_api(database_url, tmp_path) as url:
        yield url


@pytest.fixture
async def helper_dbos(database_url: str, dbos_schema: str) -> AsyncIterator[None]:
    """A second DBOS instance (like the API process would be) that can cancel
    a workflow running in the worker process."""
    from dbos import DBOS

    from studio.director.config import sync_dsn

    DBOS(
        config={
            "name": "prodintake-stop-helper",
            "system_database_url": sync_dsn(database_url),
            "dbos_system_schema": dbos_schema,
            "executor_id": "prodintake-stop-helper",
            "log_level": "ERROR",
            "console_log_level": "ERROR",
            "use_listen_notify": True,
            "notification_listener_polling_interval_sec": 0.05,
            "notification_coalesce_sec": 0.01,
            "scheduler_polling_interval_sec": 0.2,
        }
    )
    DBOS.launch()
    try:
        yield
    finally:
        DBOS.destroy(destroy_registry=False)


def _spool_has_pending_job(spool: Path) -> bool:
    in_dir = spool / "in"
    if not in_dir.is_dir():
        return False
    return any(
        entry.is_dir()
        and not entry.name.startswith(".")
        and not (spool / "out" / entry.name / "result.json").exists()
        for entry in in_dir.iterdir()
    )


async def test_stop_settles_in_10s_keeps_work_and_retry_finishes(
    database_url: str,
    dbos_schema: str,
    tmp_path: Path,
    api_base: str,
    helper_dbos: None,
) -> None:
    ids = seed_base(database_url)
    run_id = make_run(database_url, ids["project_id"], kind="produce", note="Produce it")
    add_outbox(
        database_url,
        job_type="start_produce",
        target_id=ids["revision_id"],
        run_id=run_id,
        payload={
            "project_id": ids["project_id"],
            "candidate_id": ids["candidate_id"],
            "revision_id": ids["revision_id"],
        },
    )
    spool = tmp_path / "spool"
    work_dir = tmp_path / "work"
    model_log = tmp_path / "models.jsonl"
    renderer = _start_slow_renderer(spool, 6000)
    worker = spawn_real_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=work_dir,
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id=new_executor_id("prodintake-stop"),
        model_log=model_log,
        log_path=tmp_path / "worker.log",
    )
    try:
        # Wait until the video is in the scene/render stage with a submitted job.
        deadline = time.time() + 120
        while time.time() < deadline:
            row = await asyncio.to_thread(revision_row, database_url, ids["revision_id"])
            if (
                row is not None
                and row["state"] in ("animating", "rendering")
                and _spool_has_pending_job(spool)
            ):
                break
            await asyncio.sleep(0.1)
        else:
            raise TimeoutError("revision never reached a submitted render job")

        started = time.monotonic()
        result = await stop_production_revision(database_url, ids["revision_id"])
        elapsed = time.monotonic() - started
        assert elapsed < 10.0, f"stop took {elapsed:.1f}s"
        assert result["settled"], result
        assert result["cancelled"], result

        row = await wait_state_async(
            database_url, ids["revision_id"], {"failed", "ready"}, timeout_s=15
        )
        assert row["state"] == "failed", row
        assert row["error"] == "Stopped by owner", row["error"]
        assert "kept" in (row["detail"] or ""), row["detail"]

        # Completed work is kept: the script checkpoint survived the stop.
        checkpoints = work_dir / ids["revision_id"] / "checkpoints"
        assert checkpoints.is_dir(), "work directory with checkpoints was lost"
        assert any(checkpoints.glob("*.json")), list(checkpoints.iterdir())

        # The script stage was not redone: the checkpoint was reused. The
        # script-quality writer's calls all carry scripting_* roles; none may
        # happen again once the retry starts.
        def _scripting_calls() -> int:
            return sum(
                1
                for line in model_log.read_text().splitlines()
                if line.strip() and json.loads(line)["role"].startswith("scripting_")
            )

        scripting_calls_before = _scripting_calls()

        # Retry through the HTTP API continues from the saved work.
        async with httpx.AsyncClient(base_url=api_base, timeout=20) as client:
            resp = await client.post(f"/api/revisions/{ids['revision_id']}/retry")
            assert resp.status_code == 202, resp.text
        await wait_requeued(database_url, ids["revision_id"])
        ready = await wait_state_async(
            database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=150
        )
        assert ready["state"] == "ready", ready.get("error")
        assert ready["render_sha256"]
        assert _scripting_calls() == scripting_calls_before, (
            "the script stage ran again after retry"
        )
    except Exception as exc:
        from tests.director.test_production_intake_support import worker_log_tail

        raise AssertionError(f"{exc!r}\nworker log tail:\n{worker_log_tail(worker)}") from exc
    finally:
        kill_worker(worker)
        stop_proc(renderer)


# --- the stop through the real HTTP API and the real worker ------------------

STOP_DETAIL = "Stopped. What was finished is kept; you can continue it."


async def _wait_for_render_job(
    database_url: str, spool: Path, revision_id: str, *, timeout_s: float = 120.0
) -> None:
    """Wait until the video is in the scene/render stage with a submitted job."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        row = await asyncio.to_thread(revision_row, database_url, revision_id)
        if (
            row is not None
            and row["state"] in ("animating", "rendering")
            and _spool_has_pending_job(spool)
        ):
            return
        await asyncio.sleep(0.1)
    raise TimeoutError("revision never reached a submitted render job")


def _outbox_row(database_url: str, outbox_id: str) -> dict[str, str] | None:
    import uuid

    from sqlalchemy import text

    from studio.director.db import get_sync_engine

    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        row = (
            conn.execute(
                text("SELECT job_type, state FROM job_outbox WHERE id = :id"),
                {"id": uuid.UUID(outbox_id)},
            )
            .mappings()
            .first()
        )
    return dict(row) if row else None


def _seed_produce(database_url: str, ids: dict[str, str]) -> str:
    run_id = make_run(database_url, ids["project_id"], kind="produce", note="Produce it")
    return add_outbox(
        database_url,
        job_type="start_produce",
        target_id=ids["revision_id"],
        run_id=run_id,
        payload={
            "project_id": ids["project_id"],
            "candidate_id": ids["candidate_id"],
            "revision_id": ids["revision_id"],
        },
    )


async def test_stop_via_http_api_reaches_worker_and_retry_continues(
    database_url: str,
    dbos_schema: str,
    tmp_path: Path,
    api_base: str,
) -> None:
    """The full path: POST /api/revisions/{id}/stop writes a job, the real
    worker cancels the running video within seconds, keeps the checkpoints and
    marks it failed with the plain reason; retry continues from the saved work.
    """
    ids = seed_base(database_url)
    _seed_produce(database_url, ids)
    spool = tmp_path / "spool"
    work_dir = tmp_path / "work"
    model_log = tmp_path / "models.jsonl"
    renderer = _start_slow_renderer(spool, 6000)
    worker = spawn_real_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=work_dir,
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id=new_executor_id("prodintake-stop-http"),
        model_log=model_log,
        log_path=tmp_path / "worker.log",
    )
    try:
        await _wait_for_render_job(database_url, spool, ids["revision_id"])

        started = time.monotonic()
        async with httpx.AsyncClient(base_url=api_base, timeout=20) as client:
            resp = await client.post(f"/api/revisions/{ids['revision_id']}/stop")
            assert resp.status_code == 202, resp.text
            assert resp.json()["state"] in ("animating", "rendering"), resp.text
        row = await wait_state_async(
            database_url, ids["revision_id"], {"failed", "ready"}, timeout_s=15
        )
        settle_s = time.monotonic() - started
        assert row["state"] == "failed", row
        assert row["error"] == "Stopped by owner", row["error"]
        assert row["detail"] == STOP_DETAIL, row["detail"]
        # The cancel settled within the 10 s budget plus dispatch and polling.
        assert settle_s < 15.0, f"stop took {settle_s:.1f}s"

        # Completed work is kept: the script checkpoint survived the stop.
        checkpoints = work_dir / ids["revision_id"] / "checkpoints"
        assert checkpoints.is_dir(), "work directory with checkpoints was lost"
        assert any(checkpoints.glob("*.json")), list(checkpoints.iterdir())

        # The script stage was not redone: the checkpoint was reused. The
        # script-quality writer's calls all carry scripting_* roles; none may
        # happen again once the retry starts.
        def _scripting_calls() -> int:
            return sum(
                1
                for line in model_log.read_text().splitlines()
                if line.strip() and json.loads(line)["role"].startswith("scripting_")
            )

        scripting_calls_before = _scripting_calls()

        # Retry through the HTTP API continues from the saved work.
        async with httpx.AsyncClient(base_url=api_base, timeout=20) as client:
            resp = await client.post(f"/api/revisions/{ids['revision_id']}/retry")
            assert resp.status_code == 202, resp.text
        await wait_requeued(database_url, ids["revision_id"])
        ready = await wait_state_async(
            database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=150
        )
        assert ready["state"] == "ready", ready.get("error")
        assert ready["render_sha256"]
        assert _scripting_calls() == scripting_calls_before, (
            "the script stage ran again after retry"
        )
    except Exception as exc:
        from tests.director.test_production_intake_support import worker_log_tail

        raise AssertionError(f"{exc!r}\nworker log tail:\n{worker_log_tail(worker)}") from exc
    finally:
        kill_worker(worker)
        stop_proc(renderer)


async def test_queued_video_stopped_before_the_worker_starts_never_starts(
    database_url: str,
    dbos_schema: str,
    tmp_path: Path,
    api_base: str,
) -> None:
    """A stop that arrives while the video is still queued keeps the not-yet-
    started job from ever starting, even across a worker that starts later."""
    ids = seed_base(database_url)
    start_outbox = _seed_produce(database_url, ids)
    spool = tmp_path / "spool"
    model_log = tmp_path / "models.jsonl"
    renderer = _start_slow_renderer(spool, 6000)
    try:
        # The owner stops before any worker exists: the job is durable.
        async with httpx.AsyncClient(base_url=api_base, timeout=20) as client:
            resp = await client.post(f"/api/revisions/{ids['revision_id']}/stop")
            assert resp.status_code == 202, resp.text

        worker = spawn_real_worker(
            database_url=database_url,
            media_dir=tmp_path / "media",
            work_dir=tmp_path / "work",
            spool=spool,
            dbos_schema=dbos_schema,
            executor_id=new_executor_id("prodintake-stop-queued"),
            model_log=model_log,
            log_path=tmp_path / "worker.log",
        )
        try:
            row = await wait_state_async(
                database_url, ids["revision_id"], {"failed", "ready"}, timeout_s=60
            )
            assert row["state"] == "failed", row
            assert row["error"] == "Stopped by owner", row["error"]
            assert row["detail"] == STOP_DETAIL, row["detail"]
            # The queued start job was pulled, never dispatched or started.
            start_row = await asyncio.to_thread(_outbox_row, database_url, start_outbox)
            assert start_row is not None and start_row["state"] == "failed", start_row
            # No stage of the video ran: the model log stayed empty.
            assert not model_log.exists() or not model_log.read_text().strip(), (
                model_log.read_text()[:500] if model_log.exists() else ""
            )
        finally:
            kill_worker(worker)
    except Exception as exc:
        from tests.director.test_production_intake_support import worker_log_tail

        raise AssertionError(f"{exc!r}\nworker log tail:\n{worker_log_tail(worker)}") from exc
    finally:
        stop_proc(renderer)


async def test_stop_survives_a_worker_restart_between_request_and_cancel(
    database_url: str,
    dbos_schema: str,
    tmp_path: Path,
    api_base: str,
) -> None:
    """Stop while the worker renders, kill the worker right away: the restarted
    worker still settles the stop (the job is durable, the cancel survives)."""
    ids = seed_base(database_url)
    _seed_produce(database_url, ids)
    spool = tmp_path / "spool"
    work_dir = tmp_path / "work"
    renderer = _start_slow_renderer(spool, 6000)
    executor_id = new_executor_id("prodintake-stop-restart")
    worker1 = spawn_real_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=work_dir,
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id=executor_id,
        log_path=tmp_path / "w1.log",
    )
    worker2 = None
    try:
        await _wait_for_render_job(database_url, spool, ids["revision_id"])
        async with httpx.AsyncClient(base_url=api_base, timeout=20) as client:
            resp = await client.post(f"/api/revisions/{ids['revision_id']}/stop")
            assert resp.status_code == 202, resp.text
        # Kill the worker right after the request: the cancel may not have run.
        kill_worker(worker1)
        worker2 = spawn_real_worker(
            database_url=database_url,
            media_dir=tmp_path / "media",
            work_dir=work_dir,
            spool=spool,
            dbos_schema=dbos_schema,
            executor_id=executor_id,
            log_path=tmp_path / "w2.log",
        )
        row = await wait_state_async(
            database_url, ids["revision_id"], {"failed", "ready"}, timeout_s=120
        )
        assert row["state"] == "failed", row
        assert row["error"] == "Stopped by owner", row["error"]
        assert row["detail"] == STOP_DETAIL, row["detail"]
    except Exception as exc:
        from tests.director.test_production_intake_support import worker_log_tail

        raise AssertionError(
            f"{exc!r}\nworker log tail:\n{worker_log_tail(worker2 or worker1)}"
        ) from exc
    finally:
        close_worker(worker1)
        if worker2 is not None:
            close_worker(worker2)
        stop_proc(renderer)
