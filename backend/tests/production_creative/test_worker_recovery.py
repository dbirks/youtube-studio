"""Offline SIGKILL in durable steps with restart recovery, exactly-once artifacts,
retry_revision from saved work, and two workers racing."""

from __future__ import annotations

import json
import os
import signal
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from studio.director.db import get_sync_engine
from studio.production.creative.workflows_revise import revise_revision_id

from .helpers import (
    add_outbox,
    add_remark,
    close_worker,
    make_run,
    revision_row,
    seed_base,
    seed_ready_source_revision,
    spawn_worker,
    start_fake_renderer,
    stop_proc,
    wait_outbox_state,
    wait_state,
    worker_log_tail,
)


def _safe(step: str) -> str:
    return step.replace("/", "_").replace(":", "_")


def _wait_pause(hook_dir: Path, step: str, proc, timeout_s: float = 30.0) -> None:
    target = hook_dir / f"paused_{_safe(step)}.json"
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if target.is_file():
            return
        if proc.poll() is not None:
            raise AssertionError(worker_log_tail(proc))
        time.sleep(0.05)
    raise TimeoutError(f"pause marker {target} not seen")


def _kill_worker(proc) -> None:
    os.kill(proc.pid, signal.SIGKILL)
    proc.wait(timeout=5)
    close_worker(proc)


def _row_count(database_url: str, table: str, where: str, ids: dict) -> int:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        return int(
            conn.execute(text(f"SELECT count(*) FROM {table} WHERE {where}"), ids).scalar_one()
        )


def _run_produce_crash(
    database_url: str,
    tmp_path: Path,
    dbos_schema: str,
    step: str,
    scenario: str = "happy",
) -> dict:
    ids = seed_base(database_url)
    run_id = make_run(database_url, ids["project_id"])
    outbox = add_outbox(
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
    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir()
    renderer = start_fake_renderer(spool)
    worker = spawn_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id="creative-crash",
        scenario=scenario,
        pause_step=step,
        log_path=tmp_path / "w1.log",
    )
    worker2 = None
    try:
        _wait_pause(hook_dir, step, worker)
        _kill_worker(worker)
        release = hook_dir / f"release_{_safe(step)}"
        release.write_text("go", encoding="utf-8")
        worker2 = spawn_worker(
            database_url=database_url,
            media_dir=tmp_path / "media",
            work_dir=tmp_path / "work",
            spool=spool,
            hook_dir=hook_dir,
            dbos_schema=dbos_schema,
            executor_id="creative-crash",
            scenario=scenario,
            pause_step=step,
            log_path=tmp_path / "w2.log",
        )
        row = wait_state(database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=45.0)
        if row["state"] == "ready":
            wait_outbox_state(database_url, outbox, "done")
        else:
            wait_outbox_state(database_url, outbox, "failed")
    except Exception:
        raise AssertionError(worker_log_tail(worker2 or worker)) from None
    finally:
        close_worker(worker)
        if worker2 is not None:
            close_worker(worker2)
        stop_proc(renderer)
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        candidate_revisions = conn.execute(
            text("SELECT count(*) FROM revision WHERE candidate_id = :cid"),
            {"cid": uuid.UUID(ids["candidate_id"])},
        ).scalar_one()
        assert candidate_revisions == 1
        seqs = conn.execute(text("SELECT seq FROM event ORDER BY seq ASC")).scalars().all()
        assert seqs == list(range(1, len(seqs) + 1))
        manifest_count = conn.execute(
            text(
                "SELECT count(*) FROM artifact WHERE revision_id = :rid "
                "AND kind = 'creative_manifest'"
            ),
            {"rid": uuid.UUID(ids["revision_id"])},
        ).scalar_one()
        if row["state"] == "ready":
            assert manifest_count == 1
    return row


@pytest.mark.parametrize(
    "step,scenario",
    [
        ("produce.script", "happy"),
        ("produce.narrate", "happy"),
        ("produce.time", "happy"),
        ("produce.scene_plan", "happy"),
        ("produce.scene_code", "happy"),
        ("produce.screen_words", "happy"),
        ("produce.preview", "happy"),
        ("produce.scene_judge", "happy"),
        ("produce.scene_edit", "correction_accept"),
        ("produce.scene_compile_fix", "compile_error_once"),
        ("produce.save_scene", "happy"),
        ("produce.final_render", "happy"),
        ("produce.checks", "happy"),
        ("produce.store", "happy"),
    ],
)
def test_sigkill_each_produce_step_restarts_and_completes_once(
    database_url: str, tmp_path: Path, dbos_schema: str, step: str, scenario: str
):
    row = _run_produce_crash(database_url, tmp_path, dbos_schema, step, scenario)
    assert row["state"] == "ready", row["error"]
    assert row["script"]
    assert all(
        item["written"] and item.get("start_ms") is not None and item.get("end_ms") is not None
        for item in row["script"]
    )
    assert row["render_sha256"]


