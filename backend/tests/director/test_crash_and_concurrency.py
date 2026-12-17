"""Subprocess SIGKILL crash recovery and two-worker concurrency tests."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from studio.capture.storage import ChunkStorage
from studio.director.db import get_sync_engine, utcnow

BACKEND_DIR = Path(__file__).resolve().parents[2]


def _spawn_worker(
    *,
    database_url: str,
    media_dir: Path,
    hook_dir: Path,
    dbos_schema: str,
    executor_id: str,
    pause_step: str = "",
    scenario: str = "happy",
    asr_text: str = "Explain how DeepSeek PLE weights work.",
    log_path: Path,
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
            "STUDIO_TEST_SCENARIO": scenario,
            "STUDIO_TEST_ASR_TEXT": asr_text,
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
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


def _stop_proc(proc: subprocess.Popen) -> None:
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
    finally:
        fh = getattr(proc, "_test_log_fh", None)
        if fh is not None:
            fh.close()


def _wait_marker(
    hook_dir: Path, name: str, proc: subprocess.Popen, timeout_s: float = 25.0
) -> dict:
    safe = name.replace("/", "_").replace(":", "_")
    target = hook_dir / f"{safe}.json"
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if target.is_file():
            return json.loads(target.read_text(encoding="utf-8"))
        if proc.poll() is not None:
            log = Path(proc._test_log_path).read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(f"worker exited unexpectedly ({proc.returncode}):\n{log}")
        time.sleep(0.05)
    log = Path(proc._test_log_path).read_text(encoding="utf-8", errors="replace")
    raise TimeoutError(f"marker {name} not seen within {timeout_s}s. Log:\n{log}")


def _wait_db(eng, fn, timeout_s: float = 30.0):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        val = fn(eng)
        if val:
            return val
        time.sleep(0.1)
    raise TimeoutError("timed out waiting for DB condition")


def _insert_finalized_capture(database_url: str, media_dir: Path, cap_id: uuid.UUID) -> None:
    audio_path = ChunkStorage(media_dir).joined_audio_path(cap_id)
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"OggS-fake")
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO capture (id, client_id, kind, state, mime_type, started_at, "
                "last_activity_at, finalized_at, saved_through_ms) "
                "VALUES (:id, :clid, 'note', 'finalized', 'audio/webm', "
                ":now, :now, :now, 4000)"
            ),
            {"id": cap_id, "clid": uuid.uuid4(), "now": utcnow()},
        )
        conn.execute(
            text(
                "INSERT INTO transcription_job (id, capture_id, state) "
                "VALUES (:id, :cid, 'pending')"
            ),
            {"id": uuid.uuid4(), "cid": cap_id},
        )


@pytest.mark.parametrize(
    "crash_step",
    [
        "transcribe.before_asr",
        "triage.before_apply",
        "explore.plan.r1",
        "child.mid_model",
        "explore.before_brief",
    ],
)
def test_sigkill_in_each_step_and_restart_no_duplicates(
    database_url: str, tmp_path: Path, dbos_schema: str, crash_step: str
):
    media_dir = tmp_path / "media"
    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir(parents=True)
    cap_id = uuid.uuid4()
    _insert_finalized_capture(database_url, media_dir, cap_id)

    proc1 = _spawn_worker(
        database_url=database_url,
        media_dir=media_dir,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id="crash-exec-1",
        pause_step=crash_step,
        log_path=tmp_path / "w1.log",
    )
    try:
        _wait_marker(hook_dir, f"paused:{crash_step}", proc1, timeout_s=25.0)
        os.kill(proc1.pid, signal.SIGKILL)
        proc1.wait(timeout=5)
    finally:
        fh = getattr(proc1, "_test_log_fh", None)
        if fh:
            fh.close()

    # Release and restart with same executor_id.
    (hook_dir / f"release_{crash_step.replace(':', '_')}").write_text("go", encoding="utf-8")
    proc2 = _spawn_worker(
        database_url=database_url,
        media_dir=media_dir,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id="crash-exec-1",
        pause_step="",
        log_path=tmp_path / "w2.log",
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

        _wait_db(eng, _is_done, timeout_s=30.0)
        with eng.connect() as conn:
            owner_cnt = conn.execute(
                text("SELECT count(*) FROM message WHERE role = 'owner'")
            ).scalar_one()
            dir_cnt = conn.execute(
                text("SELECT count(*) FROM message WHERE role = 'director'")
            ).scalar_one()
            assert owner_cnt == 1
            assert dir_cnt == 2
            assert conn.execute(text("SELECT count(*) FROM project")).scalar_one() == 1
            assert conn.execute(text("SELECT count(*) FROM task")).scalar_one() == 2
            assert conn.execute(text("SELECT count(*) FROM claim")).scalar_one() == 3
            assert conn.execute(text("SELECT count(*) FROM candidate")).scalar_one() == 4
            mo_cnt = conn.execute(
                text("SELECT count(*) FROM artifact WHERE kind = 'mental_object'")
            ).scalar_one()
            tr_cnt = conn.execute(
                text("SELECT count(*) FROM artifact WHERE kind = 'treatments'")
            ).scalar_one()
            assert mo_cnt == 1
            assert tr_cnt == 1

            seqs = conn.execute(text("SELECT seq FROM event ORDER BY seq ASC")).scalars().all()
            assert seqs == list(range(1, len(seqs) + 1))

            # Verify no duplicate message.created beyond expected steps.
            msg_created = conn.execute(
                text(
                    "SELECT entity_id, count(*) FROM event "
                    "WHERE name = 'message.created' GROUP BY entity_id"
                )
            ).all()
            assert all(cnt == 1 for _eid, cnt in msg_created)
    finally:
        _stop_proc(proc2)


def test_two_workers_racing_exactly_once(database_url: str, tmp_path: Path, dbos_schema: str):
    media_dir = tmp_path / "media"
    hook_dir1 = tmp_path / "hooks1"
    hook_dir2 = tmp_path / "hooks2"
    hook_dir1.mkdir()
    hook_dir2.mkdir()

    cap_ids = [uuid.uuid4() for _ in range(3)]
    for cid in cap_ids:
        _insert_finalized_capture(database_url, media_dir, cid)

    w1 = _spawn_worker(
        database_url=database_url,
        media_dir=media_dir,
        hook_dir=hook_dir1,
        dbos_schema=dbos_schema,
        executor_id="race-w1",
        log_path=tmp_path / "race1.log",
    )
    w2 = _spawn_worker(
        database_url=database_url,
        media_dir=media_dir,
        hook_dir=hook_dir2,
        dbos_schema=dbos_schema,
        executor_id="race-w2",
        log_path=tmp_path / "race2.log",
    )
    eng = get_sync_engine(database_url)
    try:

        def _all_done(e):
            with e.connect() as c:
                tjobs = c.execute(text("SELECT state FROM transcription_job")).scalars().all()
                runs = (
                    c.execute(text("SELECT state FROM run WHERE kind <> 'produce'")).scalars().all()
                )
                return (
                    len(tjobs) == 3
                    and all(s == "done" for s in tjobs)
                    and len(runs) == 3
                    and all(r == "done" for r in runs)
                )

        _wait_db(eng, _all_done, timeout_s=35.0)

        # Finished research hands over to production: four videos per project,
        # each queued exactly once although two workers sweep at the same time.
        def _handed_over(e):
            with e.connect() as c:
                return (
                    c.execute(
                        text(
                            "SELECT count(*) FROM director_effect "
                            "WHERE key LIKE 'produce_handoff:%'"
                        )
                    ).scalar_one()
                    == 3
                )

        _wait_db(eng, _handed_over, timeout_s=30.0)
        with eng.connect() as conn:
            owner_cnt = conn.execute(
                text("SELECT count(*) FROM message WHERE role = 'owner'")
            ).scalar_one()
            assert owner_cnt == 3
            assert conn.execute(text("SELECT count(*) FROM project")).scalar_one() == 3
            per_project = conn.execute(
                text("SELECT project_id, count(*) FROM run WHERE kind = 'produce' GROUP BY 1")
            ).all()
            assert [cnt for _pid, cnt in per_project] == [4, 4, 4]
            for table, where in (
                ("revision", "true"),
                ("job_outbox", "job_type = 'start_produce'"),
            ):
                cnt = conn.execute(text(f"SELECT count(*) FROM {table} WHERE {where}")).scalar_one()
                assert cnt == 12, table
            msg_created = conn.execute(
                text(
                    "SELECT entity_id, count(*) FROM event "
                    "WHERE name = 'message.created' GROUP BY entity_id"
                )
            ).all()
            assert len(msg_created) == 9  # 3 owner + 3 triage replies + 3 explore replies
            assert all(cnt == 1 for _eid, cnt in msg_created)
    finally:
        _stop_proc(w1)
        _stop_proc(w2)
