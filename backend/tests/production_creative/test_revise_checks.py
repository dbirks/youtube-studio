"""Offline revise-check tests: a revision gets the same checks as a first
production. Seen live 2026-12-19 on "Why a Lookup Beats a Calculation"
revision 2: an empty picture from 0:00 to 0:39.5 passed the "Final MP4 frames"
check because the revise path called the final sanity without timing, the
preview carried no static/word/number checks, and the script's repeated clause
was never re-checked. Each scenario below shows one check firing in the revise
workflow (scripted setup; the STATIC_FRAMES marker of the fake renderer)."""

from __future__ import annotations

import json
import shutil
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

#: A words remark: the scripted classification keeps these scenarios on the
#: words-only revise path, where the preview and script checks are new.
REMARK_BODY = "Say it once, clearly; the picture stays the same."


def _roles_of(model_log: Path) -> list[dict]:
    if not model_log.is_file():
        return []
    return [json.loads(line) for line in model_log.read_text(encoding="utf-8").splitlines() if line]


def _count_roles(roles: list[dict], role: str) -> int:
    return sum(1 for item in roles if item.get("role") == role)


def _manifest(database_url: str, revision_id: str) -> dict:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        content = (
            conn.execute(
                text(
                    "SELECT content FROM artifact WHERE revision_id = :rid "
                    "AND kind = 'creative_manifest'"
                ),
                {"rid": uuid.UUID(revision_id)},
            )
            .mappings()
            .one()["content"]
        )
    return dict(content)


def _scene_source(database_url: str, revision_id: str) -> str:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT content FROM artifact WHERE revision_id = :rid "
                    "AND kind = 'scene_source'"
                ),
                {"rid": uuid.UUID(revision_id)},
            )
            .mappings()
            .all()
        )
    return "\n".join(str(row["content"].get("scene_ts", "")) for row in rows)


def _run_revise_scenario(
    database_url: str,
    tmp_path: Path,
    dbos_schema: str,
    scenario: str,
    *,
    timeout_s: float = 120.0,
) -> dict:
    ids = seed_base(database_url)
    seed_ready_source_revision(database_url, tmp_path / "media", ids, scenario=scenario)
    old_before = revision_row(database_url, ids["revision_id"])
    add_remark(database_url, ids["revision_id"], at_ms=20000, body=REMARK_BODY, short="Say it once")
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
        row = wait_state(database_url, new_id, {"ready", "failed"}, timeout_s=timeout_s)
        if row["state"] == "ready":
            wait_outbox_state(database_url, outbox, "done")
        else:
            wait_outbox_state(database_url, outbox, "failed")
    except Exception:
        raise AssertionError(worker_log_tail(worker)) from None
    finally:
        close_worker(worker)
        stop_proc(renderer)
    return {
        "row": row,
        "roles": _roles_of(model_log),
        "new_id": new_id,
        "ids": ids,
        "old_before": old_before,
    }


def test_a_repeated_clause_in_the_base_script_is_repaired_in_the_revision(
    database_url, tmp_path, dbos_schema
):
    # The base script's last line repeats the previous line's clause word for
    # word (the live defect). A revision keeps unchanged lines and never
    # checked them; now the whole revised script gets the script checks and
    # the repeated sentence is dropped as a minimal edit, recorded in the
    # change_summary. The old revision keeps its script untouched.
    result = _run_revise_scenario(database_url, tmp_path, dbos_schema, "revise_repeated_clause")
    row = result["row"]
    assert row["state"] == "ready", row["error"]
    written = [str(item["written"]) for item in row["script"]]
    assert len(written) == 10
    # The repeated clause is trimmed; the line keeps its new idea.
    assert "How many rows one lookup reads on each token" not in " ".join(written)
    assert any(text.startswith("Is what the head count decides") for text in written)
    assert "Script repair" in row["change_summary"]
    assert "trimmed" in row["change_summary"]
    assert "repeated the clause" in row["change_summary"]
    old_after = revision_row(database_url, result["ids"]["revision_id"])
    assert old_after["script"] == result["old_before"]["script"]
    assert "How many rows one lookup reads on each token" in " ".join(
        str(item["written"]) for item in old_after["script"]
    )


def test_an_empty_picture_is_caught_at_preview_and_corrected_before_the_final(
    database_url, tmp_path, dbos_schema
):
    # The words-only revise path had no preview checks: a frozen picture
    # reached the final render. The preview static check now fires, and the
    # one correction round replaces the picture before the final render.
    result = _run_revise_scenario(database_url, tmp_path, dbos_schema, "revise_static_picture")
    row = result["row"]
    assert row["state"] == "ready", row["error"]
    edits = [entry for entry in result["roles"] if entry.get("role") == "creative_scene_edit"]
    assert len(edits) == 1
    assert edits[0]["has_static_facts"]
    assert "FIXED_STATIC" in _scene_source(database_url, result["new_id"])
    manifest = _manifest(database_url, result["new_id"])
    corrected = [item for item in manifest["attempts"] if item.get("corrected")]
    assert corrected and corrected[0]["static_findings"] >= 1
    statuses = {item["code"]: item["status"] for item in row["checks"]}
    assert statuses["final_frames"] == "pass"


def test_a_static_picture_the_correction_cannot_fix_is_named_on_the_final_video(
    database_url, tmp_path, dbos_schema
):
    # When the correction cannot fix the frozen picture, the REAL final sanity
    # step names the stretch on the final MP4 as a warning (ADR 0007); the
    # video is still made. Needs ffmpeg: the fake renderer writes a real
    # frozen MP4 for the STATIC_FRAMES scene and no sanity override is set.
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is not installed")
    result = _run_revise_scenario(
        database_url, tmp_path, dbos_schema, "revise_static_final", timeout_s=180.0
    )
    row = result["row"]
    assert row["state"] == "ready", row["error"]
    frames_check = next(item for item in row["checks"] if item["code"] == "final_frames")
    assert frames_check["status"] == "warn"
    assert "did not change" in frames_check["detail"]
    edits = [entry for entry in result["roles"] if entry.get("role") == "creative_scene_edit"]
    assert len(edits) == 1  # the correction was tried and could not fix it


def test_wrong_screen_words_are_caught_at_preview_and_corrected(
    database_url, tmp_path, dbos_schema
):
    result = _run_revise_scenario(database_url, tmp_path, dbos_schema, "revise_screen_words")
    row = result["row"]
    assert row["state"] == "ready", row["error"]
    edits = [entry for entry in result["roles"] if entry.get("role") == "creative_scene_edit"]
    assert len(edits) == 1
    assert edits[0]["has_word_facts"]
    assert "FIXED_SCREEN_WORDS" in _scene_source(database_url, result["new_id"])


def test_a_fabricated_screen_number_is_caught_at_preview_and_corrected(
    database_url, tmp_path, dbos_schema
):
    result = _run_revise_scenario(database_url, tmp_path, dbos_schema, "revise_screen_numbers")
    row = result["row"]
    assert row["state"] == "ready", row["error"]
    edits = [entry for entry in result["roles"] if entry.get("role") == "creative_scene_edit"]
    assert len(edits) == 1
    assert edits[0]["has_word_facts"]
    assert "FIXED_SCREEN_NUMBERS" in _scene_source(database_url, result["new_id"])
