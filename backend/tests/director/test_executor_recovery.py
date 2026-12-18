"""A restarted director continues the pending work of a dead executor.

The executor id used to be ``director-<hostname>``: recreating the container
(or any Kubernetes restart) gave the director a new id, and DBOS startup
recovery - which only continues workflows of *this* executor id - never picked
up the old executor's PENDING workflows, stranding them forever. A starting
director now reclaims the PENDING workflows of executor ids whose liveness
lock is gone (a session-level advisory lock that dies with the process), and
leaves the work of live executors alone.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from tests.director.test_crash_and_concurrency import (
    _insert_finalized_capture,
    _stop_proc,
    _wait_db,
    _wait_marker,
)

from studio.director.db import get_sync_engine

BACKEND_DIR = Path(__file__).resolve().parents[2]


def _spawn_worker(
    *,
    database_url: str,
    media_dir: Path,
    hook_dir: Path,
    dbos_schema: str,
    executor_id: str,
    pause_step: str = "",
    log_path: Path,
    extra_env: dict[str, str] | None = None,
) -> subprocess.Popen:
    env = os.environ.copy()
    env.update(
        {
            "STUDIO_DATABASE_URL": database_url,
            "STUDIO_MEDIA_DIR": str(media_dir),
            "STUDIO_DBOS_SCHEMA": dbos_schema,
            "STUDIO_EXECUTOR_ID": executor_id,
            "STUDIO_DIRECTOR_HOOK_DIR": str(hook_dir),
            "STUDIO_DIRECTOR_PAUSE_STEP": pause_step,
            "STUDIO_DIRECTOR_TEST_SETUP": (
                "tests.director.scripted_models:setup_subprocess_scripted_worker"
            ),
            "STUDIO_TEST_SCENARIO": "happy",
            "STUDIO_TEST_ASR_TEXT": "Explain how DeepSeek PLE weights work.",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    if extra_env:
        env.update(extra_env)
    fh = open(log_path, "wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "studio.director.worker"],
        cwd=BACKEND_DIR,
        env=env,
        stdout=fh,
        stderr=subprocess.STDOUT,
    )
    proc._test_log_fh = fh  # type: ignore[attr-defined]
    proc._test_log_path = log_path  # type: ignore[attr-defined]
    return proc


def _kill(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        os.kill(proc.pid, signal.SIGKILL)
    proc.wait(timeout=5)
    fh = getattr(proc, "_test_log_fh", None)
    if fh is not None:
        fh.close()


def _workflow_row(database_url: str, dbos_schema: str, workflow_id: str) -> tuple | None:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        return conn.execute(
            text(
                f"SELECT status, executor_id FROM {dbos_schema}.workflow_status "
                "WHERE workflow_uuid = :wfid"
            ),
            {"wfid": workflow_id},
        ).first()


def _wait_workflow_state(
    database_url: str,
    dbos_schema: str,
    workflow_id: str,
    statuses: set[str],
    timeout_s: float = 30.0,
) -> tuple:
    deadline = time.time() + timeout_s
    row: tuple | None = None
    while time.time() < deadline:
        row = _workflow_row(database_url, dbos_schema, workflow_id)
        if row is not None and row[0] in statuses:
            return row
        time.sleep(0.1)
    raise TimeoutError(f"workflow {workflow_id} never reached {statuses}; last={row}")


def _assert_research_done_once(database_url: str) -> None:
    """The scripted happy chain ran exactly once (no duplicate side effects)."""
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        owner = conn.execute(text("SELECT count(*) FROM message WHERE role = 'owner'")).scalar_one()
        assert owner == 1
        assert (
            conn.execute(text("SELECT count(*) FROM message WHERE role = 'director'")).scalar_one()
            == 2
        )
        assert conn.execute(text("SELECT count(*) FROM project")).scalar_one() == 1
        assert conn.execute(text("SELECT count(*) FROM task")).scalar_one() == 2
        assert conn.execute(text("SELECT count(*) FROM claim")).scalar_one() == 3
        assert conn.execute(text("SELECT count(*) FROM candidate")).scalar_one() == 4
        assert (
            conn.execute(
                text("SELECT count(*) FROM artifact WHERE kind = 'mental_object'")
            ).scalar_one()
            == 1
        )
        assert (
            conn.execute(
                text("SELECT count(*) FROM artifact WHERE kind = 'treatments'")
            ).scalar_one()
            == 1
        )
        seqs = conn.execute(text("SELECT seq FROM event ORDER BY seq ASC")).scalars().all()
        assert seqs == list(range(1, len(seqs) + 1))
        msg_created = conn.execute(
            text(
                "SELECT entity_id, count(*) FROM event "
                "WHERE name = 'message.created' GROUP BY entity_id"
            )
        ).all()
        assert all(cnt == 1 for _eid, cnt in msg_created)


async def test_dead_executor_pending_workflow_continues_under_new_executor(
    database_url: str, tmp_path: Path, dbos_schema: str
) -> None:
    """Executor A starts the workflow and is killed; a worker with executor B
    reclaims the PENDING workflow and finishes it exactly once."""
    media_dir = tmp_path / "media"
    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir(parents=True)
    cap_id = uuid.uuid4()
    _insert_finalized_capture(database_url, media_dir, cap_id)

    proc_a = _spawn_worker(
        database_url=database_url,
        media_dir=media_dir,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id="foreign-recover-a",
        pause_step="transcribe.before_asr",
        log_path=tmp_path / "a.log",
    )
    try:
        _wait_marker(hook_dir, "paused:transcribe.before_asr", proc_a, timeout_s=30.0)
        _kill(proc_a)
        # The killed executor's workflow row is PENDING under executor A.
        row = _workflow_row(database_url, dbos_schema, f"transcribe-{cap_id}")
        assert row is not None and row[0] == "PENDING" and row[1] == "foreign-recover-a", row
    finally:
        _stop_proc(proc_a)

    (hook_dir / "release_transcribe.before_asr").write_text("go", encoding="utf-8")
    proc_b = _spawn_worker(
        database_url=database_url,
        media_dir=media_dir,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id="foreign-recover-b",
        log_path=tmp_path / "b.log",
    )
    eng = get_sync_engine(database_url)
    try:

        def _is_done(e):
            with e.connect() as c:
                runs = (
                    c.execute(text("SELECT state FROM run WHERE kind <> 'produce'")).scalars().all()
                )
                tjob = c.execute(
                    text("SELECT state FROM transcription_job WHERE capture_id = :cid"),
                    {"cid": cap_id},
                ).scalar_one()
                return tjob == "done" and runs and all(r == "done" for r in runs)

        _wait_db(eng, _is_done, timeout_s=60.0)
        # The recovered workflow ran under the new executor, not the dead one.
        row = _wait_workflow_state(
            database_url, dbos_schema, f"transcribe-{cap_id}", {"SUCCESS"}, timeout_s=5.0
        )
        assert row[1] == "foreign-recover-b", row
        _assert_research_done_once(database_url)
    finally:
        _stop_proc(proc_b)


async def test_live_other_executor_is_not_stolen(
    database_url: str, tmp_path: Path, dbos_schema: str
) -> None:
    """A second worker starting while executor A is alive and running must not
    reclaim A's PENDING workflow (the liveness lock says A is alive)."""
    media_dir = tmp_path / "media"
    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir(parents=True)
    cap_id = uuid.uuid4()
    _insert_finalized_capture(database_url, media_dir, cap_id)

    proc_a = _spawn_worker(
        database_url=database_url,
        media_dir=media_dir,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id="foreign-live-a",
        pause_step="transcribe.before_asr",
        log_path=tmp_path / "a.log",
    )
    proc_b = None
    try:
        _wait_marker(hook_dir, "paused:transcribe.before_asr", proc_a, timeout_s=30.0)
        # B starts while A is paused mid-workflow (no release file: A holds the
        # pause for up to 60 s and its liveness lock the whole time).
        proc_b = _spawn_worker(
            database_url=database_url,
            media_dir=media_dir,
            hook_dir=hook_dir,
            dbos_schema=dbos_schema,
            executor_id="foreign-live-b",
            log_path=tmp_path / "b.log",
        )
        # Give B time to start and run its foreign-executor recovery, then
        # confirm A's workflow is still A's.
        await asyncio.sleep(3.0)
        row = _workflow_row(database_url, dbos_schema, f"transcribe-{cap_id}")
        assert row is not None and row[0] == "PENDING" and row[1] == "foreign-live-a", row

        (hook_dir / "release_transcribe.before_asr").write_text("go", encoding="utf-8")
        eng = get_sync_engine(database_url)

        def _is_done(e):
            with e.connect() as c:
                runs = (
                    c.execute(text("SELECT state FROM run WHERE kind <> 'produce'")).scalars().all()
                )
                tjob = c.execute(
                    text("SELECT state FROM transcription_job WHERE capture_id = :cid"),
                    {"cid": cap_id},
                ).scalar_one()
                return tjob == "done" and runs and all(r == "done" for r in runs)

        _wait_db(eng, _is_done, timeout_s=60.0)
        # A finished its own workflow: B never took it over.
        row = _workflow_row(database_url, dbos_schema, f"transcribe-{cap_id}")
        assert row is not None and row[0] == "SUCCESS" and row[1] == "foreign-live-a", row
        _assert_research_done_once(database_url)
    finally:
        _stop_proc(proc_a)
        if proc_b is not None:
            _stop_proc(proc_b)