def _run_revise_crash(database_url: str, tmp_path: Path, dbos_schema: str, step: str) -> dict:
    ids = seed_base(database_url)
    seed_ready_source_revision(database_url, tmp_path / "media", ids)
    old_before = revision_row(database_url, ids["revision_id"])
    add_remark(
        database_url,
        ids["revision_id"],
        at_ms=20000,
        body="Make the 24 rows label bigger and keep it beside the row.",
        short="Bigger rows label",
    )
    run_id = make_run(database_url, ids["project_id"], "revise")
    outbox = add_outbox(
        database_url,
        job_type="start_revise",
        target_id=ids["revision_id"],
        run_id=run_id,
        payload={"project_id": ids["project_id"], "revision_id": ids["revision_id"]},
    )
    new_id = revise_revision_id(ids["revision_id"], run_id, None)
    spool = tmp_path / "spool"
    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir()
    renderer = start_fake_renderer(spool)
    worker = spawn_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id="creative-revise-crash",
        scenario="revise_happy",
        pause_step=step,
        log_path=tmp_path / "w1.log",
    )
    worker2 = None
    try:
        _wait_pause(hook_dir, step, worker)
        _kill_worker(worker)
        (hook_dir / f"release_{_safe(step)}").write_text("go", encoding="utf-8")
        worker2 = spawn_worker(
            database_url=database_url,
            media_dir=tmp_path / "media",
            work_dir=tmp_path / "work",
            spool=spool,
            hook_dir=hook_dir,
            dbos_schema=dbos_schema,
            executor_id="creative-revise-crash",
            scenario="revise_happy",
            pause_step=step,
            log_path=tmp_path / "w2.log",
        )
        row = wait_state(database_url, new_id, {"ready", "failed"}, timeout_s=45.0)
        if row["state"] == "ready":
            wait_outbox_state(database_url, outbox, "done")
        else:
            wait_outbox_state(database_url, outbox, "failed")
    except Exception:
        raise AssertionError(worker_log_tail(worker2 or worker)) from None
    finally:
        close_worker(worker)
        if worker2 is not None:
            close_worker(worker2)
        stop_proc(renderer)
    old_after = revision_row(database_url, ids["revision_id"])
    assert old_after["render_sha256"] == old_before["render_sha256"]
    assert old_after["script"] == old_before["script"]
    assert old_after["state"] == "ready"
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM revision WHERE id = :id"), {"id": uuid.UUID(new_id)}
            ).scalar_one()
            == 1
        )
        seqs = conn.execute(text("SELECT seq FROM event ORDER BY seq ASC")).scalars().all()
        assert seqs == list(range(1, len(seqs) + 1))
    return row


@pytest.mark.parametrize(
    "step",
    [
        "revise.script",
        "revise.narrate",
        "revise.time",
        "revise.remark_plan",
        "revise.scene",
        "revise.preview",
        "revise.final_render",
        "revise.compare",
        "revise.checks",
        "revise.store",
    ],
)
def test_sigkill_each_revise_step_restarts_and_completes_once(
    database_url: str, tmp_path: Path, dbos_schema: str, step: str
):
    row = _run_revise_crash(database_url, tmp_path, dbos_schema, step)
    assert row["state"] == "ready", row["error"]
    assert row["change_summary"]
    assert row["parent_ids"]


