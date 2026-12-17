"""First offline end-to-end smoke: one scripted candidate to stored ready video."""

from __future__ import annotations

from pathlib import Path

from .helpers import (
    add_outbox,
    close_worker,
    make_run,
    seed_base,
    spawn_worker,
    start_fake_renderer,
    stop_proc,
    wait_outbox_state,
    wait_state,
)


def test_scripted_produce_happy_ready(database_url: str, tmp_path: Path, dbos_schema: str):
    ids = seed_base(database_url)
    run_id = make_run(database_url, ids["project_id"], "produce")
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
    media_dir = tmp_path / "media"
    work_dir = tmp_path / "work"
    call_log = tmp_path / "calls.jsonl"
    renderer = start_fake_renderer(spool)
    worker = spawn_worker(
        database_url=database_url,
        media_dir=media_dir,
        work_dir=work_dir,
        spool=spool,
        dbos_schema=dbos_schema,
        scenario="happy",
        call_log=call_log,
        log_path=tmp_path / "worker.log",
    )
    try:
        row = wait_state(database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=45.0)
        if row["state"] != "ready":
            raise AssertionError(f"failed: {row['error']}\n{worker_log(worker)}")
        wait_outbox_state(database_url, outbox, "done")
        assert row["duration_ms"] >= 45000
        assert row["render_sha256"]
        assert row["script"], "the narration script has lines"
        assert all(
            item["written"] and item.get("start_ms") is not None and item.get("end_ms") is not None
            for item in row["script"]
        )
        statuses = {c["code"]: c["status"] for c in row["checks"]}
        assert statuses["words"] == "pass"
        assert statuses["captions"] == "pass"
        assert statuses["caption_text"] == "pass"
        assert statuses["scene_sheets"] == "pass"
        assert len(row["checks"]) >= 9
        assert row["video_artifact_id"] is not None
    finally:
        close_worker(worker)
        stop_proc(renderer)


def worker_log(proc):
    from .helpers import worker_log_tail

    return worker_log_tail(proc)