async def test_recovery_disabled_leaves_foreign_work_pending(
    database_url: str, tmp_path: Path, dbos_schema: str
) -> None:
    """With STUDIO_RECOVER_OTHER_EXECUTORS=0 a new executor id does not reclaim
    the dead executor's pending workflow (the documented multi-director mode)."""
    media_dir = tmp_path / "media"
    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir(parents=True)
    cap_id = uuid.uuid4()
    _insert_finalized_capture(database_url, media_dir, cap_id)

    proc_a = _spawn_worker(
        database_url=database_url,
        media_dir=media_dir,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id="foreign-off-a",
        pause_step="transcribe.before_asr",
        log_path=tmp_path / "a.log",
    )
    try:
        _wait_marker(hook_dir, "paused:transcribe.before_asr", proc_a, timeout_s=30.0)
        _kill(proc_a)
    finally:
        _stop_proc(proc_a)
    (hook_dir / "release_transcribe.before_asr").write_text("go", encoding="utf-8")

    proc_b = _spawn_worker(
        database_url=database_url,
        media_dir=media_dir,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id="foreign-off-b",
        log_path=tmp_path / "b.log",
        extra_env={"STUDIO_RECOVER_OTHER_EXECUTORS": "0"},
    )
    try:
        await asyncio.sleep(4.0)
        row = _workflow_row(database_url, dbos_schema, f"transcribe-{cap_id}")
        assert row is not None and row[0] == "PENDING" and row[1] == "foreign-off-a", row
        eng = get_sync_engine(database_url)
        with eng.connect() as conn:
            state = conn.execute(
                text("SELECT state FROM transcription_job WHERE capture_id = :cid"),
                {"cid": cap_id},
            ).scalar_one()
        assert state == "running", state  # B did not re-claim the job either
    finally:
        _stop_proc(proc_b)


