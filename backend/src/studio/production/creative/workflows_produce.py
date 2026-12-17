"""Durable produce workflow: one revision from script to stored ready video.

Stages: script (write + second-reader critique + one rewrite), narrate, time,
scene code (compile/preview errors with line numbers up to 5 fix rounds, visual
review up to 4 rounds keeping the best version), one final render, checks,
store. Every model/render step is a DBOS step with an idempotent checkpoint so
SIGKILL restarts and retry_revision continue from saved work.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path
from typing import Any

from dbos import DBOS
from sqlalchemy import text

from studio.director.db import get_sync_engine
from studio.director.policy import plain_style
from studio.production.creative import hooks
from studio.production.creative.agents import (
    run_script_agent,
    run_script_critique,
    run_script_rewrite,
)
from studio.production.creative.claims import ledger_prompt
from studio.production.creative.common_steps import (
    close_client,
    database_url,
    make_client,
    models_config,
    step_abandon_run,
    step_checks,
    step_final_sanity,
    step_finish_run,
    step_mark_failed,
    step_pick_first,
    step_render_final,
    step_render_preview,
    step_store_revision,
    workdir_for,
)
from studio.production.creative.config import (
    MAX_SCENE_FIX_ROUNDS,
    MAX_VISUAL_ROUNDS,
    creative_settings,
)
from studio.production.creative.db import (
    save_creative_artifact,
    save_failed_checks,
    save_scene_source_artifact,
    transition_revision,
)
from studio.production.creative.prompts import build_script_user_prompt
from studio.production.creative.scene import scene_context_prompt
from studio.production.creative.scene_agents import (
    run_scene_fix_error,
    run_scene_fix_review,
    run_scene_initial,
)
from studio.production.creative.schemas import ScreenScript
from studio.production.creative.state import (
    load_checkpoint,
    save_checkpoint,
    script_from_screen,
    serialize_narration,
    serialize_timing,
    voice_from_script,
)
from studio.production.creative.vision_agents import run_visual_review
from studio.production.media import narrate
from studio.production.media.narration import NarrationResult
from studio.production.media.script import CheckRow
from studio.production.media.timing import time as time_stage
from studio.voice.glossary import load_default_glossary


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False)


def _error_text(exc: BaseException) -> str:
    message = str(exc).strip() or "the stage failed"
    return plain_style(message, max_len=500)


def _combine_payload(input_data: dict[str, Any], media_dir: Path) -> dict[str, Any] | None:
    """Combine uses the visuals of parent_ids[0] and the script of parent_ids[1]."""
    from studio.core.media import resolve_artifact_path
    from studio.production.creative.db import load_creative_manifest, load_production_input

    parents = list(input_data["revision"].get("parent_ids") or [])
    if len(parents) < 2:
        return None
    db = database_url()
    vis_id = uuid.UUID(str(parents[0]))
    scr_id = uuid.UUID(str(parents[1]))
    vis_manifest = load_creative_manifest(db, vis_id)
    scr_manifest = load_creative_manifest(db, scr_id)
    vis_input = load_production_input(db, vis_id, uuid.UUID(input_data["project_id"]))
    del vis_input
    if vis_manifest is None or scr_manifest is None:
        raise RuntimeError("Combine needs both source revisions to have a saved creative manifest.")
    screen = dict(scr_manifest["screen_script"])
    timing = {
        "duration_ms": int(scr_manifest["duration_ms"]),
        "markers": dict(scr_manifest.get("markers") or {}),
        "line_bounds": dict(scr_manifest.get("line_bounds") or {}),
        "cues": [],
        "scenes": [],
    }
    # Rebuild cues/scenes from the script source revision's stored rows.
    eng = get_sync_engine(db)
    with eng.connect() as conn:
        row = (
            conn.execute(
                text("SELECT cues, scenes, duration_ms FROM revision WHERE id = :rid"),
                {"rid": scr_id},
            )
            .mappings()
            .one()
        )
        art = (
            conn.execute(
                text(
                    "SELECT path FROM artifact WHERE revision_id = :rid AND kind = 'narration_wav' "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"rid": scr_id},
            )
            .mappings()
            .first()
        )
    if row["duration_ms"]:
        timing["duration_ms"] = int(row["duration_ms"])
    for index, cue in enumerate(row["cues"] or []):
        cue_text = str(cue.get("text", ""))
        timing["cues"].append(
            {
                "index": index + 1,
                "start_ms": int(cue.get("start_ms", 0)),
                "end_ms": int(cue.get("end_ms", 0)),
                "text": " ".join(cue_text.splitlines()),
                "lines": cue_text.splitlines() or [cue_text],
            }
        )
    timing["scenes"] = [
        {
            "id": str(scene.get("id", "")),
            "title": str(scene.get("title", "")),
            "showing": str(scene.get("showing", "")),
            "simplifies": str(scene.get("simplifies", "")),
            "start_ms": int(scene.get("start_ms", 0)),
            "end_ms": int(scene.get("end_ms", 0)),
        }
        for scene in (row["scenes"] or [])
    ]
    if not art or not art["path"]:
        raise RuntimeError("The script revision has no stored narration audio.")
    segments = []
    for segment in scr_manifest.get("segments") or []:
        if segment.get("rel_path"):
            src_path = str(resolve_artifact_path(media_dir, str(segment["rel_path"])))
        elif segment.get("artifact_id"):
            src_path = str(
                resolve_artifact_path(
                    media_dir,
                    str(get_segment_artifact_path(db, str(segment["artifact_id"]))),
                )
            )
        else:
            continue
        segments.append(
            {
                "id": segment["id"],
                "written": segment["written"],
                "spoken": segment["spoken"],
                "wav_path": src_path,
                "pause_after_ms": int(segment.get("pause_after_ms", 300)),
                "check": {
                    "status": segment.get("check_status", "pass"),
                    "ok": bool(segment.get("check_ok", True)),
                    "heard": segment.get("heard", ""),
                    "failures": [],
                },
            }
        )
    timing["narration_path"] = str(resolve_artifact_path(media_dir, art["path"]))
    narration = {
        "joined_path": timing["narration_path"],
        "sample_rate": 24000,
        "duration_s": timing["duration_ms"] / 1000.0,
        "status": "pass",
        "failed_segment_ids": [],
        "segments": segments,
    }
    return {
        "screen_json": screen,
        "timing_json": timing,
        "narration_json": narration,
        "scene_code": str(vis_manifest.get("scene_ts") or ""),
    }


def get_segment_artifact_path(db: str, artifact_id: str) -> str | None:
    eng = get_sync_engine(db)
    with eng.connect() as conn:
        row = (
            conn.execute(
                text("SELECT path FROM artifact WHERE id = :id"),
                {"id": uuid.UUID(artifact_id)},
            )
            .mappings()
            .first()
        )
    return str(row["path"]) if row and row["path"] else None


@DBOS.step(name="creative.produce.start", preemptible=True)
async def step_start_produce(
    project_id_str: str,
    candidate_id_str: str,
    revision_id_str: str,
    run_id_str: str | None,
) -> str:
    from studio.production.creative.db import load_production_input

    hooks.record_marker("produce.start", {"revision_id": revision_id_str})
    hooks.maybe_pause("produce.start")
    input_data = load_production_input(
        database_url(), uuid.UUID(revision_id_str), uuid.UUID(project_id_str)
    )
    save_checkpoint(
        workdir_for(revision_id_str),
        "mode",
        {
            "kind": "produce",
            "project_id": project_id_str,
            "candidate_id": candidate_id_str,
            "run_id": run_id_str,
        },
    )
    await asyncio.to_thread(
        transition_revision,
        database_url(),
        uuid.UUID(revision_id_str),
        "scripting",
        detail="Reading the treatment and claim ledger",
        progress=0.03,
    )
    if run_id_str:
        from studio.director.db_work import update_run_state

        await asyncio.to_thread(
            update_run_state,
            database_url(),
            run_id=uuid.UUID(run_id_str),
            state="running",
            workflow_id=DBOS.workflow_id,
        )
    combine = _combine_payload(input_data, Path(creative_settings().media_dir))
    return _json({"input": input_data, "combine": combine})


@DBOS.step(name="creative.script.write", preemptible=True)
async def step_script_write(
    revision_id_str: str,
    start_json: str,
    run_id_str: str | None,
) -> str:
    from studio.production.creative.state import load_checkpoint

    workdir = workdir_for(revision_id_str)
    cached = load_checkpoint(workdir, "script")
    if cached is not None:
        await asyncio.to_thread(
            transition_revision,
            database_url(),
            uuid.UUID(revision_id_str),
            "voicing",
            detail="Recording the narration",
            progress=0.18,
        )
        return _json(cached)
    hooks.record_marker("produce.script", {"revision_id": revision_id_str})
    hooks.maybe_pause("produce.script")
    start = json.loads(start_json)
    input_data = start["input"]
    models_cfg = models_config()
    ledger = input_data["claims"]
    prompt = build_script_user_prompt(
        title=input_data["project_title"],
        goal=input_data["project_goal"],
        mental_object=input_data["mental_object"],
        treatment=input_data["treatment"],
        ledger_text=ledger_prompt(ledger),
    )
    usage: list[dict[str, Any]] = []
    screen, write_usage = await run_script_agent(prompt, ledger, models_cfg)
    usage.append(write_usage.model_dump())
    critique, crit_usage = await run_script_critique(screen, models_cfg)
    usage.append(crit_usage.model_dump())
    context_prompt = build_script_user_prompt(
        title=input_data["project_title"],
        goal=input_data["project_goal"],
        mental_object=input_data["mental_object"],
        treatment=input_data["treatment"],
        ledger_text=ledger_prompt(ledger),
    )
    rewritten, rew_usage = await run_script_rewrite(
        screen, critique, context_prompt, ledger, models_cfg
    )
    usage.append(rew_usage.model_dump())
    payload = {
        "screen": rewritten.model_dump(mode="json"),
        "critique": critique.model_dump(),
        "usages": usage,
    }
    save_checkpoint(workdir, "script", payload)
    await asyncio.to_thread(
        save_creative_artifact,
        database_url(),
        revision_id=uuid.UUID(revision_id_str),
        project_id=uuid.UUID(input_data["project_id"]),
        kind="script_draft",
        title="Script after one rewrite",
        content=payload,
    )
    await asyncio.to_thread(
        transition_revision,
        database_url(),
        uuid.UUID(revision_id_str),
        "voicing",
        detail="Recording the narration",
        progress=0.18,
    )
    return _json(payload)


@DBOS.step(name="creative.narrate.full", preemptible=True)
async def step_narrate_full(
    revision_id_str: str,
    start_json: str,
    script_out_json: str,
) -> str:
    workdir = workdir_for(revision_id_str)
    cached = load_checkpoint(workdir, "narration")
    if cached is not None:
        return _json(cached)
    hooks.record_marker("produce.narrate", {"revision_id": revision_id_str})
    hooks.maybe_pause("produce.narrate")
    start = json.loads(start_json)
    input_data = start["input"]
    script_out = json.loads(script_out_json)
    screen = ScreenScript.model_validate(script_out["screen"])
    voice = voice_from_script({"voice": input_data.get("revision", {}).get("voice", {})})
    script = script_from_screen(screen.model_dump(mode="json"), voice)
    models_cfg = models_config()
    client = make_client(models_cfg)
    try:
        result = await narrate(
            script,
            client,
            glossary=load_default_glossary(),
            out_dir=workdir / "narration",
        )
    finally:
        await close_client(client)
    if result.status == "fail":
        failures = [
            failure
            for segment in result.segments
            if segment.check.status == "fail"
            for failure in segment.check.failures
        ]
        reason = "Narration did not match the script: " + "; ".join(failures[:6])
        raise RuntimeError(reason[:900])
    payload = serialize_narration(result)
    save_checkpoint(workdir, "narration", payload)
    return _json(payload)


@DBOS.step(name="creative.time", preemptible=True)
async def step_time_produce(
    revision_id_str: str,
    start_json: str,
    script_out_json: str,
    narration_json: str,
) -> str:
    workdir = workdir_for(revision_id_str)
    cached = load_checkpoint(workdir, "timing")
    if cached is not None:
        await asyncio.to_thread(
            transition_revision,
            database_url(),
            uuid.UUID(revision_id_str),
            "animating",
            detail="Building the scene and reviewing preview frames",
            progress=0.34,
        )
        return _json(cached)
    hooks.record_marker("produce.time", {"revision_id": revision_id_str})
    hooks.maybe_pause("produce.time")
    start = json.loads(start_json)
    input_data = start["input"]
    screen = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
    voice = voice_from_script({"voice": input_data.get("revision", {}).get("voice", {})})
    script = script_from_screen(screen.model_dump(mode="json"), voice)
    glossary = load_default_glossary()
    narration = _narration_from_json(json.loads(narration_json), glossary)
    models_cfg = models_config()
    client = make_client(models_cfg)
    try:
        timing = await time_stage(
            script,
            narration,
            client=client,
            out_path=workdir / "narration-timed.wav",
        )
    finally:
        await close_client(client)
    if timing.caption_violations:
        raise RuntimeError(
            "Caption timing rules were not met: " + "; ".join(timing.caption_violations[:6])
        )
    seconds = timing.duration_ms / 1000.0
    if not 45.0 <= seconds <= 90.0:
        raise RuntimeError(
            f"The narration is {seconds:.1f} seconds; a script must measure 45 to 90 seconds."
        )
    payload = serialize_timing(
        timing,
        {
            "duration_ms": timing.duration_ms,
            "narration_path": str(timing.narration_path),
            "sample_rate": timing.sample_rate,
            "caption_violations": timing.caption_violations,
        },
    )
    save_checkpoint(workdir, "timing", payload)
    await asyncio.to_thread(
        transition_revision,
        database_url(),
        uuid.UUID(revision_id_str),
        "animating",
        detail="Building the scene and reviewing preview frames",
        progress=0.34,
    )
    return _json(payload)


def _narration_from_json(data: dict[str, Any], glossary) -> NarrationResult:
    from studio.production.creative.state import deserialize_narration

    return deserialize_narration(data, glossary)


@DBOS.step(name="creative.scene.existing_best", preemptible=True)
async def step_scene_existing_best(revision_id_str: str) -> str:
    workdir = workdir_for(revision_id_str)
    cached = load_checkpoint(workdir, "scene_best")
    return _json(cached) if cached is not None else "null"


@DBOS.step(name="creative.scene.initial", preemptible=True)
async def step_scene_initial(
    revision_id_str: str,
    start_json: str,
    timing_json: str,
    script_out_json: str,
) -> str:
    workdir = workdir_for(revision_id_str)
    cached = load_checkpoint(workdir, "scene_initial")
    if cached is not None:
        return _json(cached)
    hooks.record_marker("produce.scene_initial", {"revision_id": revision_id_str})
    hooks.maybe_pause("produce.scene_initial")
    start = json.loads(start_json)
    if start.get("combine"):
        code = str(start["combine"]["scene_code"])
        payload = {
            "code": code,
            "usage": {
                "step": "combine",
                "model": "visuals",
                "requests": 0,
                "input_tokens": 0,
                "output_tokens": 0,
            },
        }
        save_checkpoint(workdir, "scene_initial", payload)
        return _json(payload)
    input_data = start["input"]
    timing = json.loads(timing_json)
    screen = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
    context = scene_context_prompt(
        timing=timing,
        screen=screen,
        treatment=input_data["treatment"],
        mental_object=input_data["mental_object"],
        title=input_data["candidate_title"],
    )
    code, usage = await run_scene_initial(context, models_config())
    payload = {"code": code, "usage": usage.model_dump()}
    save_checkpoint(workdir, "scene_initial", payload)
    return _json(payload)


@DBOS.step(name="creative.scene.fix_error", preemptible=True)
async def step_scene_fix_error_step(
    revision_id_str: str,
    start_json: str,
    timing_json: str,
    script_out_json: str,
    scene_code: str,
    error_text: str,
    fix_index: int,
) -> str:
    workdir = workdir_for(revision_id_str)
    checkpoint_name = f"scene_fix_error_{fix_index}"
    cached = load_checkpoint(workdir, checkpoint_name)
    if cached is not None:
        return _json(cached)
    hooks.record_marker("produce.scene_fix_error", {"index": fix_index})
    hooks.maybe_pause("produce.scene_fix_error")
    start = json.loads(start_json)
    input_data = start["input"]
    timing = json.loads(timing_json)
    screen = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
    context = scene_context_prompt(
        timing=timing,
        screen=screen,
        treatment=input_data["treatment"],
        mental_object=input_data["mental_object"],
        title=input_data["candidate_title"],
    )
    code, usage = await run_scene_fix_error(
        scene_ts=scene_code,
        error_text=error_text,
        context_prompt=context,
        models_cfg=models_config(),
    )
    payload = {"code": code, "usage": usage.model_dump()}
    save_checkpoint(workdir, checkpoint_name, payload)
    return _json(payload)


@DBOS.step(name="creative.scene.fix_review", preemptible=True)
async def step_scene_fix_review_step(
    revision_id_str: str,
    start_json: str,
    timing_json: str,
    script_out_json: str,
    scene_code: str,
    findings_json: str,
    layout_json: str,
    round_index: int,
) -> str:
    workdir = workdir_for(revision_id_str)
    checkpoint_name = f"scene_fix_review_{round_index}"
    cached = load_checkpoint(workdir, checkpoint_name)
    if cached is not None:
        return _json(cached)
    hooks.record_marker("produce.scene_fix_review", {"round": round_index})
    hooks.maybe_pause("produce.scene_fix_review")
    start = json.loads(start_json)
    input_data = start["input"]
    timing = json.loads(timing_json)
    screen = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
    context = scene_context_prompt(
        timing=timing,
        screen=screen,
        treatment=input_data["treatment"],
        mental_object=input_data["mental_object"],
        title=input_data["candidate_title"],
    )
    code, usage = await run_scene_fix_review(
        scene_ts=scene_code,
        findings_json=findings_json,
        layout_problems_json=layout_json,
        context_prompt=context,
        models_cfg=models_config(),
    )
    payload = {"code": code, "usage": usage.model_dump()}
    save_checkpoint(workdir, checkpoint_name, payload)
    return _json(payload)


@DBOS.step(name="creative.scene.review", preemptible=True)
async def step_visual_review_step(
    revision_id_str: str,
    timing_json: str,
    script_out_json: str,
    preview_json: str,
) -> str:
    hooks.record_marker("produce.visual_review", {"revision_id": revision_id_str})
    hooks.maybe_pause("produce.visual_review")
    timing = json.loads(timing_json)
    screen = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
    preview = json.loads(preview_json)
    entries: list[dict[str, Any]] = []
    for frame in preview.get("preview_frames") or []:
        full_path = Path(frame["full_path"])
        filename = full_path.name
        at_ms = int(frame["at_ms"])
        from studio.production.creative.scene import spoken_line_at

        entries.append(
            {
                "filename": filename,
                "at_ms": at_ms,
                "full_path": str(full_path),
                "phone_path": str(full_path.parent / "phone" / filename),
                "spoken_line": spoken_line_at(timing, screen, at_ms),
                "scene_title": next(
                    (
                        str(scene["title"])
                        for scene in timing["scenes"]
                        if int(scene["start_ms"]) <= at_ms < int(scene["end_ms"])
                    ),
                    "",
                ),
            }
        )
    review, usage = await run_visual_review(entries, models_config())
    return _json({"review": review.model_dump(), "usage": usage.model_dump()})


@DBOS.step(name="creative.scene.save_best", preemptible=True)
async def step_scene_save_best(
    revision_id_str: str,
    start_json: str,
    best_json: str,
) -> str:
    workdir = workdir_for(revision_id_str)
    hooks.record_marker("produce.save_scene", {"revision_id": revision_id_str})
    hooks.maybe_pause("produce.save_scene")
    best = json.loads(best_json)
    save_checkpoint(workdir, "scene_best", best)
    input_data = json.loads(start_json)["input"]
    await asyncio.to_thread(
        save_scene_source_artifact,
        database_url(),
        revision_id=uuid.UUID(revision_id_str),
        project_id=uuid.UUID(input_data["project_id"]),
        scene_ts=str(best["code"]),
        extra={
            "findings": best.get("findings") or [],
            "attempts": best.get("attempts") or [],
            "visual_review_rounds": best.get("visual_rounds", 0),
        },
    )
    await asyncio.to_thread(
        transition_revision,
        database_url(),
        uuid.UUID(revision_id_str),
        "rendering",
        detail="Rendering the final video",
        progress=0.55,
    )
    return _json(best)


_SEVERITY_WEIGHT = {"high": 5.0, "medium": 2.0, "low": 0.5}


def _unique_layout_problems(problems: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for problem in problems:
        message = str(problem.get("message", ""))
        head = message.split("{")[0].strip()
        key = (
            str(problem.get("code", "")),
            str(problem.get("item", "")),
            head,
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(problem)
    return unique


def _visual_score(findings: list[dict[str, Any]], layout_problems: list[dict[str, Any]]) -> float:
    score = sum(_SEVERITY_WEIGHT.get(str(item.get("severity")), 1.0) for item in findings)
    score += 2.0 * len(_unique_layout_problems(layout_problems))
    return score


def _render_error_text(data: dict[str, Any]) -> str:
    error = data.get("error") or {}
    code = error.get("code") or "render_failed"
    scene_line = error.get("scene_line") or ""
    message = str(error.get("message") or data.get("state") or "render failed")
    prefix = f"{code} ({scene_line})" if scene_line else str(code)
    return f"{prefix}: {message}"


def _at_clock(ms: int) -> str:
    return f"{ms // 60000}:{(ms // 1000) % 60:02d}"


def _visual_warning_check(findings: list[dict[str, Any]]) -> dict[str, Any]:
    if not findings:
        return {
            "code": "visual_review",
            "label": "Visual review warnings",
            "status": "pass",
            "detail": "No remaining visual review findings.",
        }
    parts = [
        f"At {_at_clock(int(item['at_ms']))}: {item['problem']} (change: {item['concrete_change']})"
        for item in findings[:10]
    ]
    if len(findings) > 10:
        parts.append(f"and {len(findings) - 10} more")
    return {
        "code": "visual_review",
        "label": "Visual review warnings",
        "status": "warn",
        "detail": f"{len(findings)} remaining finding(s): " + "; ".join(parts),
    }


async def _drive_produce(
    project_id_str: str,
    candidate_id_str: str,
    revision_id_str: str,
    run_id_str: str | None,
) -> dict[str, Any]:
    start_json = await step_start_produce(
        project_id_str, candidate_id_str, revision_id_str, run_id_str
    )
    start_data = json.loads(start_json)
    if start_data.get("combine") is not None:
        combine = start_data["combine"]
        screen_json = _json(combine["screen_json"])
        timing_json = _json(combine["timing_json"])
        narration_json = _json(combine["narration_json"])
        script_out_json = _json({"screen": combine["screen_json"], "usages": []})
        await asyncio.to_thread(
            transition_revision,
            database_url(),
            uuid.UUID(revision_id_str),
            "voicing",
            detail="Using the other revision's script and narration audio",
            progress=0.18,
        )
        await asyncio.to_thread(
            transition_revision,
            database_url(),
            uuid.UUID(revision_id_str),
            "animating",
            detail="Using the other revision's visuals",
            progress=0.34,
        )
    else:
        script_out_json = await step_script_write(revision_id_str, start_json, run_id_str)
        narration_json = await step_narrate_full(revision_id_str, start_json, script_out_json)
        timing_json = await step_time_produce(
            revision_id_str, start_json, script_out_json, narration_json
        )
    timing = json.loads(timing_json)
    screen_json = _json(json.loads(script_out_json)["screen"])
    scene_usages: list[dict[str, Any]] = []
    pictures_started = time.monotonic()
    cached_best = json.loads(await step_scene_existing_best(revision_id_str))
    if cached_best is not None:
        best = cached_best
    else:
        initial = json.loads(
            await step_scene_initial(revision_id_str, start_json, timing_json, script_out_json)
        )
        scene_usages.append(initial["usage"])
        code = str(initial["code"])
        compile_fixes = 0
        visual_rounds = 0
        best: dict[str, Any] | None = None
        best_score = float("inf")
        attempts: list[dict[str, Any]] = []
        while True:
            preview_json = await step_render_preview(
                revision_id_str,
                timing_json,
                screen_json,
                code,
                "produce.preview",
            )
            preview = json.loads(preview_json)
            if preview["state"] != "done":
                error_text = _render_error_text(preview)
                if compile_fixes >= MAX_SCENE_FIX_ROUNDS:
                    raise RuntimeError(
                        f"The scene still fails after {MAX_SCENE_FIX_ROUNDS} error-fix "
                        f"rounds: {error_text}"
                    )
                compile_fixes += 1
                fixed = json.loads(
                    await step_scene_fix_error_step(
                        revision_id_str,
                        start_json,
                        timing_json,
                        script_out_json,
                        code,
                        error_text,
                        compile_fixes,
                    )
                )
                scene_usages.append(fixed["usage"])
                code = str(fixed["code"])
                continue

            visual_rounds += 1
            review_out = json.loads(
                await step_visual_review_step(
                    revision_id_str, timing_json, script_out_json, preview_json
                )
            )
            scene_usages.append(review_out["usage"])
            findings = list(review_out["review"].get("findings") or [])
            layout_problems = list(preview.get("layout_problems") or [])
            unique_layout = _unique_layout_problems(layout_problems)
            score = _visual_score(findings, layout_problems)
            attempt = {
                "round": visual_rounds,
                "score": score,
                "finding_count": len(findings),
                "layout_problem_count": len(layout_problems),
            }
            attempts.append(attempt)
            if best is None or score < best_score:
                best = {
                    "code": code,
                    "findings": findings,
                    "summary": str(review_out["review"].get("summary") or ""),
                    "score": score,
                    "visual_rounds": visual_rounds,
                    "layout_problems": layout_problems,
                    "preview_out_dir": preview["out_dir"],
                    "preview_frames": preview.get("preview_frames") or [],
                }
                best_score = score
            if not findings and not unique_layout:
                break
            if visual_rounds >= MAX_VISUAL_ROUNDS:
                break
            if time.monotonic() - pictures_started >= 720.0:
                break  # 12 minute picture budget: take the best attempt so far
            fixed_review = json.loads(
                await step_scene_fix_review_step(
                    revision_id_str,
                    start_json,
                    timing_json,
                    script_out_json,
                    code,
                    _json(findings),
                    _json(unique_layout),
                    visual_rounds,
                )
            )
            scene_usages.append(fixed_review["usage"])
            code = str(fixed_review["code"])
        assert best is not None
        best["attempts"] = attempts
    best_json = await step_scene_save_best(revision_id_str, start_json, _json(best))
    best = json.loads(best_json)
    best_code = str(best["code"])
    final_json = await step_render_final(
        revision_id_str,
        timing_json,
        screen_json,
        best_code,
        "final_render",
        "produce.final_render",
    )
    final_data = json.loads(final_json)
    if final_data["state"] != "done":
        raise RuntimeError("Final render failed: " + _render_error_text(final_data))
    sanity_json = await step_final_sanity(
        revision_id_str,
        int(timing["duration_ms"]),
        final_json,
        "produce.final_sanity",
    )
    sanity = json.loads(sanity_json)
    findings = list(best.get("findings") or [])
    extra_checks = [_visual_warning_check(findings), sanity["check"]]
    checks_json = await step_checks(
        revision_id_str,
        _json(start_data["input"]),
        screen_json,
        narration_json,
        timing_json,
        final_json,
        _json(extra_checks),
        "produce.checks",
    )
    checks_data = json.loads(checks_json)
    if checks_data.get("failed"):
        rows = [CheckRow(**row) for row in checks_data["checks"]]
        await asyncio.to_thread(
            save_failed_checks, database_url(), uuid.UUID(revision_id_str), rows
        )
        from studio.production.creative.state import plain_failure_reason as reason_for

        raise RuntimeError(reason_for(rows))
    script_data = json.loads(script_out_json)
    manifest_extra = {
        "usages": list(script_data.get("usages") or []) + scene_usages,
        "critique": script_data.get("critique"),
        "attempts": best.get("attempts") or [],
    }
    stored_json = await step_store_revision(
        revision_id_str,
        _json(start_data["input"]),
        screen_json,
        narration_json,
        timing_json,
        final_json,
        checks_json,
        best_code,
        _json(findings),
        _json(manifest_extra),
        _json(sanity.get("frame_paths") or []),
        "produce.store",
    )
    await step_pick_first(project_id_str, revision_id_str, "produce.pick")
    return json.loads(stored_json)


@DBOS.workflow()
async def start_produce(
    project_id_str: str,
    candidate_id_str: str,
    revision_id_str: str,
    run_id_str: str | None = None,
    outbox_id_str: str | None = None,
) -> str:
    """One durable production workflow for one candidate revision."""

    hooks.record_marker("workflow.start_produce", {"revision_id": revision_id_str})
    try:
        result = await _drive_produce(project_id_str, candidate_id_str, revision_id_str, run_id_str)
        await step_finish_run(outbox_id_str, run_id_str)
        return _json({"status": "ready", "revision_id": revision_id_str, **result})
    except Exception as exc:  # noqa: BLE001 - plain failure never hides partial work
        reason = _error_text(exc)
        await step_mark_failed(revision_id_str, reason, "Failed to finish the video")
        try:
            await step_pick_first(project_id_str, revision_id_str)
        except Exception:
            pass
        await step_abandon_run(outbox_id_str, run_id_str)
        return _json({"status": "failed", "revision_id": revision_id_str, "error": reason})
