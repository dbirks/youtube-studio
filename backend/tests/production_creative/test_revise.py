"""Offline revise workflow tests: remarks become quoted change requests,
unchanged segments keep audio, picture remarks rebuild the scene with the scene
method (ADR 0020) while words-only remarks keep the remark edit, before/after
vision comparison produces change_summary, old revision untouched, failure and
retry branches."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

from sqlalchemy import text

from studio.director.db import get_sync_engine
from studio.production.creative.db import create_revision_from_base, load_creative_manifest
from studio.production.creative.workflows_revise import (
    _compare_frame_plan,
    revise_revision_id,
    step_revise_compare,
)

from .fake_renderer import solid_png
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
    # A picture remark never rewrites the words: the revised script is the
    # base's script word for word (the owner's request is not narration).
    assert [row["written"] for row in rows] == [row["written"] for row in old_before["script"]]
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
    # A picture remark never runs the words edit.
    assert not [entry for entry in roles if entry["role"] == "scripting_revise_words"]
    role_counts = Counter(entry["role"] for entry in roles)
    assert role_counts["creative_scene_plan"] == 4
    assert role_counts["creative_scene_candidate"] == 4
    assert role_counts["creative_scene_remark_judge"] == 1
    assert role_counts["creative_revision_scene"] == 0
    plan_calls = [entry for entry in roles if entry["role"] == "creative_scene_plan"]
    assert all(entry["has_owner_block"] for entry in plan_calls)
    # The plan writer is told to read the owner's quantities literally.
    assert all(entry["has_literal_quantities"] for entry in plan_calls)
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


def test_revise_four_picture_remarks_never_rewrite_the_words(database_url, tmp_path, dbos_schema):
    # The real failure (revision 0b4aee55): four spoken remarks, all about the
    # picture, were all run through the words edit, which pasted the owner's
    # request into the narration and replaced the named models with "one
    # system". Classification now runs before the script step: no words
    # remark, no words edit, the script and the segment audio are reused
    # exactly, and the scene method rebuilds the picture for all four.
    result = _run_revise(
        database_url,
        tmp_path,
        dbos_schema,
        "revise_happy",
        [
            (
                0,
                "When it says the table reads at one or two layers, I can't see that at all.",
                "Read layers invisible",
            ),
            (
                20000,
                "Show me the stack and light up the layer where each model "
                "actually reads the table",
                "Light up read layers",
            ),
            (34000, "One layer for one model, two for the other", "Layer counts differ"),
            (40000, "and drop most of the name tags", "Fewer name tags"),
        ],
    )
    new = result["new"]
    assert new["state"] == "ready", new["error"]
    # The words edit never ran; the script is the base's, word for word.
    roles = result["roles"]
    assert not [entry for entry in roles if entry["role"] == "scripting_revise_words"]
    assert [row["written"] for row in new["script"]] == [
        row["written"] for row in result["old_before"]["script"]
    ]
    # The narration is reused: no segment was recorded again.
    assert not [entry for entry in result["calls"] if entry.get("kind") == "speech"]
    # All four remarks are picture remarks with resolved targets, and the
    # scene was rebuilt with the scene method.
    targets = result["new_artifacts"]["remark_targets"][0]["content"]
    assert [entry["kind"] for entry in targets["requests"]] == ["picture"] * 4
    assert len(targets["picture_requests"]) == 4
    manifest = result["new_artifacts"]["creative_manifest"][0]["content"]
    assert manifest["scene_plan"].startswith("## PLAN REWRITTEN")
    compare = result["new_artifacts"]["revision_compare"][0]["content"]
    assert [outcome["request_id"] for outcome in compare["outcomes"]] == [
        str(request["id"]) for request in targets["requests"]
    ]


def test_revise_words_remark_still_edits_the_words(database_url, tmp_path, dbos_schema):
    # A remark that asks for a change in the words still reaches the words
    # edit: the sentence is rephrased and re-narrated, everything else stays.
    result = _run_revise(
        database_url,
        tmp_path,
        dbos_schema,
        "revise_words_only",
        [(20000, "Say the row size in words; the voice says it unclearly.", "Say the size")],
    )
    new = result["new"]
    assert new["state"] == "ready", new["error"]
    role_counts = Counter(entry["role"] for entry in result["roles"])
    assert role_counts["scripting_revise_words"] == 1
    written = [row["written"] for row in new["script"]]
    assert any("clearly" in text for text in written)
    assert written != [row["written"] for row in result["old_before"]["script"]]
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


def test_compare_frame_plan_covers_the_resolved_targets():
    # The before/after frames follow each remark's resolved target: the named
    # sentences' own times in each video's bounds, the whole video's three
    # evenly spaced frames, the pinned time otherwise (ADR 0020 follow-up).
    requests = [
        {
            "id": "r-quote",
            "at_ms": 0,
            "kind": "picture",
            "target": "quote",
            "line_ids": ["s5", "s2"],
        },
        {"id": "r-whole", "at_ms": 0, "kind": "picture", "target": "whole", "line_ids": []},
        {"id": "r-time", "at_ms": 12000, "kind": "picture", "target": "time", "line_ids": ["s3"]},
        {"id": "r-words", "at_ms": 5000, "kind": "words", "target": "", "line_ids": []},
        {"id": "r-legacy", "at_ms": 7000},
    ]
    base_bounds = {
        "s2": {"start_ms": 4750, "end_ms": 8950},
        "s5": {"start_ms": 18100, "end_ms": 22300},
    }
    new_bounds = {
        "s3": {"start_ms": 9200, "end_ms": 13400},
        "s5": {"start_ms": 20000, "end_ms": 24200},
    }
    plan = _compare_frame_plan(
        requests,
        base_bounds=base_bounds,
        new_bounds=new_bounds,
        base_duration=50000,
        new_duration=52000,
        base_text={"s5": "old five"},
        new_text={"s5": "new five"},
    )
    by_request: dict[str, list[dict[str, Any]]] = {}
    for entry in plan:
        by_request.setdefault(entry["request_id"], []).append(entry)
    # A quote-named remark: a frame at the start of each named sentence plus
    # ~40% of its length, from each video's own bounds; a sentence the other
    # video's script does not know falls back to the pinned time.
    quote_times = {(e["side"], e["line_id"]): e["at_ms"] for e in by_request["r-quote"]}
    assert quote_times[("before", "s5")] == 18100 + int(0.4 * 4200)
    assert quote_times[("after", "s5")] == 20000 + int(0.4 * 4200)
    assert quote_times[("before", "s2")] == 4750 + int(0.4 * 4200)
    assert quote_times[("after", "s2")] == 0
    after_s5 = next(
        e for e in by_request["r-quote"] if e["side"] == "after" and e["line_id"] == "s5"
    )
    assert after_s5["sentence"] == "new five"
    # A whole-video remark: three evenly spaced frames per video.
    assert sorted(e["at_ms"] for e in by_request["r-whole"] if e["side"] == "before") == [
        8333,
        25000,
        41666,
    ]
    assert sorted(e["at_ms"] for e in by_request["r-whole"] if e["side"] == "after") == [
        8666,
        26000,
        43333,
    ]
    # A time-pinned remark, a words remark and an unresolved request keep the
    # pinned time on both videos.
    assert [e["at_ms"] for e in by_request["r-time"]] == [12000, 12000]
    assert [e["at_ms"] for e in by_request["r-words"]] == [5000, 5000]
    assert [e["at_ms"] for e in by_request["r-legacy"]] == [7000, 7000]


def test_revise_compare_frames_follow_the_named_sentence(
    database_url, tmp_path, creative_settings, monkeypatch
):
    # The before/after check looks at the sentence each remark names, not at
    # the pinned time: the real revision's remarks were pinned at 0 ms (the
    # empty first frame) while the change shows at the named sentence. The
    # real extraction path runs; the fake videos cannot be decoded, so
    # extract_frame_at records the times it is asked for.
    from studio.director.config import set_model_override
    from studio.production.creative import workflows_revise as revise_module
    from studio.production.creative.config import set_inference_client_factory

    from .scripted_setup import CreativeFakeInference, make_model_factory

    set_model_override(make_model_factory("revise_happy"))
    set_inference_client_factory(lambda models_cfg: CreativeFakeInference())
    requested: list[tuple[str, int, str]] = []

    def fake_extract(video_path, at_ms, out_path):
        requested.append((str(video_path), int(at_ms), Path(out_path).name))
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(solid_png(8, 8, (30, 60, 90)))
        return out

    monkeypatch.setattr(revise_module, "extract_frame_at", fake_extract)
    ids = seed_base(database_url)
    seed_ready_source_revision(database_url, tmp_path / "media", ids)
    base_id = uuid.UUID(ids["revision_id"])
    new_id = str(create_revision_from_base(database_url, base_revision_id=base_id, run_id=None))
    base_manifest = load_creative_manifest(database_url, base_id)
    assert base_manifest is not None
    base_s5 = base_manifest["line_bounds"]["s5"]
    new_bounds = {
        line_id: {
            "start_ms": int(done["start_ms"]) + 1900,
            "end_ms": int(done["end_ms"]) + 1900,
        }
        for line_id, done in base_manifest["line_bounds"].items()
    }
    timing = {"duration_ms": 52000, "line_bounds": new_bounds}
    requests = [
        {
            "id": "r-quote",
            "at_ms": 0,
            "scene_id": "b",
            "scene_title": "Reading rows",
            "quote": "Show the 264 byte row beside its label.",
            "short": "",
            "panel": None,
        },
        {
            "id": "r-whole",
            "at_ms": 0,
            "scene_id": "",
            "scene_title": "",
            "quote": "The whole video feels slow.",
            "short": "",
            "panel": None,
        },
        {
            "id": "r-words",
            "at_ms": 5000,
            "scene_id": "a",
            "scene_title": "The lookup",
            "quote": "Say the row size in words.",
            "short": "",
            "panel": None,
        },
    ]
    remark_plan = {
        "requests": [
            {**requests[0], "kind": "picture", "why": "", "line_ids": ["s5"], "target": "quote"},
            {**requests[1], "kind": "picture", "why": "", "line_ids": [], "target": "whole"},
            {**requests[2], "kind": "words", "why": "", "line_ids": [], "target": ""},
        ],
        "picture_requests": [],
        "warnings": [],
    }
    start = {
        "input": {"project_id": ids["project_id"], "revision_id": new_id},
        "requests": requests,
        "base_manifest": base_manifest,
        "base_screen": base_manifest["screen_script"],
        "note": None,
    }
    result = asyncio.run(
        step_revise_compare(
            new_id,
            ids["revision_id"],
            json.dumps(start),
            json.dumps(timing),
            json.dumps({"out_dir": str(tmp_path / "final")}),
            json.dumps(remark_plan),
            json.dumps({"screen": base_manifest["screen_script"], "usages": []}),
        )
    )
    after_video = str(tmp_path / "final" / "video.mp4")
    quote_before = [ms for video, ms, name in requested if name.startswith("before-00-")]
    quote_after = [ms for video, ms, name in requested if name.startswith("after-00-")]
    before_videos = {video for video, _ms, name in requested if name.startswith("before-")}
    after_videos = {video for video, _ms, name in requested if name.startswith("after-")}
    # The frame is inside the named sentence (its start plus ~40% of its
    # length), from each video's own bounds — not at the pinned 0 ms.
    new_s5 = new_bounds["s5"]
    assert quote_before == [
        base_s5["start_ms"] + int(0.4 * (base_s5["end_ms"] - base_s5["start_ms"]))
    ]
    assert quote_after == [new_s5["start_ms"] + int(0.4 * (new_s5["end_ms"] - new_s5["start_ms"]))]
    assert 0 not in quote_before and 0 not in quote_after
    assert before_videos and after_videos == {after_video} and after_video not in before_videos
    # A whole-video remark compares three evenly spaced frames per video.
    assert sorted(ms for video, ms, name in requested if name.startswith("before-01-")) == [
        8333,
        25000,
        41666,
    ]
    assert sorted(ms for video, ms, name in requested if name.startswith("after-01-")) == [
        8666,
        26000,
        43333,
    ]
    # A words remark keeps the pinned time on both videos.
    assert [ms for video, ms, name in requested if name.startswith("before-02-")] == [5000]
    assert [ms for video, ms, name in requested if name.startswith("after-02-")] == [5000]
    # The comparison artifact and the change summary are written as before.
    artifacts = _artifacts(database_url, new_id)
    assert artifacts["revision_compare"][0]["content"]["outcomes"]
    row = revision_row(database_url, new_id)
    assert row is not None and row["change_summary"]
    assert json.loads(result)["change_summary"] == row["change_summary"]


def test_revise_compare_takes_the_quote_from_the_request(database_url, tmp_path, dbos_schema):
    """Seen live: the check model retyped a quote's punctuation on every retry and the whole
    rendered revision failed. The quote now comes from the request, never from the model."""
    quote = "Only show numbers. The narration says."
    result = _run_revise(
        database_url,
        tmp_path,
        dbos_schema,
        "revise_compare_retyped_quote",
        [(12000, quote, "Numbers")],
    )
    new = result["new"]
    assert new["state"] == "ready", new["error"]
    outcomes = result["new_artifacts"]["revision_compare"][0]["content"]["outcomes"]
    assert [outcome["quote"] for outcome in outcomes] == [quote]


def test_revise_keeps_the_video_when_the_comparison_is_unusable(
    database_url, tmp_path, dbos_schema
):
    """An unusable comparison answer leaves a finished video with a warning, not a failure."""
    result = _run_revise(
        database_url,
        tmp_path,
        dbos_schema,
        "revise_compare_unusable",
        [(12000, "Make the table shelf brighter here.", "Brighter shelf")],
    )
    new = result["new"]
    assert new["state"] == "ready", new["error"]
    check = next(c for c in new["checks"] if c["code"] == "change_requests")
    assert check["status"] == "warn"
    assert new["change_summary"].startswith('Not checked: "Make the table shelf brighter here."')