def test_retry_revision_continues_failed_revision_from_saved_work(
    database_url: str, tmp_path: Path, dbos_schema: str
):
    ids = seed_base(database_url)
    run_id = make_run(database_url, ids["project_id"])
    outbox = add_outbox(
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
    call_log = tmp_path / "calls.jsonl"
    model_log = tmp_path / "models.jsonl"
    renderer = start_fake_renderer(spool)
    worker = spawn_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id="creative-retry",
        scenario="checks_fail",
        call_log=call_log,
        model_log=model_log,
        log_path=tmp_path / "w1.log",
    )
    try:
        failed = wait_state(database_url, ids["revision_id"], {"failed"}, timeout_s=45.0)
        wait_outbox_state(database_url, outbox, "failed")
        assert failed["state"] == "failed"
        roles_before = [
            json.loads(line)["role"] for line in model_log.read_text().splitlines() if line
        ]
    finally:
        close_worker(worker)
    # Simulate the core retry service: failed -> queued and a retry outbox row.
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text("UPDATE revision SET state = 'queued', progress = 0.0 WHERE id = :id"),
            {"id": uuid.UUID(ids["revision_id"])},
        )
    retry_outbox = add_outbox(
        database_url,
        job_type="retry_revision",
        target_id=ids["revision_id"],
        payload={"revision_id": ids["revision_id"]},
    )
    call_log.write_text("", encoding="utf-8")
    model_log.write_text("", encoding="utf-8")
    worker2 = spawn_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id="creative-retry",
        scenario="happy",
        call_log=call_log,
        model_log=model_log,
        log_path=tmp_path / "w2.log",
    )
    try:
        ready = wait_state(database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=45.0)
        assert ready["state"] == "ready", ready["error"]
        wait_outbox_state(database_url, retry_outbox, "done")
        # No new synthesis or script/scene model calls: checkpoints reused.
        assert not any('"speech"' in line for line in call_log.read_text().splitlines())
        new_roles = [
            json.loads(line)["role"] for line in model_log.read_text().splitlines() if line
        ]
        assert not any(
            role in new_roles
            for role in (
                "creative_scene_plan",
                "creative_scene_candidate",
                "creative_scene_edit",
                "creative_scene_judge",
                "creative_scene_plan_pick",
            )
        )
        assert len(roles_before) > 0
    finally:
        close_worker(worker2)
        stop_proc(renderer)


def test_two_workers_race_and_each_job_runs_once(
    database_url: str, tmp_path: Path, dbos_schema: str
):
    ids = seed_base(database_url)
    project_id = ids["project_id"]
    revisions = [ids["revision_id"]]
    from .helpers import add_candidate_revision

    for position in (1, 2):
        _cand, rev = add_candidate_revision(
            database_url, project_id, position=position, title=f"Candidate {position + 1}"
        )
        revisions.append(rev)
    run_id = make_run(database_url, project_id)
    outboxes = []
    for revision_id in revisions:
        row = revision_row(database_url, revision_id)
        outboxes.append(
            add_outbox(
                database_url,
                job_type="start_produce",
                target_id=revision_id,
                run_id=run_id,
                payload={
                    "project_id": project_id,
                    "candidate_id": str(row["candidate_id"]),
                    "revision_id": revision_id,
                },
            )
        )
    spool = tmp_path / "spool"
    hook_dir = None
    renderer = start_fake_renderer(spool)
    w1 = spawn_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id="race-w1",
        scenario="happy",
        concurrency=4,
        log_path=tmp_path / "w1.log",
    )
    w2 = spawn_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id="race-w2",
        scenario="happy",
        concurrency=4,
        log_path=tmp_path / "w2.log",
    )
    try:
        for revision_id, outbox in zip(revisions, outboxes, strict=True):
            row = wait_state(database_url, revision_id, {"ready", "failed"}, timeout_s=60.0)
            assert row["state"] == "ready", row["error"]
            wait_outbox_state(database_url, outbox, "done")
        eng = get_sync_engine(database_url)
        with eng.connect() as conn:
            # Each revision is stored exactly once: one video artifact per revision,
            # one creative manifest, one script draft.
            for revision_id in revisions:
                assert (
                    conn.execute(
                        text(
                            "SELECT count(*) FROM artifact WHERE revision_id = :rid "
                            "AND kind = 'video_mp4'"
                        ),
                        {"rid": uuid.UUID(revision_id)},
                    ).scalar_one()
                    == 1
                )
                assert (
                    conn.execute(
                        text(
                            "SELECT count(*) FROM artifact WHERE revision_id = :rid "
                            "AND kind = 'creative_manifest'"
                        ),
                        {"rid": uuid.UUID(revision_id)},
                    ).scalar_one()
                    == 1
                )
                assert (
                    conn.execute(
                        text(
                            "SELECT count(*) FROM artifact WHERE revision_id = :rid "
                            "AND kind = 'script_draft'"
                        ),
                        {"rid": uuid.UUID(revision_id)},
                    ).scalar_one()
                    == 1
                )
            states = conn.execute(text("SELECT state FROM job_outbox")).scalars().all()
            assert all(state == "done" for state in states)
            seqs = conn.execute(text("SELECT seq FROM event ORDER BY seq ASC")).scalars().all()
            assert seqs == list(range(1, len(seqs) + 1))
    finally:
        close_worker(w1)
        close_worker(w2)
        stop_proc(renderer)
