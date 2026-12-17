"""Offline branch tests for produce: script repair/failure, compile-error feedback
rounds, visual-review best-version selection, clean review, final checks failure."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from sqlalchemy import text

from studio.director.db import get_sync_engine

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


def _model_roles(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _run_produce(
    database_url: str,
    tmp_path: Path,
    dbos_schema: str,
    scenario: str,
    *,
    timeout_s: float = 40.0,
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
    model_log = tmp_path / "models.jsonl"
    renderer = start_fake_renderer(spool)
    worker = spawn_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        scenario=scenario,
        log_path=tmp_path / "worker.log",
        model_log=model_log,
    )
    try:
        row = wait_state(database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=timeout_s)
        if row["state"] == "failed":
            wait_outbox_state(database_url, outbox, "failed")
        else:
            wait_outbox_state(database_url, outbox, "done")
    except Exception:
        eng = get_sync_engine(database_url)
        with eng.connect() as conn:
            ob_state = conn.execute(
                text("SELECT state FROM job_outbox WHERE id = :id"),
                {"id": uuid.UUID(outbox)},
            ).scalar_one()
        raise AssertionError(
            f"poll={worker.poll()} outbox={ob_state}\n" + worker_log_tail(worker)
        ) from None
    finally:
        close_worker(worker)
        stop_proc(renderer)
    return row, ids, _artifacts(database_url, ids["revision_id"]), _model_roles(model_log)


def test_script_repair_once_recovers_and_writes_critique(database_url, tmp_path, dbos_schema):
    row, ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "script_invalid_once"
    )
    assert row["state"] == "ready", row["error"]
    assert _count_roles(roles, "creative_script") == 2  # invalid then repaired
    assert _count_roles(roles, "creative_critique") == 1
    assert _count_roles(roles, "creative_rewrite") == 1
    draft = artifacts["script_draft"][0]["content"]
    assert draft["critique"]["can_predict"]
    assert "unclear" in draft["critique"]
    assert draft["screen"]["lines"][0]["text"].startswith("Why does one lookup read 24 rows")
    del ids


def _count_roles(roles: list[dict], role: str) -> int:
    return sum(1 for item in roles if item.get("role") == role)


def test_script_greeting_fails_with_plain_reason_and_partial_none(
    database_url, tmp_path, dbos_schema
):
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "script_greeting"
    )
    assert row["state"] == "failed"
    assert "script model did not produce a valid" in row["error"]
    assert "Hello and welcome" in row["error"] or "greeting" in row["error"]
    assert "script_draft" not in artifacts
    assert _count_roles(roles, "creative_script") == 3  # initial + two repairs


def test_scene_compile_error_feedback_with_line_numbers_then_success(
    database_url, tmp_path, dbos_schema
):
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "scene_error_once"
    )
    assert row["state"] == "ready", row["error"]
    assert _count_roles(roles, "creative_scene_fix") == 1
    scene = artifacts["scene_source"][0]["content"]
    assert "SCENE_FIXED_ERROR_1" in scene["scene_ts"]


def test_scene_stops_after_five_fix_rounds(database_url, tmp_path, dbos_schema):
    row, ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "scene_error_forever"
    )
    assert row["state"] == "failed"
    assert "5 error-fix rounds" in row["error"]
    assert "scene.ts:4:2" in row["error"]
    assert _count_roles(roles, "creative_scene_fix") == 5
    assert "script_draft" in artifacts
    assert "scene_source" not in artifacts
    del ids


def test_visual_review_keeps_best_version_not_last_and_warns(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, roles = _run_produce(database_url, tmp_path, dbos_schema, "review_best")
    assert row["state"] == "ready", row["error"]
    assert _count_roles(roles, "creative_visual_review") == 4
    assert _count_roles(roles, "creative_scene_review_fix") == 3
    manifest = artifacts["creative_manifest"][0]["content"]
    assert "SCENE_V1" in manifest["scene_ts"]
    assert "SCENE_REVIEW_FIXED" not in manifest["scene_ts"]
    assert len(manifest["findings"]) == 1
    assert manifest["findings"][0]["severity"] == "low"
    assert len(manifest["attempts"]) == 4
    check = next(c for c in row["checks"] if c["code"] == "visual_review")
    assert check["status"] == "warn"
    assert "row label sits slightly away" in check["detail"]
    assert "concrete_change" not in check["detail"]  # plain words, not raw JSON
    review_artifact = artifacts["visual_review"][0]["content"]
    assert review_artifact["findings"][0]["frame"].startswith("frame-")
    statuses = {c["code"]: c["status"] for c in row["checks"]}
    assert statuses["visual_review"] == "warn"
    assert statuses["final_frames"] == "pass"


def test_visual_review_clean_stops_after_one_round(database_url, tmp_path, dbos_schema):
    row, _ids, _artifacts, roles = _run_produce(database_url, tmp_path, dbos_schema, "review_clean")
    assert row["state"] == "ready"
    assert _count_roles(roles, "creative_visual_review") == 1
    assert _count_roles(roles, "creative_scene_review_fix") == 0
    check = next(c for c in row["checks"] if c["code"] == "visual_review")
    assert check["status"] == "pass"


def test_later_better_visual_fix_replaces_first_attempt(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "review_fix_until_clean"
    )
    assert row["state"] == "ready"
    assert _count_roles(roles, "creative_visual_review") == 2
    scene = artifacts["scene_source"][0]["content"]
    assert "SCENE_REVIEW_FIXED_1" in scene["scene_ts"]


def test_failed_final_checks_keep_partial_work_and_fail_revision(
    database_url, tmp_path, dbos_schema
):
    row, _ids, artifacts, _roles = _run_produce(database_url, tmp_path, dbos_schema, "checks_fail")
    assert row["state"] == "failed"
    assert "Spoken words match the script failed" in row["error"]
    checks = row["checks"]
    assert any(c["code"] == "words" and c["status"] == "fail" for c in checks)
    assert "scene_source" in artifacts  # partial creative work preserved
    assert row["video_artifact_id"] is None
