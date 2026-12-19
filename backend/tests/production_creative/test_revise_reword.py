"""Offline revise-reword tests: a re-narrated sentence that still fails after
every retake is reworded once inside the revision, narrated again, and recorded
as the "narration_reworded" warning check naming the old and the new sentence;
a SIGKILL restart after the reword step repeats no rewording call."""

from __future__ import annotations

import json
import os
import signal
import time
import uuid
from pathlib import Path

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

REWORD_ROLE = "scripting_narration_reword"
#: The words remark rephrases the byte-size sentence into this wording; it
#: still says "exactly 264 bytes", so the scripted mishearing fails it.
EDITED_SENTENCE = "Each retrieved row holds exactly 264 bytes of stored values and scales."
#: The one rewording replaces it with this sentence (no scripted mishearing).
REWORDED_SENTENCE = (
    "Every retrieved row stores exactly two hundred sixty-four bytes of values and scales."
)
REMARK_BODY = "Say the row size in words; the voice says it unclearly."


def _count_roles(roles: list[dict], role: str) -> int:
    return sum(1 for item in roles if item.get("role") == role)


def _roles_of(model_log: Path) -> list[dict]:
    if not model_log.is_file():
        return []
    return [json.loads(line) for line in model_log.read_text(encoding="utf-8").splitlines() if line]


def _old_revision_untouched(database_url: str, ids: dict, before: dict) -> None:
    after = revision_row(database_url, ids["revision_id"])
    for column in ("state", "script", "render_sha256", "video_artifact_id", "duration_ms"):
        assert after[column] == before[column], f"old revision column {column} changed"


def _run_revise_reword(database_url: str, tmp_path: Path, dbos_schema: str, scenario: str) -> dict:
    ids = seed_base(database_url)
    seed_ready_source_revision(database_url, tmp_path / "media", ids)
    old_before = revision_row(database_url, ids["revision_id"])
    add_remark(
        database_url,
        ids["revision_id"],
        at_ms=20000,
        body=REMARK_BODY,
        short="Say the size in words",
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
    model_log = tmp_path / "models.jsonl"
    renderer = start_fake_renderer(spool)
    worker = spawn_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        scenario=scenario,
        model_log=model_log,
        log_path=tmp_path / "w1.log",
    )
    try:
        row = wait_state(database_url, new_id, {"ready", "failed"}, timeout_s=90.0)
        if row["state"] == "ready":
            wait_outbox_state(database_url, outbox, "done")
        else:
            wait_outbox_state(database_url, outbox, "failed")
    except Exception:
        raise AssertionError(worker_log_tail(worker)) from None
    finally:
        close_worker(worker)
        stop_proc(renderer)
    _old_revision_untouched(database_url, ids, old_before)
    return {"row": row, "roles": _roles_of(model_log), "new_id": new_id, "ids": ids}


def test_revise_rewords_a_still_unclear_sentence_once_and_warns(
    database_url, tmp_path: Path, dbos_schema: str
):
    # A re-narrated sentence that still fails after every retake is not the
    # end of the revision: it is reworded once, narrated again, and the video
    # finishes with a "narration_reworded" warning check naming the old and
    # the new sentence; the stored script is the reworded one.
    result = _run_revise_reword(database_url, tmp_path, dbos_schema, "revise_reword")
    row = result["row"]
    assert row["state"] == "ready", row["error"]
    assert _count_roles(result["roles"], REWORD_ROLE) == 1
    reworded = [item for item in row["checks"] if item["code"] == "narration_reworded"]
    assert len(reworded) == 1
    assert reworded[0]["status"] == "warn"
    assert reworded[0]["detail"].startswith(
        "sentence l5 was reworded because the voice said it unclearly:"
    )
    assert EDITED_SENTENCE in reworded[0]["detail"]
    assert REWORDED_SENTENCE in reworded[0]["detail"]
    texts = " ".join(str(item["written"]) for item in row["script"])
    assert REWORDED_SENTENCE in texts
    assert EDITED_SENTENCE not in texts
    statuses = {item["code"]: item["status"] for item in row["checks"]}
    assert statuses["words"] == "pass"
    assert row["render_sha256"]
    # The rewording usage is recorded with the revision's script usages.
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        content = (
            conn.execute(
                text(
                    "SELECT content FROM artifact WHERE revision_id = :rid "
                    "AND kind = 'creative_manifest'"
                ),
                {"rid": uuid.UUID(result["new_id"])},
            )
            .mappings()
            .one()["content"]
        )
    assert any(usage.get("step") == "scripting_narration_reword" for usage in content["usages"])


def test_revise_reworded_sentence_that_still_fails_fails_the_revision(
    database_url, tmp_path: Path, dbos_schema: str
):
    # The rewording happens once; a reworded sentence the voice still says
    # unclearly fails the revision with the usual message plus "after one
    # rewording".
    result = _run_revise_reword(database_url, tmp_path, dbos_schema, "revise_reword_still_fails")
    row = result["row"]
    assert row["state"] == "failed"
    assert "Revised narration did not match edited script" in row["error"]
    assert "after one rewording" in row["error"]
    assert _count_roles(result["roles"], REWORD_ROLE) == 1
    assert row["video_artifact_id"] is None


def test_sigkill_after_the_reword_step_repeats_no_reword_call(
    database_url, tmp_path: Path, dbos_schema: str
):
    # The worker is killed once the rewording checkpoint is saved (before the
    # reworded sentences are narrated again). The restart continues from the
    # saved work: the rewording model call runs exactly once in total.
    ids = seed_base(database_url)
    seed_ready_source_revision(database_url, tmp_path / "media", ids)
    add_remark(
        database_url,
        ids["revision_id"],
        at_ms=20000,
        body=REMARK_BODY,
        short="Say the size in words",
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
    model_log = tmp_path / "models.jsonl"
    renderer = start_fake_renderer(spool)
    worker = spawn_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id="revise-reword-crash",
        scenario="revise_reword",
        pause_step="revise.reword",
        model_log=model_log,
        log_path=tmp_path / "w1.log",
    )
    worker2 = None
    try:
        pause_target = hook_dir / "paused_revise.reword.json"
        deadline = time.time() + 60.0
        while time.time() < deadline:
            if pause_target.is_file():
                break
            if worker.poll() is not None:
                raise AssertionError(worker_log_tail(worker))
            time.sleep(0.05)
        else:
            raise TimeoutError("pause marker revise.reword not seen")
        os.kill(worker.pid, signal.SIGKILL)
        worker.wait(timeout=5)
        close_worker(worker)
        (hook_dir / "release_revise.reword").write_text("go", encoding="utf-8")
        worker2 = spawn_worker(
            database_url=database_url,
            media_dir=tmp_path / "media",
            work_dir=tmp_path / "work",
            spool=spool,
            hook_dir=hook_dir,
            dbos_schema=dbos_schema,
            executor_id="revise-reword-crash",
            scenario="revise_reword",
            pause_step="revise.reword",
            model_log=model_log,
            log_path=tmp_path / "w2.log",
        )
        row = wait_state(database_url, new_id, {"ready", "failed"}, timeout_s=120.0)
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
    assert row["state"] == "ready", row["error"]
    roles = _roles_of(model_log)
    # Both workers appended to the same model log: the rewording ran once.
    assert _count_roles(roles, REWORD_ROLE) == 1
    reworded = [item for item in row["checks"] if item["code"] == "narration_reworded"]
    assert len(reworded) == 1
    assert reworded[0]["status"] == "warn"
    texts = " ".join(str(item["written"]) for item in row["script"])
    assert REWORDED_SENTENCE in texts
