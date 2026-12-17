"""Web serving and process roles.

Covers: static SPA serving gated by STUDIO_FRONTEND_DIR (cache headers,
path-traversal safety, API priority), /healthz + /readyz, the `studio serve`
/ `studio worker` CLI wiring, and the guarantee that two real worker
processes never claim the same job twice.
"""

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from studio.app import create_app
from studio.config import Settings

ASSET_CACHE = "public, max-age=31536000, immutable"
NO_CACHE = "no-cache"
INDEX_MARKER = "<title>studio</title>"
SECRET = "SECRET OUTSIDE THE BUILD"


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    build = tmp_path / "dist"
    (build / "assets").mkdir(parents=True)
    (build / "index.html").write_text(f"<!doctype html>{INDEX_MARKER}")
    (build / "assets" / "app-abc12345.js").write_text("console.log(1)")
    (build / "assets" / "style-def67890.css").write_text("body{}")
    (build / "favicon.ico").write_bytes(b"\x00\x01")
    (tmp_path / "secret.txt").write_text(SECRET)
    return build


@pytest.fixture
async def frontend_client(database_url, dist, tmp_path):
    settings = Settings(
        database_url=database_url,
        media_dir=tmp_path / "media",
        frontend_dir=dist,
    )
    app = create_app(settings)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            yield client
    finally:
        await app.state.engine.dispose()


async def test_root_serves_index_without_cache(frontend_client):
    res = await frontend_client.get("/")
    assert res.status_code == 200
    assert INDEX_MARKER in res.text
    assert res.headers["cache-control"] == NO_CACHE


async def test_unknown_page_falls_back_to_index(frontend_client):
    res = await frontend_client.get("/projects")
    assert res.status_code == 200
    assert INDEX_MARKER in res.text
    assert res.headers["cache-control"] == NO_CACHE


async def test_hashed_assets_get_long_cache(frontend_client):
    res = await frontend_client.get("/assets/app-abc12345.js")
    assert res.status_code == 200
    assert res.text == "console.log(1)"
    assert res.headers["cache-control"] == ASSET_CACHE


async def test_missing_asset_is_not_the_home_page(frontend_client):
    res = await frontend_client.get("/assets/app-old00000.js")
    assert res.status_code == 404
    assert INDEX_MARKER not in res.text


async def test_non_asset_file_is_not_immutable(frontend_client):
    res = await frontend_client.get("/favicon.ico")
    assert res.status_code == 200
    assert res.headers["cache-control"] == NO_CACHE


async def test_unknown_api_path_is_json_404(frontend_client):
    res = await frontend_client.get("/api/nope")
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "not_found"


async def test_health_and_ready_win_over_catch_all(frontend_client):
    healthz = await frontend_client.get("/healthz")
    assert healthz.status_code == 200
    assert healthz.json()["status"] == "ok"
    readyz = await frontend_client.get("/readyz")
    assert readyz.status_code == 200
    assert readyz.json()["status"] == "ready"
    assert readyz.json()["revision"]


@pytest.mark.parametrize(
    "target",
    [
        "/%2e%2e/secret.txt",  # encoded dot-dot
        "/..%2fsecret.txt",  # encoded slash
        "/%2e%2e%2f%2e%2e%2fetc%2fpasswd",
        "/assets/%2e%2e%2f%2e%2e%2fsecret.txt",
        "/%00/secret.txt",  # NUL byte
        "//etc/passwd",  # absolute path behind the root slash
    ],
)
async def test_traversal_and_encoded_paths_never_escape(frontend_client, target):
    res = await frontend_client.get(target)
    assert res.status_code in (200, 404)
    assert SECRET not in res.text
    if res.status_code == 404:
        assert res.json()["error"]["code"] == "not_found"


async def test_symlink_outside_build_is_not_served(frontend_client, dist, tmp_path):
    (dist / "leak.txt").symlink_to(tmp_path / "secret.txt")
    res = await frontend_client.get("/leak.txt")
    # Falls back to the SPA shell instead of following the symlink out.
    assert res.status_code == 200
    assert INDEX_MARKER in res.text
    assert SECRET not in res.text


async def test_without_frontend_dir_no_pages_are_served(database_url, tmp_path):
    settings = Settings(database_url=database_url, media_dir=tmp_path / "media")
    app = create_app(settings)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            assert (await client.get("/")).status_code == 404
            res = await client.get("/projects")
            assert res.status_code == 404
            assert res.json()["error"]["code"] == "not_found"
            assert (await client.get("/healthz")).status_code == 200
    finally:
        await app.state.engine.dispose()


async def test_missing_build_answers_json_404(database_url, tmp_path):
    settings = Settings(
        database_url=database_url,
        media_dir=tmp_path / "media",
        frontend_dir=tmp_path / "no-such-build",
    )
    app = create_app(settings)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            res = await client.get("/")
            assert res.status_code == 404
            assert res.json()["error"]["message"] == "frontend build not present"
    finally:
        await app.state.engine.dispose()


def test_empty_frontend_dir_means_no_pages(monkeypatch):
    monkeypatch.setenv("STUDIO_FRONTEND_DIR", "")
    assert Settings().frontend_dir is None
    assert Settings(frontend_dir="").frontend_dir is None


# --- CLI wiring -----------------------------------------------------------------


