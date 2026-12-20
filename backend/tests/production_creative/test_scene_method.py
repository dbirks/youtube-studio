"""Scene-method tests: example prompt, four plan/code lines, three-moment sheets, judge."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from studio.director.db import get_sync_engine
from studio.production.creative.claims import ledger_prompt
from studio.production.creative.prompts import (
    demo_api_example,
    kit_reference,
    plan_viewer_prompt,
    scene_plan_prompt,
    scene_system_prompt,
)
from studio.production.creative.scene import (
    compose_sheet,
    empty_speech_moments,
    first_good_lines,
    layout_fact_lines,
    measure_width_fill,
    measured_size_lines,
    pick_corrected,
    pick_preferred_scene,
    sentence_frames,
    sheet_frames,
)
from studio.production.creative.scene_agents import (
    run_revision_scene,
    scene_candidate_angles,
)
from studio.production.creative.schemas import ScreenScript
from studio.production.creative.state import save_checkpoint

from .fake_renderer import box_png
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
from .scripted_setup import make_model_factory, scripted_screen


def _count_roles(roles: list[dict], role: str) -> int:
    return sum(1 for item in roles if item.get("role") == role)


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


def _run_produce(
    database_url: str, tmp_path: Path, dbos_schema: str, scenario: str, *, timeout_s: float = 120.0
):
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
                text("SELECT state FROM job_outbox WHERE id = :id"), {"id": uuid.UUID(outbox)}
            ).scalar_one()
        raise AssertionError(
            f"poll={worker.poll()} outbox={ob_state}\n" + worker_log_tail(worker)
        ) from None
    finally:
        close_worker(worker)
        stop_proc(renderer)
    return row, ids, _artifacts(database_url, ids["revision_id"]), _model_roles(model_log)


def _model_roles(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _screen() -> ScreenScript:
    lines = [
        ("s1", "a", "Why does one lookup read 24 rows from a large table beside the model?"),
        ("s2", "a", "Each token hashes into a small group of columns with 8 heads."),
        ("s3", "b", "A lookup retrieves those rows and adds them to one layer."),
        ("s4", "b", "Every retrieved row is exactly 264 bytes of stored values."),
    ]
    return ScreenScript.model_validate(
        {
            "language": "en",
            "title": "One lookup reads 24 rows",
            "scenes": [
                {"id": "a", "title": "lookup", "showing": "table", "simplifies": "collisions"},
                {"id": "b", "title": "rows", "showing": "rows", "simplifies": "timing"},
            ],
            "lines": [
                {
                    "id": line_id,
                    "scene_id": scene_id,
                    "text": text,
                    "claim_ids": ["c1"],
                    "pause_after_ms": 250,
                }
                for line_id, scene_id, text in lines
            ],
            "markers": [{"name": "read", "line_id": "s1", "phrase": "24 rows"}],
        }
    )


def test_scene_prompt_is_one_good_example_with_no_topic_words():
    prompt = scene_system_prompt()
    assert "Here is a scene that does this well" in prompt
    assert "ana@mail.com" in prompt and "k.card" in prompt
    assert "defineScene" in demo_api_example()
    assert "interface SceneKit" in kit_reference()
    for topic_word in ("DeepSeek", "Qwen", "Engram", "n-gram", "layer 15", "storyboard"):
        assert topic_word not in prompt
    assert "Hard visual rules" not in prompt and "skeleton" not in prompt.lower()
    assert "k.during" in prompt


def test_plan_prompt_has_no_toolkit_types_and_asks_for_the_plan():
    plan_prompt = scene_plan_prompt()
    assert "You only plan now, no code" in plan_prompt
    assert "at most 4 objects in one picture" in plan_prompt
    assert "An object appears only at the sentence that needs it" in plan_prompt
    assert "| object | from | until |" in plan_prompt
    assert "The toolkit (types;" not in plan_prompt
    assert "interface SceneKit" not in plan_prompt
    assert "without sound" in plan_viewer_prompt().lower()


def test_candidate_angles_are_different_treatment_views():
    treatment = {
        "mental_model": "the table is one shelf and the lookup is a hand",
        "spatial_representation": "a column of layers beside a tall table",
        "what_moves_and_why": "the row travels from the table into the second layer",
    }
    angles = scene_candidate_angles(treatment, 3)
    assert angles == [
        treatment["mental_model"],
        treatment["spatial_representation"],
        treatment["what_moves_and_why"],
    ]
    four = scene_candidate_angles(
        {**treatment, "where_it_breaks": "the late layers also read it"}, 4
    )
    assert len(four) == 4 and len(set(four)) == 4


def test_measure_width_and_compose_sheet(tmp_path: Path):
    small_path = tmp_path / "small.png"
    large_path = tmp_path / "large.png"
    small_path.write_bytes(box_png(64, 96, (18, 10, 31), (26, 20, 12, 12), (40, 120, 180)))
    large_path.write_bytes(box_png(64, 96, (18, 10, 31), (0, 0, 64, 64), (40, 120, 180)))
    small = measure_width_fill(
        [{"path": str(small_path), "text": "a", "line_id": "s1", "at_ms": 0}]
    )
    large = measure_width_fill(
        [{"path": str(large_path), "text": "a", "line_id": "s1", "at_ms": 0}]
    )
    assert small["mean"] < 0.4 < 0.8 < large["mean"]
    assert small["shares"][0] < 0.4
    sheet = compose_sheet(
        [
            {"path": str(small_path), "text": "first sentence", "line_id": "l1", "at_ms": 100},
            {"path": str(large_path), "text": "second sentence", "line_id": "l2", "at_ms": 200},
        ],
        tmp_path / "sheet.png",
    )
    assert sheet.is_file() and sheet.stat().st_size > 1000
    assert "visible objects cover" in measured_size_lines(small)[0]


def test_layout_facts_name_frame_and_problem():
    preview = {
        "layout_problems": [
            {
                "frame": 30,
                "code": "text_overlaps_text",
                "message": "label-1 overlaps label-2 by 40px",
            },
            {
                "frame": 30,
                "code": "text_overlaps_text",
                "message": "label-1 overlaps label-2 by 40px",
            },
        ]
    }
    facts = layout_fact_lines(preview)
    assert len(facts) == 1
    assert "frame-0030.png" in facts[0] and "1000 ms" in facts[0]
    assert "overlaps" in facts[0]


def test_empty_speech_moment_names_spoken_line_longer_than_1_5_s(tmp_path: Path):
    dark = tmp_path / "dark.png"
    dark.write_bytes(box_png(64, 96, (18, 10, 31), (0, 0, 1, 1), (18, 10, 31)))
    frames = [
        {"line_id": "l1", "text": "a", "at_ms": 100, "path": str(dark)},
        {"line_id": "l1", "text": "a", "at_ms": 500, "path": str(dark)},
        {"line_id": "l1", "text": "a", "at_ms": 900, "path": str(dark)},
    ]
    timing = {"line_bounds": {"l1": {"start_ms": 0, "end_ms": 3000}}}
    facts = empty_speech_moments(frames, measure_width_fill(frames), timing)
    assert facts and "line l1" in facts[0] and "no object" in facts[0]


def test_four_independent_lines_judge_and_one_correction(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "correction_accept"
    )
    assert row["state"] == "ready", row["error"]
    assert _count_roles(roles, "creative_scene_plan") == 4
    assert _count_roles(roles, "creative_scene_plan_viewer") == 4
    assert _count_roles(roles, "creative_scene_plan_rewrite") == 4
    assert _count_roles(roles, "creative_scene_candidate") == 4
    assert _count_roles(roles, "creative_scene_judge") == 2
    assert _count_roles(roles, "creative_scene_edit") == 1
    candidates = [entry for entry in roles if entry.get("role") == "creative_scene_candidate"]
    assert all(entry["has_plan"] for entry in candidates)
    manifest = artifacts["creative_manifest"][0]["content"]
    assert len(manifest["candidate_attempts"]) == 4
    assert manifest["judge"]["best"] in {"old", "new"}
    assert manifest["sheets"]
    assert len(manifest["rounds"]) == 1
    assert manifest["rounds"][0]["kept"] == "new"
    assert "SCENE_EDIT" in manifest["scene_ts"]
    judge_logs = [entry for entry in roles if entry.get("role") == "creative_scene_judge"]
    assert sorted(judge_logs[0]["sheet_ids"]) == ["1", "2", "3", "4"]
    assert judge_logs[0]["has_three_moments"] is True
    assert judge_logs[1]["sheet_ids"] == ["old", "new"]


def test_judge_misses_are_named_in_correction(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "correction_accept"
    )
    assert row["state"] == "ready", row["error"]
    edits = [entry for entry in roles if entry.get("role") == "creative_scene_edit"]
    assert edits and edits[0]["has_named_misses"]
    assert edits[0]["has_planned_repair_instruction"]
    manifest = artifacts["creative_manifest"][0]["content"]
    assert "FIXED_MISS_SENTENCE" in manifest["scene_ts"]


def test_worse_correction_is_dropped_and_winner_stays(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "correction_reject"
    )
    assert row["state"] == "ready", row["error"]
    assert _count_roles(roles, "creative_scene_edit") == 1
    manifest = artifacts["creative_manifest"][0]["content"]
    assert manifest["rounds"][0]["kept"] == "old"
    assert "SCENE_EDIT" not in manifest["scene_ts"]


def test_empty_moment_is_named_to_writer_in_correction(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, roles = _run_produce(database_url, tmp_path, dbos_schema, "empty_frames")
    assert row["state"] == "ready", row["error"]
    edits = [entry for entry in roles if entry.get("role") == "creative_scene_edit"]
    assert edits and edits[0]["has_silence_facts"]
    manifest = artifacts["creative_manifest"][0]["content"]
    assert manifest["silence_facts"]


def test_missing_during_object_goes_back_to_writer(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "missing_during"
    )
    assert row["state"] == "ready", row["error"]
    during_calls = [entry for entry in roles if entry.get("role") == "creative_scene_during_fix"]
    assert during_calls and during_calls[0]["has_missing_names"]
    manifest = artifacts["creative_manifest"][0]["content"]
    assert "DURING_FIXED" in manifest["scene_ts"]
    assert manifest["during_problems"] == []


def test_object_not_in_any_shot_goes_back_to_writer(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "object_not_in_shot"
    )
    assert row["state"] == "ready", row["error"]
    during_calls = [entry for entry in roles if entry.get("role") == "creative_scene_during_fix"]
    assert during_calls and during_calls[0]["has_missing_names"]
    manifest = artifacts["creative_manifest"][0]["content"]
    assert "DURING_FIXED" in manifest["scene_ts"]
    assert manifest["during_problems"] == []


def test_compile_error_goes_back_and_fixes_once(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "compile_error_once"
    )
    assert row["state"] == "ready", row["error"]
    assert _count_roles(roles, "creative_scene_fix") == 1
    manifest = artifacts["creative_manifest"][0]["content"]
    assert any(attempt.get("compile_fix_count") == 1 for attempt in manifest["candidate_attempts"])
    assert row["render_sha256"]


def test_compile_error_two_quick_fixes_per_line_then_drop(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "compile_error_forever", timeout_s=60.0
    )
    assert row["state"] == "failed"
    assert "No scene line compiled" in row["error"]
    assert _count_roles(roles, "creative_scene_fix") == 8  # 4 lines x 2 quick fixes
    assert "scene_source" not in artifacts


def test_one_invalid_line_is_dropped_others_still_finish(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "broken_candidate_1"
    )
    assert row["state"] == "ready", row["error"]
    assert _count_roles(roles, "creative_scene_fix") == 2
    manifest = artifacts["creative_manifest"][0]["content"]
    invalid = [item for item in manifest["candidate_attempts"] if item["invalid"]]
    assert len(invalid) == 1
    assert invalid[0]["compile_fix_count"] == 2
    assert "still fails after 2 compile fixes" in invalid[0]["error"]


def test_layout_facts_are_passed_in_correction_and_never_stop_video(
    database_url, tmp_path, dbos_schema
):
    row, _ids, artifacts, roles = _run_produce(database_url, tmp_path, dbos_schema, "layout_facts")
    assert row["state"] == "ready", row["error"]
    edits = [entry for entry in roles if entry.get("role") == "creative_scene_edit"]
    assert edits and edits[0]["has_layout_fact"] and edits[0]["has_size_fact"]
    manifest = artifacts["creative_manifest"][0]["content"]
    assert manifest["composition_problems"]
    layout_check = next(item for item in row["checks"] if item["code"] == "layout")
    assert layout_check["status"] == "warn"


def test_cut_at_edge_finding_triggers_the_correction_before_the_final_render(
    database_url, tmp_path, dbos_schema
):
    # The judge names no misses and nothing else is wrong: the measured cut at the picture edge
    # is the only thing that sends the chosen version back to the correction.
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "cut_correction"
    )
    assert row["state"] == "ready", row["error"]
    edits = [entry for entry in roles if entry.get("role") == "creative_scene_edit"]
    assert edits and edits[0]["has_cut_fact"]
    manifest = artifacts["creative_manifest"][0]["content"]
    assert manifest["rounds"] and manifest["rounds"][0]["cut_findings"] == 1
    assert any(
        problem.get("code") == "object_cut_at_edge" for problem in manifest["composition_problems"]
    )
    # The old version stands and its cut stays a warning on the finished video (ADR 0007).
    assert manifest["rounds"][0]["kept"] == "old"
    layout_check = next(item for item in row["checks"] if item["code"] == "layout")
    assert layout_check["status"] == "warn"


@pytest.mark.asyncio
async def test_revision_writer_gets_remark_moment_and_frame(tmp_path: Path, monkeypatch):
    from studio.director.config import set_model_override

    log = tmp_path / "models.jsonl"
    monkeypatch.setenv("STUDIO_CREATIVE_MODEL_LOG", str(log))
    png = tmp_path / "remark.png"
    png.write_bytes(box_png(64, 96, (18, 10, 31), (0, 0, 64, 64), (40, 120, 180)))
    set_model_override(make_model_factory("revise_frame"))
    try:
        code, plan, _usage = await run_revision_scene(
            previous_code="// OLD_SCENE\n",
            previous_plan="OLD PLAN\nSEEN: old",
            requests_json=json.dumps(
                [{"id": "r1", "at_ms": 20000, "quote": "make this bigger", "scene_title": "a"}]
            ),
            context_prompt="Speech and markers: l1 at 0 ms",
            models_cfg=object(),
            frames=[{"request_id": "r1", "at_ms": 20000, "path": str(png)}],
        )
    finally:
        set_model_override(None)
    assert "REVISED_SCENE" in code
    assert plan.startswith("REVISED PLAN")
    entries = [json.loads(line) for line in log.read_text().splitlines() if line]
    entry = next(item for item in entries if item["role"] == "creative_revision_scene")
    assert entry["has_remark_time"] is True
    assert entry["has_frame_image"] is True
    assert entry["has_previous_plan"] is True


def test_sheet_frames_use_early_middle_and_late_pictures_per_spoken_line():
    screen = _screen()
    timing = {
        "duration_ms": 60000,
        "line_bounds": {
            line_id: {"start_ms": index * 5000 + 1000, "end_ms": index * 5000 + 3000}
            for index, line_id in enumerate(["s1", "s2", "s3", "s4"])
        },
    }
    frames = sheet_frames(timing, screen)
    assert len(frames) == 12
    assert [item["line_id"] for item in frames[:3]] == ["s1", "s1", "s1"]
    assert [item["at_ms"] for item in frames[:3]] == [1300, 2000, 2700]
    assert frames[0]["text"] == screen.lines[0].text
    assert sentence_frames(timing, screen)[0]["at_ms"] == 2000


@pytest.mark.asyncio
async def test_first_good_lines_stops_the_never_answering_line():
    stopped: list[str] = []

    async def good(key: str):
        await asyncio.sleep(0.01)
        return {"valid": True, "line": key}

    async def never():
        await asyncio.Event().wait()

    async def slow():
        await asyncio.sleep(10)
        return {"valid": True, "line": "d"}

    started = asyncio.get_running_loop().time()
    results = await first_good_lines(
        [("a", good("a")), ("b", good("b")), ("c", never()), ("d", slow())],
        needed=2,
        grace_s=0.05,
        on_stop=stopped.extend,
    )
    elapsed = asyncio.get_running_loop().time() - started
    assert sorted(item["line"] for item in results) == ["a", "b"]
    assert sorted(stopped) == ["c", "d"]
    assert elapsed < 0.5


@pytest.mark.asyncio
async def test_first_good_lines_judges_one_line_alone_when_others_fail():
    async def valid():
        return {"valid": True, "line": "a"}

    async def bad():
        return {"valid": False, "line": "b", "error": "failed"}

    results = await first_good_lines(
        [("a", valid()), ("b", bad()), ("c", bad())],
        needed=2,
        grace_s=1.0,
    )
    assert sum(1 for item in results if item.get("valid")) == 1
    assert len(results) == 3


def test_word_fact_preference_and_correction_rule():
    clean = {"word_facts": []}
    dirty1 = {"word_facts": ['The speaker says "x", but these words are nowhere on screen.']}
    dirty2 = {"word_facts": ["a", "b"]}
    assert pick_preferred_scene(dirty1, [dirty1, clean]) is clean
    assert pick_preferred_scene(dirty1, [dirty1]) is dirty1
    assert pick_preferred_scene(dirty2, [dirty1, dirty2]) is dirty1
    assert pick_corrected(True, dirty1, clean) is True
    assert pick_corrected(True, clean, dirty1) is False
    assert pick_corrected(True, dirty1, dirty2) is False
    assert pick_corrected(False, dirty2, dirty1) is True


def test_screen_words_lines_go_to_correction_and_disappear(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "screen_words_bad"
    )
    assert row["state"] == "ready", row["error"]
    edits = [entry for entry in roles if entry.get("role") == "creative_scene_edit"]
    assert edits and edits[0]["has_word_facts"]
    manifest = artifacts["creative_manifest"][0]["content"]
    assert manifest["word_facts"] == []
    assert "FIXED_SCREEN_WORDS" in manifest["scene_ts"]
    check = next(item for item in row["checks"] if item["code"] == "scene_words")
    assert check["status"] == "pass"


def test_wrong_screen_words_stay_a_warning_and_video_is_made(database_url, tmp_path, dbos_schema):
    row, _ids, artifacts, _roles = _run_produce(
        database_url, tmp_path, dbos_schema, "screen_words_warn"
    )
    assert row["state"] == "ready", row["error"]
    manifest = artifacts["creative_manifest"][0]["content"]
    assert manifest["word_facts"]
    check = next(item for item in row["checks"] if item["code"] == "scene_words")
    assert check["status"] == "warn"
    assert "the screen says" in check["detail"]


def test_a_fabricated_on_screen_number_goes_to_correction_and_disappears(
    database_url, tmp_path, dbos_schema
):
    # The round-2 v4 fault: a card reading "18,165,452 rows" while the script
    # states other numbers. The deterministic check flags it, the correction is
    # fed the number, and the corrected scene passes.
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "screen_numbers_bad"
    )
    assert row["state"] == "ready", row["error"]
    edits = [entry for entry in roles if entry.get("role") == "creative_scene_edit"]
    assert edits and edits[0]["has_word_facts"]
    manifest = artifacts["creative_manifest"][0]["content"]
    assert manifest["word_facts"] == []
    assert "FIXED_SCREEN_NUMBERS" in manifest["scene_ts"]
    check = next(item for item in row["checks"] if item["code"] == "scene_words")
    assert check["status"] == "pass"


def test_an_uncorrectable_on_screen_number_stays_a_visible_warning(
    database_url, tmp_path, dbos_schema
):
    # A flagged on-screen number blocks the happy path until one correction;
    # when the correction cannot fix it, it stays a visible warning (the video
    # is still made, as it is for wrong words - ADR 0007).
    row, _ids, artifacts, roles = _run_produce(
        database_url, tmp_path, dbos_schema, "screen_numbers_warn"
    )
    assert row["state"] == "ready", row["error"]
    edits = [entry for entry in roles if entry.get("role") == "creative_scene_edit"]
    assert edits and edits[0]["has_word_facts"]
    manifest = artifacts["creative_manifest"][0]["content"]
    assert manifest["word_facts"]
    check = next(item for item in row["checks"] if item["code"] == "scene_words")
    assert check["status"] == "warn"
    assert "18,165,452" in check["detail"]


def test_an_object_is_found_under_the_name_the_code_gives_it():
    from studio.production.creative.scene import during_problems

    plan = (
        "| object | from | until |\n|---|---|---|\n| lookup_grid | a | b |\n"
        "| gate | a | b |\n| clerk | a | b |\n"
    )
    code = (
        "k.during(m.a, m.b, lookupGrid);\n"
        "k.during(\n  m.a,\n  m.b,\n  gateTop,\n  gateBottom,\n);\n"
        "k.shots([{ at: 0, show: [lookupGrid, gateTop] }]);\n"
    )
    assert during_problems(code, plan) == [
        "clerk: no k.during call yet",
        "clerk: not shown in any k.shots shot",
    ]
