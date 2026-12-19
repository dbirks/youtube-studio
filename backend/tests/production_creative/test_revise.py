"""Offline revise workflow tests: remarks become quoted change requests,
unchanged segments keep audio, picture remarks rebuild the scene with the scene
method (ADR 0020) while words-only remarks keep the remark edit, before/after
vision comparison produces change_summary, old revision untouched, failure and
retry branches."""

from __future__ import annotations

import json
import os
import signal
import time
import uuid
from collections import Counter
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


def _artifacts(database_url: str, revision_id: str) -> dict[str, list[dict]]:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT kind, title, content, path FROM artifact "
                    "WHERE revision_id = :rid ORDER BY kind, title"
                ),
                {"rid": uuid.UUID(revision_id)},
            )
            .mappings()
            .all()
        )
    out: dict[str, list[dict]] = {}
    for row in rows:
        out.setdefault(str(row["kind"]), []).append(dict(row))
    return out


def _calls(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _model_roles(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _snapshot_old(database_url: str, revision_id: str) -> dict:
    return revision_row(database_url, revision_id)


def _run_revise(
    database_url: str,
    tmp_path: Path,
    dbos_schema: str,
    scenario: str,
    remarks: list[tuple[int, str, str]],
):
    ids = seed_base(database_url)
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
        scenario=scenario,
        call_log=call_log,
        model_log=model_log,
        log_path=tmp_path / "worker.log",
    )
    produced_run = make_run(database_url, ids["project_id"], "produce")
    produced_outbox = add_outbox(
        database_url,
        job_type="start_produce",
        target_id=ids["revision_id"],
        run_id=produced_run,
        payload={
            "project_id": ids["project_id"],
            "candidate_id": ids["candidate_id"],
            "revision_id": ids["revision_id"],
        },
    )
    try:
        base = wait_state(database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=45.0)
        if base["state"] != "ready":
            raise AssertionError(f"base failed: {base['error']}\n{worker_log_tail(worker)}")
        wait_outbox_state(database_url, produced_outbox, "done")
        old_snapshot = _snapshot_old(database_url, ids["revision_id"])
        old_artifacts = _artifacts(database_url, ids["revision_id"])
        call_log.write_text("", encoding="utf-8")
        model_log.write_text("", encoding="utf-8")
        scenes = base["scenes"]
        for at_ms, text_value, short in remarks:
            add_remark(database_url, ids["revision_id"], at_ms=at_ms, body=text_value, short=short)
        run_id = make_run(database_url, ids["project_id"], "revise")
        outbox = add_outbox(
            database_url,
            job_type="start_revise",
            target_id=ids["revision_id"],
            run_id=run_id,
            payload={"project_id": ids["project_id"], "revision_id": ids["revision_id"]},
        )
        new_id = revise_revision_id(ids["revision_id"], run_id, None)
        new_row = wait_state(database_url, new_id, {"ready", "failed"}, timeout_s=45.0)
        if new_row["state"] == "ready":
            wait_outbox_state(database_url, outbox, "done")
        else:
            wait_outbox_state(database_url, outbox, "failed")
    except Exception:
        raise AssertionError(worker_log_tail(worker)) from None
    finally:
        close_worker(worker)
        stop_proc(renderer)
    new_artifacts = _artifacts(database_url, new_id)
    old_after = revision_row(database_url, ids["revision_id"])
    roles = _model_roles(model_log)
    calls = _calls(call_log)
    return {
        "base": base,
        "old_before": old_snapshot,
        "old_after": old_after,
        "old_artifacts": old_artifacts,
        "new": new_row,
        "new_artifacts": new_artifacts,
        "new_id": new_id,
        "roles": roles,
        "calls": calls,
        "ids": ids,
        "scenes": scenes,
    }


def test_revise_from_remark_keeps_old_unchanged_and_unmodified_audio(
    database_url, tmp_path, dbos_schema
):
    result = _run_revise(
        database_url,
        tmp_path,
        dbos_schema,
        "revise_happy",
        [(20000, "Make the 24 rows label bigger and keep it beside the row.", "Bigger rows label")],
    )
    old_before, old_after = result["old_before"], result["old_after"]
    for column in (
        "state",
        "script",
        "scenes",
        "cues",
        "checks",
        "render_sha256",
        "video_artifact_id",
        "duration_ms",
        "change_summary",
        "title",
    ):
        assert old_after[column] == old_before[column], f"old revision column {column} changed"
    new = result["new"]
    assert new["state"] == "ready", new["error"]
    assert new["number"] == 2
    assert new["parent_ids"] == [result["ids"]["revision_id"]]
    assert new["branch"] is False
    assert new["render_sha256"] != old_before["render_sha256"]
    # Scene was derived from remark time; requests quote the owner verbatim.
    requests = result["new_artifacts"]["change_requests"][0]["content"]["requests"]
    assert len(requests) == 1
    assert requests[0]["quote"] == "Make the 24 rows label bigger and keep it beside the row."
    assert requests[0]["at_ms"] == 20000
    assert requests[0]["scene_id"]
    assert requests[0]["scene_title"]
    # The revised script still has every line spoken and captioned.
    rows = new["script"]
    assert rows and all(
        row["written"] and row.get("start_ms") is not None and row.get("end_ms") is not None
        for row in rows
    )
    assert "clearly" in " ".join(row["written"] for row in rows)
    statuses = {item["code"]: item["status"] for item in new["checks"]}
    assert statuses["words"] == "pass"
    assert statuses["captions"] == "pass"
    assert statuses["caption_text"] == "pass"
    manifest = result["new_artifacts"]["creative_manifest"][0]["content"]
    # A picture remark rebuilds the scene with the whole scene method (ADR 0020).
    assert manifest["scene_plan"].startswith("## PLAN REWRITTEN")
    roles = result["roles"]
    # A narration that passes never calls the rewording.
    assert not [entry for entry in roles if entry["role"] == "scripting_narration_reword"]
    role_counts = Counter(entry["role"] for entry in roles)
    assert role_counts["creative_scene_plan"] == 4
    assert role_counts["creative_scene_candidate"] == 4
    assert role_counts["creative_scene_remark_judge"] == 1
    assert role_counts["creative_revision_scene"] == 0
    plan_calls = [entry for entry in roles if entry["role"] == "creative_scene_plan"]
    assert all(entry["has_owner_block"] for entry in plan_calls)
    code_calls = [entry for entry in roles if entry["role"] == "creative_scene_candidate"]
    assert all(entry["has_owner_block"] for entry in code_calls)
    remark_judge = next(entry for entry in roles if entry["role"] == "creative_scene_remark_judge")
    assert remark_judge["remark_ids"] == [requests[0]["id"]]
    assert remark_judge["sheet_ids"]
    remark_checks = manifest["remark_checks"]
    assert remark_checks["scores"][remark_checks["chosen_id"]] >= 1
    # Before/after comparison becomes change_summary with status and frames.
    compare = result["new_artifacts"]["revision_compare"][0]["content"]
    outcome = compare["outcomes"][0]
    assert outcome["status"] == "done"
    assert outcome["before_frame"].startswith("before-")
    assert outcome["after_frame"].startswith("after-")
    assert "Done:" in new["change_summary"]
    assert "Make the 24 rows label bigger" in new["change_summary"]
    assert outcome["after_frame"] in new["change_summary"]
    assert new["change_summary"] == compare["change_summary"]
    assert "REVISED_SCENE" not in result["new_artifacts"]["scene_source"][0]["content"]["scene_ts"]
    assert "SCENE_C" in result["new_artifacts"]["scene_source"][0]["content"]["scene_ts"]
    # The quote resolution is recorded: this remark names the opening sentence.
    targets = result["new_artifacts"]["remark_targets"][0]["content"]
    assert targets["requests"][0]["kind"] == "picture"
    assert targets["requests"][0]["line_ids"] == [new["script"][0]["id"]]
    assert targets["requests"][0]["target"] == "quote"


def test_revise_remark_at_zero_uses_the_sentence_the_quote_names(
    database_url, tmp_path, dbos_schema
):
    # The remark was pinned at 0 ms because the owner spoke before pressing play;
    # its quote names a later sentence, so that sentence's id is used (ADR 0020).
    result = _run_revise(
        database_url,
        tmp_path,
        dbos_schema,
        "revise_happy",
        [(0, "Show the 264 byte row beside its label.", "Byte row label")],
    )
    new = result["new"]
    assert new["state"] == "ready", new["error"]
    targets = result["new_artifacts"]["remark_targets"][0]["content"]
    request = targets["requests"][0]
    assert request["at_ms"] == 0
    assert request["kind"] == "picture"
    # The quote names the fifth sentence (the 264-byte one), not the sentence
    # being spoken at the pinned 0 ms (the opening line).
    assert request["line_ids"] == [new["script"][4]["id"]]
    assert "264 bytes" in new["script"][4]["written"]
    assert request["target"] == "quote"
    scene = result["new_artifacts"]["scene_source"][0]["content"]
    assert scene["remark_checks"]["scores"][scene["remark_checks"]["chosen_id"]] >= 1


def test_revise_multiple_remarks_mixed_status_warns_and_quotes_each(
    database_url, tmp_path, dbos_schema
):
    # First produce base to know scene times, but remarks are seeded inside helper;
    # use fixed times that always fall inside the ~50 s video.
    result = _run_revise(
        database_url,
        tmp_path,
        dbos_schema,
        "revise_compare_mixed",
        [
            (12000, "Make the table shelf brighter here.", "Brighter shelf"),
            (34000, "Show the 264 byte row beside its label.", "Byte row label"),
        ],
    )
    new = result["new"]
    assert new["state"] == "ready", new["error"]
    requests = result["new_artifacts"]["change_requests"][0]["content"]["requests"]
    assert [request["quote"] for request in requests] == [
        "Make the table shelf brighter here.",
        "Show the 264 byte row beside its label.",
    ]
    outcomes = result["new_artifacts"]["revision_compare"][0]["content"]["outcomes"]
    assert [outcome["status"] for outcome in outcomes] == ["done", "partly"]
    check = next(c for c in new["checks"] if c["code"] == "change_requests")
    assert check["status"] == "warn"
    assert "Done:" in new["change_summary"] and "Partly:" in new["change_summary"]
    assert "after-01.png" in new["change_summary"]


def test_revise_words_untouched_keeps_text_and_reuses_audio(database_url, tmp_path, dbos_schema):
    result = _run_revise(
        database_url,
        tmp_path,
        dbos_schema,
        "revise_words_untouched",
        [(20000, "Make the row label bigger.", "Bigger label")],
    )
    new = result["new"]
    assert new["state"] == "ready", new["error"]
    assert result["old_after"]["state"] == "ready"
    assert result["old_after"]["render_sha256"] == result["old_before"]["render_sha256"]
    assert [row["written"] for row in new["script"]] == [
        row["written"] for row in result["old_after"]["script"]
    ]
    assert not [entry for entry in result["calls"] if entry.get("kind") == "speech"]
    manifest = result["new_artifacts"]["creative_manifest"][0]["content"]
    assert manifest["scene_plan"].startswith("REVISED PLAN")
    # A words-only remark keeps today's path: the remark edit, not the scene method.
    role_counts = Counter(entry["role"] for entry in result["roles"])
    assert role_counts["creative_revision_scene"] == 1
    assert role_counts["creative_scene_plan"] == 0
    assert role_counts["creative_scene_candidate"] == 0
    assert role_counts["creative_scene_remark_judge"] == 0
    targets = result["new_artifacts"]["remark_targets"][0]["content"]
    assert targets["requests"][0]["kind"] == "words"
    assert targets["picture_requests"] == []


def test_revise_scene_compile_error_gets_line_number_feedback(database_url, tmp_path, dbos_schema):
    result = _run_revise(
        database_url,
        tmp_path,
        dbos_schema,
        "revise_scene_error_once",
        [(20000, "Make the row label bigger.", "Bigger label")],
    )
    new = result["new"]
    assert new["state"] == "ready", new["error"]
    scene = result["new_artifacts"]["scene_source"][0]["content"]
    assert "SCENE_FIXED_ERROR_1" in scene["scene_ts"]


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


def test_revise_scene_method_restart_does_not_repeat_model_calls(
    database_url, tmp_path, dbos_schema
):
    # The scene method is killed once every line checkpoint is saved (the sheet
    # judge is the first call after the lines finish). The restart must continue
    # from the saved work: no plan, critic, rewrite or code call runs twice
    # (ADR 0020; the one durable step pattern).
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
        executor_id="revise-scene-method-crash",
        scenario="revise_happy",
        pause_step="produce.scene_judge",
        model_log=model_log,
        log_path=tmp_path / "w1.log",
    )
    worker2 = None
    try:
        _wait_pause(hook_dir, "produce.scene_judge", worker)
        os.kill(worker.pid, signal.SIGKILL)
        worker.wait(timeout=5)
        close_worker(worker)
        (hook_dir / "release_produce.scene_judge").write_text("go", encoding="utf-8")
        worker2 = spawn_worker(
            database_url=database_url,
            media_dir=tmp_path / "media",
            work_dir=tmp_path / "work",
            spool=spool,
            hook_dir=hook_dir,
            dbos_schema=dbos_schema,
            executor_id="revise-scene-method-crash",
            scenario="revise_happy",
            pause_step="produce.scene_judge",
            model_log=model_log,
            log_path=tmp_path / "w2.log",
        )
        new_row = wait_state(database_url, new_id, {"ready", "failed"}, timeout_s=120.0)
        if new_row["state"] == "ready":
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
    assert new_row["state"] == "ready", new_row["error"]
    roles = [
        json.loads(line) for line in model_log.read_text(encoding="utf-8").splitlines() if line
    ]
    counts = Counter(entry["role"] for entry in roles)
    # Every line finished before the kill; the restart reads their checkpoints.
    assert counts["creative_scene_plan"] == 4
    assert counts["creative_scene_plan_viewer"] == 4
    assert counts["creative_scene_plan_rewrite"] == 4
    assert counts["creative_scene_candidate"] == 4
    assert counts["creative_scene_judge"] == 1
    assert counts["creative_scene_remark_judge"] == 1
    manifest = _artifacts(database_url, new_id)["creative_manifest"][0]["content"]
    assert manifest["scene_plan"].startswith("## PLAN REWRITTEN")
