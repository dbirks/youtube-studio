"""Offline produce branch tests after the plan-first scene method."""

from __future__ import annotations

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