def test_executor_id_and_recovery_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit checks for the executor id defaults, the recovery switch and the
    advisory-lock key derivation."""
    from studio.director.intake import (
        _default_executor_id,
        _executor_liveness_lock_key,
        recover_other_executors_enabled,
    )

    monkeypatch.setenv("STUDIO_EXECUTOR_ID", "  fixed-id  ")
    assert _default_executor_id() == "fixed-id"
    monkeypatch.delenv("STUDIO_EXECUTOR_ID")
    import socket

    assert _default_executor_id() == f"director-{socket.gethostname()}"

    monkeypatch.delenv("STUDIO_RECOVER_OTHER_EXECUTORS", raising=False)
    assert recover_other_executors_enabled() is True
    for raw in ("0", "false", "FALSE", " no ", "off"):
        monkeypatch.setenv("STUDIO_RECOVER_OTHER_EXECUTORS", raw)
        assert recover_other_executors_enabled() is False, raw
    for raw in ("1", "true", "yes", "on"):
        monkeypatch.setenv("STUDIO_RECOVER_OTHER_EXECUTORS", raw)
        assert recover_other_executors_enabled() is True, raw

    key_a = _executor_liveness_lock_key("director-abc")
    assert key_a == _executor_liveness_lock_key("director-abc")  # stable
    assert key_a != _executor_liveness_lock_key("director-xyz")
    assert 0 < key_a < 2**63 - 1  # a valid, positive bigint lock key
