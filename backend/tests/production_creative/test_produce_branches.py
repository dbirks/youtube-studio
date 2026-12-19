"""Offline produce branch tests after the plan-first scene method."""

from __future__ import annotations

from sqlalchemy import create_engine, text

from .test_scene_method import _count_roles, _run_produce


def test_compile_error_feedback_then_success(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "compile_error_once"
    )
    assert row["state"] == "ready", row["error"]
    assert _count_roles(roles, "creative_scene_fix") == 1
    manifest = artifacts["creative_manifest"][0]["content"]
    assert any(attempt.get("compile_fix_count") == 1 for attempt in manifest["candidate_attempts"])
    assert row["render_sha256"]
    # The video is stored under its own title (the candidate's), not the project's.
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            title = conn.execute(
                text("SELECT title FROM revision WHERE id = :id"), {"id": row["id"]}
            ).scalar_one()
    finally:
        engine.dispose()
    assert title == "Stack with side tables"


def test_scene_stops_after_three_compile_fixes_per_candidate(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "compile_error_forever", timeout_s=60.0
    )
    assert row["state"] == "failed"
    assert "No scene line compiled" in row["error"]
    assert _count_roles(roles, "creative_scene_fix") == 8  # 4 lines x 2 quick fixes
    assert "scene_source" not in artifacts


def test_plan_misses_and_layout_facts_are_warnings_not_gates(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, roles = _run_produce(database_url, tmp_path, dbos_schema, "layout_facts")
    assert row["state"] == "ready", row["error"]
    manifest = artifacts["creative_manifest"][0]["content"]
    assert manifest["composition_problems"]
    assert "PLAN REWRITTEN" in manifest["scene_plan"]
    layout_check = next(item for item in row["checks"] if item["code"] == "layout")
    assert layout_check["status"] == "warn"
    statuses = {item["code"]: item["status"] for item in row["checks"]}
    assert statuses["words"] == "pass"
    assert statuses["captions"] == "pass"
    assert statuses["caption_text"] == "pass"


def test_short_caption_is_a_warning_and_the_video_continues(database_url, tmp_path, dbos_schema):
    # A cue no repair can fix (a lone fast sentence with no room to merge or
    # extend) must not throw the video away: the run finishes and the checks
    # carry a "caption_timing" warning instead (ADR 0007: style, not integrity).
    row, _ids, artifacts, _roles = _run_produce(
        database_url, tmp_path, dbos_schema, "short_caption"
    )
    assert row["state"] == "ready", row["error"]
    checks = {item["code"]: item for item in row["checks"]}
    assert checks["caption_timing"]["status"] == "warn"
    assert "duration" in checks["caption_timing"]["detail"]
    assert row["render_sha256"]
    assert artifacts["creative_manifest"]


def test_worse_new_sheet_dropped_and_best_old_kept(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "judge_keeps_old"
    )
    assert row["state"] == "ready", row["error"]
    assert _count_roles(roles, "creative_scene_edit") == 1
    manifest = artifacts["creative_manifest"][0]["content"]
    assert len(manifest["rounds"]) == 1
    assert all(item["kept"] == "old" for item in manifest["rounds"])
    assert "SCENE_EDIT" not in manifest["scene_ts"]


def test_failed_final_checks_keep_partial_work_and_fail_revision(
    database_url, tmp_path, dbos_schema
):
    row, _ids, artifacts, _roles = _run_produce(database_url, tmp_path, dbos_schema, "checks_fail")
    assert row["state"] == "failed"
    assert "Spoken words match the script failed" in row["error"]
    checks = row["checks"]
    assert any(c["code"] == "words" and c["status"] == "fail" for c in checks)
    assert "scene_source" in artifacts
    assert row["video_artifact_id"] is None


def test_unclear_sentence_is_reworded_once_and_the_video_finishes_with_a_warning(
    database_url, tmp_path, dbos_schema
):
    # A segment still failing after every retake is not the end of the video:
    # the sentence is reworded once, re-narrated, and the video finishes with
    # a "narration_reworded" warning check; the stored script is the reworded
    # one (captions, scene and timing read it after voicing).
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "narration_reword"
    )
    assert row["state"] == "ready", row["error"]
    assert _count_roles(roles, "scripting_narration_reword") == 1
    reworded = [item for item in row["checks"] if item["code"] == "narration_reworded"]
    assert len(reworded) == 1
    assert reworded[0]["status"] == "warn"
    assert reworded[0]["detail"].startswith(
        "sentence s5 was reworded because the voice said it unclearly:"
    )
    assert "exactly 264 bytes" in reworded[0]["detail"]
    assert "two hundred sixty-four bytes" in reworded[0]["detail"]
    texts = " ".join(str(item["written"]) for item in row["script"])
    assert "two hundred sixty-four bytes" in texts
    assert "exactly 264 bytes" not in texts
    assert row["render_sha256"]


def test_a_reworded_sentence_that_still_fails_fails_the_video(database_url, tmp_path, dbos_schema):
    # The rewording happens once; a reworded sentence that the voice still
    # says unclearly fails the video with the usual message plus "after one
    # rewording".
    row, _ids, _artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "narration_reword_still_fails"
    )
    assert row["state"] == "failed"
    assert "Narration did not match the script" in row["error"]
    assert "after one rewording" in row["error"]
    assert _count_roles(roles, "scripting_narration_reword") == 1
    assert row["video_artifact_id"] is None


def test_a_passing_narration_never_calls_the_rewording(database_url, tmp_path, dbos_schema):
    row, _ids, _artifacts, roles = _run_produce(database_url, tmp_path, dbos_schema, "happy")
    assert row["state"] == "ready", row["error"]
    assert _count_roles(roles, "scripting_narration_reword") == 0
    assert not any(item["code"] == "narration_reworded" for item in row["checks"])
