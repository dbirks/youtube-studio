"""Scene-method phase progress: while the scene method works, the revision's
detail says in plain words what it is doing — writing the four ways, rendering
the previews, choosing the clearest version, checking the owner's remarks
(revisions), correcting the chosen version — in order, with the same texts for
a first production and a revision, and a restart mid-method keeps working."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
import uuid
from pathlib import Path

from sqlalchemy import text

from studio.director.db import get_sync_engine
from studio.production.creative.claims import ledger_prompt
from studio.production.creative.state import save_checkpoint
from studio.production.creative.workflows_revise import revise_revision_id

from .helpers import (
    add_outbox,
    add_remark,
    close_worker,
    make_run,
    seed_base,
    seed_ready_source_revision,
    spawn_worker,
    start_fake_renderer,
    stop_proc,
    wait_outbox_state,
    wait_state,
    worker_log_tail,
)
from .scripted_setup import scripted_screen

WRITING = "Writing four ways to show it"
PREVIEWS = "Rendering the previews"
JUDGE = "Choosing the clearest version"
REMARKS = "Checking your remarks against the new pictures"
CORRECTION = "Correcting the chosen version"


def _phase_notes(hook_dir: Path) -> list[dict]:
    """The phase notes a worker recorded, in the order it recorded them."""
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(hook_dir.glob("scene_phase_*.json"))
    ]


def _details(notes: list[dict]) -> list[str]:
    return [note["detail"] for note in notes]


def _written_details(details: list[str]) -> list[str]:
    return [item for item in details if "of 4 written" in item]


def _preview_details(details: list[str]) -> list[str]:
    return [item for item in details if item.startswith(PREVIEWS)]


def _assert_lines_phase_in_order(details: list[str]) -> None:
    """The shared lines-phase texts: the start note, then one note per line
    that wrote its code and per preview that rendered, in completion order,
    all before the judge phase."""
    assert details[0] == WRITING
    assert _written_details(details) == [
        f"{WRITING} ({count} of 4 written)" for count in range(1, 5)
    ]
    assert _preview_details(details) == [f"{PREVIEWS} ({count} of 4)" for count in range(1, 5)]
    judge_idx = details.index(JUDGE)
    assert max(details.index(item) for item in _written_details(details)) < judge_idx
    assert max(details.index(item) for item in _preview_details(details)) < judge_idx


def _wait_pause(hook_dir: Path, step: str, proc, timeout_s: float = 60.0) -> None:
    target = hook_dir / f"paused_{step.replace('/', '_').replace(':', '_')}.json"
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if target.is_file():
            return
        if proc.poll() is not None:
            raise AssertionError(worker_log_tail(proc))
        time.sleep(0.05)
    raise TimeoutError(f"pause marker {target} not seen")


def _seed_produce(database_url: str, tmp_path: Path, scenario: str) -> tuple[dict, str]:
    """Seed a project with its script checkpoint and one pending produce job."""
    ids = seed_base(database_url)
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rows = (
            conn.execute(
                text("SELECT id, text, status FROM claim WHERE project_id = :pid"),
                {"pid": uuid.UUID(ids["project_id"])},
            )
            .mappings()
            .all()
        )
    claims = {
        str(row["id"]): {
            "id": str(row["id"]),
            "text": str(row["text"]),
            "status": str(row["status"]),
        }
        for row in rows
    }
    screen = scripted_screen(ledger_prompt(claims), scenario=scenario)
    save_checkpoint(
        tmp_path / "work" / ids["revision_id"],
        "script",
        {"screen": screen, "critique": None, "usages": []},
    )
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
    return ids, outbox


def _spawn(
    database_url: str,
    tmp_path: Path,
    dbos_schema: str,
    scenario: str,
    hook_dir: Path,
    log_name: str,
    executor_id: str | None = None,
    pause_step: str = "",
    renderer: subprocess.Popen | None = None,
):
    spool = tmp_path / "spool"
    if renderer is None:
        renderer = start_fake_renderer(spool)
    worker = spawn_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id=executor_id,
        scenario=scenario,
        pause_step=pause_step,
        log_path=tmp_path / log_name,
    )
    return worker, renderer


def test_produce_scene_method_says_what_it_is_doing_in_order(database_url, tmp_path, dbos_schema):
    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir()
    ids, outbox = _seed_produce(database_url, tmp_path, "correction_accept")
    worker, renderer = _spawn(
        database_url, tmp_path, dbos_schema, "correction_accept", hook_dir, "worker.log"
    )
    try:
        row = wait_state(database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=90.0)
        if row["state"] == "failed":
            wait_outbox_state(database_url, outbox, "failed")
            raise AssertionError(f"produce failed: {row['error']}\n{worker_log_tail(worker)}")
        wait_outbox_state(database_url, outbox, "done")
    finally:
        close_worker(worker)
        stop_proc(renderer)
    notes = _phase_notes(hook_dir)
    details = _details(notes)
    _assert_lines_phase_in_order(details)
    assert details.index(JUDGE) < details.index(CORRECTION)
    # A first production has no owner remarks, so no remark-checking phase.
    assert REMARKS not in details
    progresses = [note["progress"] for note in notes]
    assert progresses == sorted(progresses)


def test_revise_picture_revision_checks_the_remarks_against_the_new_pictures(
    database_url, tmp_path, dbos_schema
):
    ids = seed_base(database_url)
    seed_ready_source_revision(database_url, tmp_path / "media", ids)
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
    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir()
    worker, renderer = _spawn(
        database_url,
        tmp_path,
        dbos_schema,
        "correction_accept",
        hook_dir,
        "worker.log",
        executor_id="scene-phase-revise",
    )
    try:
        new_row = wait_state(database_url, new_id, {"ready", "failed"}, timeout_s=120.0)
        if new_row["state"] == "ready":
            wait_outbox_state(database_url, outbox, "done")
        else:
            wait_outbox_state(database_url, outbox, "failed")
            raise AssertionError(f"revise failed: {new_row['error']}\n{worker_log_tail(worker)}")
    finally:
        close_worker(worker)
        stop_proc(renderer)
    details = _details(_phase_notes(hook_dir))
    # The same lines-phase texts as a first production...
    _assert_lines_phase_in_order(details)
    # ...and the revision adds the remark check between judge and correction.
    assert details.index(JUDGE) < details.index(REMARKS) < details.index(CORRECTION)


def test_scene_method_restart_mid_method_keeps_saying_what_it_does(
    database_url, tmp_path, dbos_schema
):
    # The worker is killed while the sheet judge is about to run (after the
    # four lines wrote and previewed, so their phase notes are already in).
    # The restart continues from the saved work, sets the phases again with
    # its own effects and the video finishes.
    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir()
    ids, outbox = _seed_produce(database_url, tmp_path, "correction_accept")
    worker, renderer = _spawn(
        database_url,
        tmp_path,
        dbos_schema,
        "correction_accept",
        hook_dir,
        "w1.log",
        executor_id="scene-phase-crash",
        pause_step="produce.scene_judge",
    )
    worker2 = None
    first_pid = worker.pid
    try:
        _wait_pause(hook_dir, "produce.scene_judge", worker)
        os.kill(worker.pid, signal.SIGKILL)
        worker.wait(timeout=5)
        close_worker(worker)
        (hook_dir / "release_produce.scene_judge").write_text("go", encoding="utf-8")
        worker2 = _spawn(
            database_url,
            tmp_path,
            dbos_schema,
            "correction_accept",
            hook_dir,
            "w2.log",
            executor_id="scene-phase-crash",
            pause_step="produce.scene_judge",
            renderer=renderer,
        )[0]
        row = wait_state(database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=120.0)
        if row["state"] == "ready":
            wait_outbox_state(database_url, outbox, "done")
        else:
            wait_outbox_state(database_url, outbox, "failed")
            raise AssertionError(f"produce failed: {row['error']}\n{worker_log_tail(worker2)}")
    finally:
        close_worker(worker)
        if worker2 is not None:
            close_worker(worker2)
        stop_proc(renderer)
    notes = _phase_notes(hook_dir)
    pids = {note["pid"] for note in notes}
    # Both runs wrote phase notes: the killed one reached the judge phase and
    # the recovered one set the phases again and finished the method.
    assert first_pid in pids
    assert worker2 is not None and worker2.pid in pids
    details = _details(notes)
    assert WRITING in details
    assert JUDGE in details
    assert CORRECTION in details