def test_cli_worker_runs_worker_without_http(monkeypatch):
    import studio.core.cli as cli

    ran: list[object] = []

    async def fake_run_worker(settings):
        ran.append(settings)

    monkeypatch.setattr(cli, "_run_worker", fake_run_worker)
    assert cli.main(["worker"]) == 0
    assert len(ran) == 1


def test_cli_serve_worker_only_runs_worker_without_http(monkeypatch):
    import studio.core.cli as cli

    ran: list[object] = []

    async def fake_run_worker(settings):
        ran.append(settings)

    monkeypatch.setattr(cli, "_run_worker", fake_run_worker)
    monkeypatch.setattr(cli.uvicorn, "run", lambda *a, **k: pytest.fail("uvicorn.run called"))
    monkeypatch.setenv("STUDIO_ROLES", "worker")
    assert cli.main(["serve"]) == 0
    assert len(ran) == 1


def test_cli_serve_api_only_uses_uvicorn(monkeypatch):
    import studio.core.cli as cli

    calls: list[tuple] = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda *a, **k: calls.append((a, k)))
    monkeypatch.setenv("STUDIO_ROLES", "api")
    assert cli.main(["serve"]) == 0
    assert calls and calls[0][1].get("factory") is True


# --- Two real worker processes must not duplicate work ----------------------------

#: Runs the same DirectorWorker code path as `studio worker` (DBOS launch +
#: queue registration), claims whatever is pending once, prints how many jobs
#: it claimed, then stays up long enough for the enqueued workflow to run.
_WORKER_SCRIPT = """
import asyncio
import os

from studio.config import Settings
from studio.director.intake import DirectorWorker
from studio.director.workflows import register_director_queues_async


async def run() -> None:
    settings = Settings()
    worker = DirectorWorker(
        settings,
        executor_id=os.environ["TEST_EXECUTOR_ID"],
        dbos_schema=os.environ["TEST_DBOS_SCHEMA"],
        poll_interval_s=0.1,
    )
    # Same setup as DirectorWorker.start(), without the background intake
    # loop, so the explicit drain below is the only claimer in this process.
    worker.launch_dbos(register_queues=False)
    await register_director_queues_async()
    claimed = await worker.drain_once()
    print(f"CLAIMED {claimed}", flush=True)
    await asyncio.sleep(float(os.environ.get("TEST_RUN_SECONDS", "5")))
    await worker.stop(destroy_dbos=True)


asyncio.run(run())
"""


def _race_two_workers(env: dict) -> list[tuple[int | None, str]]:
    """Start two worker processes at once (so they race), wait, collect results."""
    procs = []
    for index in (1, 2):
        proc_env = {
            **env,
            "TEST_EXECUTOR_ID": f"serving-dedup-{index}-{uuid.uuid4().hex[:6]}",
        }
        procs.append(
            subprocess.Popen(
                [sys.executable, "-c", _WORKER_SCRIPT],
                env=proc_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
        )
    results = []
    for proc in procs:
        out = proc.communicate(timeout=180)[0]
        results.append((proc.returncode, out))
    return results


async def test_two_worker_processes_do_not_duplicate_work(database_url, db_session, tmp_path):
    # One running task with a pending stop_task job in the outbox.
    run_id, task_id, outbox_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await db_session.execute(
        text(
            "INSERT INTO run (id, project_id, kind, state, created_at, updated_at) "
            "VALUES (:id, NULL, 'explore', 'running', now(), now())"
        ),
        {"id": run_id},
    )
    await db_session.execute(
        text(
            "INSERT INTO task (id, run_id, project_id, title, goal, capabilities, state, "
            "detail, error, workflow_id, started_at, finished_at, created_at, updated_at) "
            "VALUES (:id, :rid, NULL, 'stop me', '', '[]', 'running', '', NULL, NULL, "
            "now(), NULL, now(), now())"
        ),
        {"id": task_id, "rid": run_id},
    )
    await db_session.execute(
        text(
            "INSERT INTO job_outbox (id, job_type, target_id, run_id, payload, state) "
            "VALUES (:id, 'stop_task', :tid, NULL, '{}'::jsonb, 'pending')"
        ),
        {"id": outbox_id, "tid": task_id},
    )
    await db_session.commit()

    schema = f"dbos_serving_{uuid.uuid4().hex[:8]}"
    env = {
        **os.environ,
        "STUDIO_DATABASE_URL": database_url,
        "STUDIO_MEDIA_DIR": str(tmp_path / "media"),
        "TEST_DBOS_SCHEMA": schema,
        "TEST_RUN_SECONDS": "5",
    }
    try:
        results = await asyncio.to_thread(_race_two_workers, env)
    finally:
        await db_session.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await db_session.commit()

    for returncode, out in results:
        assert returncode == 0, out
    claimed = sum(
        int(line.split()[1])
        for _, out in results
        for line in out.splitlines()
        if line.startswith("CLAIMED ")
    )
    # Exactly one of the two processes claimed the single pending job.
    assert claimed == 1
    # The job ran to completion exactly once: task cancelled, outbox done.
    task_state = (
        await db_session.execute(text("SELECT state FROM task WHERE id = :id"), {"id": task_id})
    ).scalar_one()
    assert task_state == "cancelled"
    outbox_state = (
        await db_session.execute(
            text("SELECT state FROM job_outbox WHERE id = :id"), {"id": outbox_id}
        )
    ).scalar_one()
    assert outbox_state == "done"
