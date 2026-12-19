"""Helpers and worker-process setup hooks for the production intake tests.

The tests drive the REAL ``studio worker`` entry point (the pyproject console
script) against a private database, with the offline fakes from
tests/production_creative (fake_renderer.py, scripted models) loaded into the
worker process through STUDIO_CREATIVE_TEST_SETUP - the same hook mechanism
the standalone creative worker script uses.

Pytest collects this file as a test module (matching test_production_intake*)
but it holds no test functions; it is imported by the sibling test files and
by the worker subprocess through the setup hooks below.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[2]
STUDIO_BIN = Path(sys.executable).parent / "studio"


# --- database and API builders (used by the test_production_intake* fixtures) --


@asynccontextmanager
async def serve_api(database_url: str, tmp_path: Path) -> AsyncIterator[str]:
    """The real HTTP API (uvicorn on a free port) against the test database."""
    import uvicorn
    from tests.core.conftest import _ReadyServer

    from studio.app import create_app
    from studio.config import Settings

    settings = Settings(
        database_url=database_url,
        media_dir=tmp_path / "api-media",
        allowed_origins="http://testserver,http://localhost",
        inference_api_key=None,
        roles="api",
    )
    app = create_app(settings)
    server = _ReadyServer(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="off")
    )
    serving = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            await server.ready.wait()
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        server.force_exit = True
        await asyncio.wait_for(serving, timeout=10)


# --- worker process setup hooks (run inside the worker subprocess) ----------


def setup_happy() -> None:
    """Full offline creative pipeline: scripted models, fake speech/checks."""
    from tests.production_creative.scripted_setup import setup_subprocess_worker

    setup_subprocess_worker()


def setup_no_key() -> None:
    """The first model call fails the way a missing inference key fails.

    No network is touched: the model factory raises a plain RuntimeError, which
    is what the workflow must surface as a plain failure reason.
    """
    from pydantic_ai.messages import ModelMessage, ModelResponse
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from studio.director.config import set_model_override

    def factory(model_name: str, role_hint: str) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            raise RuntimeError("no inference key configured")

        return FunctionModel(respond)

    set_model_override(factory)


def setup_research_and_creative() -> None:
    """Director research models plus the creative happy fakes.

    Role hints decide the factory: creative_* and scripting_* roles get the
    scripted creative pipeline, everything else the scripted research director.
    The full offline creative fakes (speech, checks, timing stubs) install
    first so the videos never touch a real backend. Research search and fetch
    stay offline too.
    """
    from tests.director.scripted_models import (
        ScriptedResearchProvider,
        _fake_resolve,
        _make_fake_fetch_transport,
        make_scripted_model_factory,
    )
    from tests.production_creative.scripted_setup import (
        make_model_factory,
        setup_subprocess_worker,
    )

    from studio.director.config import set_model_override
    from studio.director.explore_steps import set_research_test_hooks

    setup_subprocess_worker()
    creative = make_model_factory(os.environ.get("STUDIO_CREATIVE_SCENARIO", "happy"))
    director = make_scripted_model_factory("two_rounds")

    def factory(model_name: str, role_hint: str) -> Any:
        if role_hint.startswith("creative_") or role_hint.startswith("scripting_"):
            return creative(model_name, role_hint)
        return director(model_name, role_hint)

    set_model_override(factory)
    set_research_test_hooks(
        search_providers=[ScriptedResearchProvider()],
        fetch_transport=_make_fake_fetch_transport(),
        fetch_resolver=_fake_resolve,
    )


# --- worker process management ----------------------------------------------


def spawn_real_worker(
    *,
    database_url: str,
    media_dir: Path,
    work_dir: Path,
    spool: Path,
    dbos_schema: str,
    executor_id: str,
    setup_hook: str = "tests.director.test_production_intake_support:setup_happy",
    extra_env: dict[str, str] | None = None,
    hook_dir: Path | None = None,
    pause_step: str = "",
    model_log: Path | None = None,
    log_path: Path | None = None,
) -> subprocess.Popen:
    """Start the real `studio worker` entry point in a subprocess."""
    env = os.environ.copy()
    env.update(
        {
            "STUDIO_DATABASE_URL": database_url,
            "STUDIO_MEDIA_DIR": str(media_dir),
            "STUDIO_DBOS_SCHEMA": dbos_schema,
            "STUDIO_EXECUTOR_ID": executor_id,
            "STUDIO_RENDERER_SPOOL": str(spool),
            "STUDIO_CREATIVE_WORK_DIR": str(work_dir),
            "STUDIO_CREATIVE_TEST_SETUP": setup_hook,
            "STUDIO_CREATIVE_RENDER_POLL_S": "0.03",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    if extra_env:
        env.update(extra_env)
    if hook_dir is not None:
        env["STUDIO_CREATIVE_HOOK_DIR"] = str(hook_dir)
    if pause_step:
        env["STUDIO_CREATIVE_PAUSE_STEP"] = pause_step
    if model_log is not None:
        env["STUDIO_CREATIVE_MODEL_LOG"] = str(model_log)
    log_path = log_path or Path(os.devnull)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(log_path, "wb")
    from tests.production_creative.helpers import track_proc

    proc = track_proc(
        subprocess.Popen(
            [str(STUDIO_BIN), "worker"],
            cwd=BACKEND,
            env=env,
            stdout=handle,
            stderr=subprocess.STDOUT,
        )
    )
    proc._creative_log_fh = handle  # type: ignore[attr-defined]
    proc._creative_log_path = log_path  # type: ignore[attr-defined]
    return proc


def expected_script_line_count() -> int:
    """How many script lines the scripted pipeline writes.

    The script-quality writer cuts the scripted spoken text (SCRIPTING_SPOKEN)
    into lines with the production code, so the count follows the scripted
    setup instead of being hard-coded in a test.
    """
    from tests.production_creative.scripted_setup import SCRIPTING_SPOKEN

    from studio.production.creative.scripting.rules import cut_to_lines

    return len(cut_to_lines(SCRIPTING_SPOKEN))


def worker_log_tail(proc: subprocess.Popen, limit: int = 3000) -> str:
    path = getattr(proc, "_creative_log_path", None)
    if path is None or not Path(path).is_file():
        return ""
    return Path(path).read_text(encoding="utf-8", errors="replace")[-limit:]


def _safe(step: str) -> str:
    return step.replace("/", "_").replace(":", "_")


def wait_pause(
    hook_dir: Path,
    step: str,
    proc: subprocess.Popen,
    timeout_s: float = 45.0,
    database_url: str | None = None,
    dbos_schema: str | None = None,
) -> None:
    """Wait until the worker pauses inside *step* (crash-test hook)."""
    target = hook_dir / f"paused_{_safe(step)}.json"
    deadline = time.time() + timeout_s
    schema_seen_at: float | None = None
    while time.time() < deadline:
        if target.is_file():
            return
        if proc.poll() is not None:
            raise AssertionError(worker_log_tail(proc))
        if database_url and dbos_schema and schema_seen_at is None:
            from sqlalchemy import text

            from studio.director.db import get_sync_engine

            try:
                eng = get_sync_engine(database_url)
                with eng.connect() as conn:
                    exists = conn.execute(
                        text("SELECT 1 FROM pg_namespace WHERE nspname = :s"),
                        {"s": dbos_schema},
                    ).first()
                if exists:
                    schema_seen_at = time.time()
            except Exception:  # noqa: BLE001 - diagnostics must never mask the wait
                pass
        time.sleep(0.05)
    diag = ""
    if database_url:
        from sqlalchemy import text

        from studio.director.db import get_sync_engine

        try:
            eng = get_sync_engine(database_url)
            with eng.connect() as conn:
                rows = conn.execute(
                    text("SELECT job_type, state, target_id FROM job_outbox ORDER BY created_at")
                ).all()
                runs = conn.execute(text("SELECT kind, state, workflow_id FROM run")).all()
                schemas = (
                    conn.execute(
                        text(
                            "SELECT nspname FROM pg_namespace "
                            "WHERE nspname LIKE 'dbos_test_%' ORDER BY 1"
                        )
                    )
                    .scalars()
                    .all()
                )
            diag = f"\noutbox rows: {rows}\nruns: {runs}\ndbos schemas: {schemas}"
            if dbos_schema:
                diag += f"\nthis test's schema {dbos_schema!r} first seen at: {schema_seen_at}"
                with eng.connect() as conn:
                    wf = conn.execute(
                        text(
                            f"SELECT workflow_uuid, status, executor_id "
                            f"FROM {dbos_schema}.workflow_status ORDER BY created_at"
                        )
                    ).all()
                diag += f"\nworkflow_status: {wf}"
        except Exception as exc:  # noqa: BLE001 - diagnostics must never mask the wait
            diag += f"\n(diagnostic failed: {exc!r})"
    raise TimeoutError(f"pause marker {target} not seen; log tail:\n{worker_log_tail(proc)}{diag}")


def kill_worker(proc: subprocess.Popen) -> None:
    os.kill(proc.pid, 9)
    proc.wait(timeout=5)


# --- polling helpers ----------------------------------------------------------


async def wait_state_async(
    database_url: str,
    revision_id: str,
    states: set[str],
    *,
    timeout_s: float = 60.0,
    hard_timeout_s: float | None = None,
) -> dict[str, Any]:
    """Async wrapper around the progress-aware wait_state poll.

    timeout_s is a quiet budget: it extends while the revision keeps showing
    progress (state/detail/progress/updated_at changes) and hard-caps at 4x,
    so a loaded host slows the test instead of failing it.
    """
    from tests.production_creative.helpers import wait_state

    return await asyncio.to_thread(
        lambda: wait_state(
            database_url, revision_id, states, timeout_s=timeout_s, hard_timeout_s=hard_timeout_s
        )
    )


async def wait_detail_contains(
    database_url: str,
    revision_id: str,
    phrase: str,
    *,
    timeout_s: float = 30.0,
    hard_timeout_s: float | None = None,
) -> str:
    """Wait until the revision's detail line contains *phrase*.

    The quiet budget extends while the revision keeps moving (a changed
    state/detail/progress/updated_at fingerprint), because a loaded host can
    take minutes to walk a video through script, narration and scene steps
    before the detail line ever names the thing being waited for. Hard cap:
    4x timeout_s.
    """
    from tests.production_creative.helpers import revision_progress_key, revision_row

    hard_deadline = time.time() + (timeout_s * 4 if hard_timeout_s is None else hard_timeout_s)
    quiet_deadline = time.time() + timeout_s
    last_key: tuple | None | object = object()  # first observed row counts as progress
    last = ""
    while True:
        row = await asyncio.to_thread(revision_row, database_url, revision_id)
        now = time.time()
        if row is not None:
            last = str(row.get("detail") or "")
            if phrase in last:
                return last
            key = revision_progress_key(row)
            if key != last_key:
                last_key = key
                quiet_deadline = now + timeout_s
        if now >= quiet_deadline or now >= hard_deadline:
            break
        await asyncio.sleep(0.1)
    raise TimeoutError(f"detail never contained {phrase!r}; last={last!r}")


async def wait_requeued(database_url: str, revision_id: str, *, timeout_s: float = 30.0) -> None:
    """Wait until a re-queued revision is no longer 'failed'.

    The retry route's session commits in the FastAPI dependency teardown,
    which runs after the 202 response is sent, so the new state becomes
    visible a moment after the client sees the response; polling right away
    could otherwise read the stale 'failed' as the final outcome.
    """
    from tests.production_creative.helpers import revision_row

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        row = await asyncio.to_thread(revision_row, database_url, revision_id)
        if row is not None and row["state"] != "failed":
            return
        await asyncio.sleep(0.05)
    raise TimeoutError(f"revision {revision_id} was never re-queued")


async def wait_outbox_rows(
    database_url: str, job_type: str, count: int, *, timeout_s: float = 30.0
) -> list[dict[str, Any]]:
    from sqlalchemy import text

    from studio.director.db import get_sync_engine

    def _rows() -> list[dict[str, Any]]:
        eng = get_sync_engine(database_url)
        with eng.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT id, target_id, run_id, payload, state FROM job_outbox "
                        "WHERE job_type = :jt ORDER BY created_at"
                    ),
                    {"jt": job_type},
                )
                .mappings()
                .all()
            )
            return [dict(r) for r in rows]

    deadline = time.time() + timeout_s
    rows: list[dict[str, Any]] = []
    while time.time() < deadline:
        rows = await asyncio.to_thread(_rows)
        if len(rows) >= count:
            return rows
        await asyncio.sleep(0.1)
    raise TimeoutError(f"only {len(rows)} {job_type} rows appeared; wanted {count}")


def count_rows(database_url: str, query: str, **params: Any) -> int:
    from sqlalchemy import text

    from studio.director.db import get_sync_engine

    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        return int(conn.execute(text(query), params).scalar_one())


def gate_log_entries(gate_log: Path) -> list[dict[str, Any]]:
    import json

    if not gate_log.is_file():
        return []
    return [json.loads(line) for line in gate_log.read_text().splitlines() if line.strip()]


def new_executor_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"
