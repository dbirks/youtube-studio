# ruff: noqa: E501
"""Durable produce workflow: one revision from script to stored ready video.

Order: start, script write, narrate, timing, scene, save best scene, final
render, final sanity, checks, store revision, pick first. A "combine" start
reuses the other revision's script, narration and scene instead. Every
model/render step is a DBOS step with an idempotent checkpoint, so SIGKILL
restarts and retry_revision continue from saved work.

The scene is built in one durable step, ``creative.scene.build``
(``_build_scene_method``): four independent plan/critic/rewrite/code lines
run at once, and two good lines end the method (at most 90 s more of grace);
compile errors go back to their line at most ``SCENE_COMPILE_FIX_ATTEMPTS``
times. Each candidate is compiled and preview-rendered into a contact sheet
judged per sentence by a vision model; the best is picked, then at most one
correction is made and judged against the old sheet (a worse correction is
dropped, ``SCENE_EDIT_ROUNDS``). A measured finding that an object is cut off
at the picture edge feeds this correction like the other findings, so the
chosen version is corrected before the final render; what remains on the final
render becomes a warning on the revision, never a rejection (ADR 0019,
ADR 0007).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from pathlib import Path
from typing import Any

from dbos import DBOS
from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent, BinaryContent, ModelRetry, UnexpectedModelBehavior
from sqlalchemy import text

from studio.director.config import (
    build_chat_model,
    build_model_settings,
    structured_output,
)
from studio.director.db import get_sync_engine
from studio.director.policy import plain_style
from studio.production.creative import common_steps, hooks
from studio.production.creative.common_steps import (
    close_client,
    database_url,
    make_client,
    models_config,
    run_glossary,
    step_abandon_run,
    step_checks,
    step_final_sanity,
    step_finish_run,
    step_mark_failed,
    step_pick_first,
    step_render_final,
    step_store_revision,
    workdir_for,
)
from studio.production.creative.config import (
    MODEL_RETRIES,
    creative_settings,
    preview_deadline_s,
    render_poll_interval_s,
    renderer_spool,
    script_model_name,
    vision_model_name,
)
from studio.production.creative.db import (
    note_progress,
    save_creative_artifact,
    save_failed_checks,
    save_scene_source_artifact,
    set_revision_guidance_version,
    transition_revision,
)
from studio.production.creative.reword import UnclearSentence, reword_once
from studio.production.creative.scene import (
    SCENE_COMPILE_FIX_ATTEMPTS,
    SceneJudge,
    compose_sheet,
    during_problems,
    empty_speech_moments,
    first_good_lines,
    layout_fact_lines,
    measure_width_fill,
    measured_size_lines,
    pick_corrected,
    pick_preferred_scene,
    sentence_frames,
    sheet_frames,
    speech_prompt,
    word_facts_of,
)
from studio.production.creative.scene_agents import (
    run_plan_critic,
    run_plan_initial,
    run_plan_rewrite,
    run_scene_code_from_plan,
    run_scene_compile_fix,
    run_scene_during_fix,
    run_scene_edit,
    scene_candidate_angles,
)
from studio.production.creative.schemas import ScreenScript, Usage
from studio.production.creative.screen_words import (
    run_language_check,
    run_screen_words_check,
    screen_number_facts,
    spoken_words_not_shown,
)
from studio.production.creative.scripting import (
    apply_candidate_titles,
    divide_project,
    load_candidate_index,
    load_division,
    load_guidance,
    load_owner_words,
    load_project_angles,
    load_sibling_videos,
    marks_comparison,
    save_division,
    write_script,
)
from studio.production.creative.state import (
    load_checkpoint,
    save_checkpoint,
    script_from_screen,
    serialize_narration,
    serialize_timing,
    voice_from_script,
)
from studio.production.creative.static_stretch import preview_static_facts
from studio.production.creative.vision_agents import run_scene_judge
from studio.production.media import narrate
from studio.production.media.narration import NarrationResult, renarrate_reworded
from studio.production.media.render import RenderJob
from studio.production.media.script import CheckRow
from studio.production.media.timing import caption_timing_warning
from studio.production.media.timing import time as time_stage

logger = logging.getLogger(__name__)

#: Plain-words progress of the scene method's phases: between the animating
#: entry (0.34 for a first production, 0.36 for a revision) and the rendering
#: step that follows the method (0.55).
_SCENE_PROGRESS_LINES = 0.40
_SCENE_PROGRESS_JUDGE = 0.45
_SCENE_PROGRESS_REMARKS = 0.47
_SCENE_PROGRESS_CORRECTION = 0.50

#: Marker sequence for the phase notes, so offline tests capture them in order.
#: Only the event loop touches it; the increment is synchronous.
_scene_phase_seq = 0


async def _note_scene_phase(
    revision_id_str: str,
    attempt: str,
    phase_key: str,
    detail: str,
    progress: float,
) -> None:
    """Say in plain words which phase of the scene method is running.

    The owner watches the revision's detail while the method works for many
    minutes; without this it stays on one line and looks stuck. The update is
    idempotent and cheap (one database write per run and phase, no model call):
    ``attempt`` keys the effects of this run of the method, so a restart sets
    the current phase again and a retry is not silenced by the effects of the
    run before it. The hook marker lets offline tests capture the order of the
    phases and is a no-op in production. A failing note is logged, never
    raised: the detail never breaks the step.
    """
    global _scene_phase_seq
    _scene_phase_seq += 1
    seq = _scene_phase_seq
    try:
        hooks.record_marker(
            f"scene_phase_{seq:03d}_{attempt[:6]}_{phase_key}",
            {
                "revision_id": revision_id_str,
                "phase": phase_key,
                "detail": detail,
                "progress": progress,
            },
        )
    except Exception as exc:  # noqa: BLE001 - the marker is a test aid only
        logger.warning("scene phase marker failed (%s): %s", phase_key, exc)
    try:
        await asyncio.to_thread(
            note_progress,
            database_url(),
            effect_key=f"scene-phase:{revision_id_str}:{attempt}:{phase_key}",
            revision_id=uuid.UUID(revision_id_str),
            progress=progress,
            detail=detail,
        )
    except Exception as exc:  # noqa: BLE001 - the detail never breaks the step
        logger.warning("scene phase note failed (%s): %s", phase_key, exc)


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False)


def _error_text(exc: BaseException) -> str:
    message = str(exc).strip() or "the stage failed"
    return plain_style(message, max_len=500)


def _render_error_text(data: dict[str, Any]) -> str:
    error = data.get("error") or {}
    code = error.get("code") or "render_failed"
    scene_line = error.get("scene_line") or ""
    message = str(error.get("message") or data.get("state") or "render failed")
    prefix = f"{code} ({scene_line})" if scene_line else str(code)
    return f"{prefix}: {message}"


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
                text("SELECT cues, scenes, duration_ms, title FROM revision WHERE id = :rid"),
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
    # The combined video speaks the script source's words, so it takes that video's title.
    script_title = str(row["title"] or screen.get("title") or "")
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
        "title": script_title,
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
    if combine is not None and combine.get("title"):
        input_data["candidate_title"] = str(combine["title"])
    # The owner's accepted guidance is read once per run and stored in this
    # step's output, so a restart after a new version was accepted keeps the
    # text this video was made with; the version id lands on the revision.
    guidance = await asyncio.to_thread(load_guidance, database_url(), uuid.UUID(project_id_str))
    await asyncio.to_thread(
        set_revision_guidance_version,
        database_url(),
        uuid.UUID(revision_id_str),
        guidance.get("version_id"),
    )
    return _json({"input": input_data, "combine": combine, "guidance": guidance})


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
    owner_words = await asyncio.to_thread(
        load_owner_words,
        database_url(),
        uuid.UUID(input_data["project_id"]),
        str(input_data.get("project_goal", "")),
    )
    candidate_id = input_data.get("candidate_id")
    project_id = uuid.UUID(input_data["project_id"])
    sibling_videos = (
        await asyncio.to_thread(
            load_sibling_videos,
            database_url(),
            project_id,
            uuid.UUID(str(candidate_id)),
        )
        if candidate_id
        else []
    )
    # One video is one idea (11:52): divide the project once, store it, and
    # give this video its idea and only its facts. A video made alone or later
    # reads the stored division or makes one for itself.
    angles = await asyncio.to_thread(load_project_angles, database_url(), project_id)
    division = await asyncio.to_thread(load_division, database_url(), project_id)
    if division is None and len(angles) > 1:
        fact_pairs = [(claim_id, str(claim.get("text", ""))) for claim_id, claim in ledger.items()]
        plan, _divide_usage = await divide_project(
            owner_words=owner_words,
            facts=fact_pairs,
            angles=angles,
            models_cfg=models_cfg,
            model_name=script_model_name(models_cfg),
        )
        division = await asyncio.to_thread(
            save_division, database_url(), project_id, plan.model_dump()
        )
    # The division's titles are stored where the app reads a candidate's title.
    if division:
        await asyncio.to_thread(apply_candidate_titles, database_url(), project_id, division)
    idea: str | None = None
    fact_ids: list[str] | None = None
    other_ideas: list[str] | None = None
    other_fact_ids: list[str] | None = None
    comparison = False
    if candidate_id and division:
        index = await asyncio.to_thread(
            load_candidate_index,
            database_url(),
            project_id,
            uuid.UUID(str(candidate_id)),
        )
        items = (division or {}).get("items") or []
        if index is not None and index < len(items):
            item = items[index]
            idea = item.get("idea")
            fact_ids = item.get("claim_ids") or None
            # 13:42 point 3: "told elsewhere" are the IDEAS OF THE OTHER ITEMS
            # OF THE DIVISION (not the old angles), and the writer's "also
            # true" block leaves out the facts of the other videos.
            other_ideas = [
                other["idea"] for i, other in enumerate(items) if i != index and other.get("idea")
            ]
            other_fact_ids = [
                cid
                for i, other in enumerate(items)
                if i != index
                for cid in (other.get("claim_ids") or [])
            ] or None
            # 14:15 point 3: when the division maps a comparison question to
            # this video, the writer's note says how to tell the comparison.
            comparison = marks_comparison((division or {}).get("questions") or [], index)
    written = await write_script(
        title=input_data["project_title"],
        goal=input_data["project_goal"],
        mental_object=input_data["mental_object"],
        treatment=input_data["treatment"],
        ledger=ledger,
        models_cfg=models_cfg,
        owner_words=owner_words,
        sibling_videos=None if idea else sibling_videos,
        idea=idea,
        fact_ids=fact_ids,
        other_ideas=other_ideas,
        other_fact_ids=other_fact_ids,
        comparison=comparison,
        guidance=str((start.get("guidance") or {}).get("teaching") or ""),
    )
    usage: list[dict[str, Any]] = written["usages"]
    payload = {
        "screen": written["screen"],
        "critique": written["critique"],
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
    reworded: list[dict[str, str]] = []
    reword: dict[str, Any] | None = None
    try:
        result = await narrate(
            script,
            client,
            glossary=run_glossary(start),
            out_dir=workdir / "narration",
        )
        if result.status == "fail":
            # A sentence the voice cannot say clearly is reworded once (not
            # the end of the video): the rewording call is checkpointed, so a
            # restarted step never rewords twice.
            reword = await reword_once(
                workdir,
                screen=screen,
                sentences=_unclear_sentences(result),
                models_cfg=models_cfg,
                model_name=script_model_name(models_cfg),
            )
            if reword.get("screen") is not None:
                reworded = list(reword.get("changes") or [])
                reworded_screen = ScreenScript.model_validate(reword["screen"])
                result = await renarrate_reworded(
                    script_from_screen(reworded_screen.model_dump(mode="json"), voice),
                    result,
                    client,
                    glossary=run_glossary(start),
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
        if reworded:
            reason += " after one rewording"
        raise RuntimeError(reason[:900])
    payload = serialize_narration(result)
    payload["reworded"] = reworded
    script_payload = dict(script_out)
    if reworded and reword is not None:
        script_payload = {
            **script_payload,
            "screen": reword["screen"],
            "usages": [*list(script_payload.get("usages") or []), *(reword.get("usages") or [])],
            "reworded": reworded,
            "reword_warnings": list(reword.get("warnings") or []),
        }
    payload["script_out"] = script_payload
    save_checkpoint(workdir, "narration", payload)
    return _json(payload)


def _unclear_sentences(result: NarrationResult) -> list[UnclearSentence]:
    """The segments still failing after retakes: what was said, what was heard."""
    return [
        UnclearSentence(id=segment.id, written=segment.written, heard=segment.check.heard)
        for segment in result.segments
        if segment.check.status == "fail"
    ]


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
    glossary = run_glossary(start)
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
    # A short caption is style, not integrity (ADR 0007): the violations stay
    # in the timing payload and surface as the "caption_timing" warning check
    # instead of failing the video.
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


def _screen_json(script_out_json: str) -> str:
    return _json(json.loads(script_out_json)["screen"])


def _owner_prefix(speech: str, owner_block: str) -> str:
    """The revision's owner remark block sits on top of the speech (ADR 0020)."""
    return f"{owner_block}\n\n{speech}" if owner_block else speech


async def _scene_plan(
    workdir: Path,
    line_key: str,
    start_json: str,
    timing_json: str,
    script_out_json: str,
    owner_block: str = "",
) -> dict[str, Any]:
    name = f"scene_line_{line_key}_plan"
    cached = load_checkpoint(workdir, name)
    if cached is not None:
        return cached
    hooks.record_marker("produce.scene_plan", {"line": line_key})
    hooks.maybe_pause("produce.scene_plan")
    start = json.loads(start_json)
    input_data = start["input"]
    timing = json.loads(timing_json)
    screen = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
    angles = scene_candidate_angles(input_data["treatment"], 4)
    index = int(line_key[4:]) - 1
    angle = angles[index % len(angles)]
    plan, usage = await run_plan_initial(
        speech=_owner_prefix(speech_prompt(timing, screen), owner_block),
        angle=angle,
        models_cfg=models_config(),
        guidance=str((start.get("guidance") or {}).get("visual") or ""),
    )
    payload = {
        "line": line_key,
        "key": str(index),
        "angle": angle,
        "plan": plan,
        "usage": usage.model_dump(),
    }
    save_checkpoint(workdir, name, payload)
    return payload


async def _scene_critic(workdir: Path, line_key: str, initial_plan: str) -> dict[str, Any]:
    name = f"scene_line_{line_key}_critic"
    cached = load_checkpoint(workdir, name)
    if cached is not None:
        return cached
    hooks.record_marker("produce.scene_critic", {"line": line_key})
    hooks.maybe_pause("produce.scene_critic")
    critic, usage = await run_plan_critic(plan=initial_plan, models_cfg=models_config())
    payload = {"line": line_key, "critic": critic, "usage": usage.model_dump()}
    save_checkpoint(workdir, name, payload)
    return payload


async def _scene_rewrite(
    workdir: Path,
    line_key: str,
    start_json: str,
    timing_json: str,
    script_out_json: str,
    initial_plan: str,
    critic: str,
    owner_block: str = "",
) -> dict[str, Any]:
    name = f"scene_line_{line_key}_rewrite"
    cached = load_checkpoint(workdir, name)
    if cached is not None:
        return cached
    hooks.record_marker("produce.scene_rewrite", {"line": line_key})
    hooks.maybe_pause("produce.scene_rewrite")
    timing = json.loads(timing_json)
    screen = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
    meta = load_checkpoint(workdir, f"scene_line_{line_key}_plan") or {}
    angle = str(meta.get("angle") or f"angle {line_key}")
    guidance = str((json.loads(start_json).get("guidance") or {}).get("visual") or "")
    plan, usage = await run_plan_rewrite(
        speech=_owner_prefix(speech_prompt(timing, screen), owner_block),
        angle=angle,
        initial_plan=initial_plan,
        critic=critic,
        models_cfg=models_config(),
        guidance=guidance,
    )
    payload = {"line": line_key, "plan": plan, "usage": usage.model_dump()}
    save_checkpoint(workdir, name, payload)
    return payload


async def _scene_code(
    workdir: Path,
    line_key: str,
    start_json: str,
    timing_json: str,
    script_out_json: str,
    plan: str,
    owner_block: str = "",
    remark_frames: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    name = f"scene_line_{line_key}_code"
    cached = load_checkpoint(workdir, name)
    if cached is not None:
        return cached
    hooks.record_marker("produce.scene_code", {"line": line_key})
    hooks.maybe_pause("produce.scene_code")
    timing = json.loads(timing_json)
    screen = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
    meta = load_checkpoint(workdir, f"scene_line_{line_key}_plan") or {}
    angle = str(meta.get("angle") or f"angle {line_key}")
    guidance = str((json.loads(start_json).get("guidance") or {}).get("visual") or "")
    frame_lines = [
        f"- {Path(str(frame['path'])).name}: old video at {int(frame['at_ms'])} ms"
        + (f", sentence {frame['line_id']}" if frame.get("line_id") else "")
        for frame in remark_frames or []
    ]
    speech = speech_prompt(timing, screen)
    if frame_lines:
        speech += (
            "\n\nFrames of the old video at the sentences the owner named (the judge sees "
            "the pictures; these are the times and files of the old scene the remark is "
            "about):\n" + "\n".join(frame_lines)
        )
    code, usage = await run_scene_code_from_plan(
        speech=_owner_prefix(speech, owner_block),
        angle=angle,
        plan=plan,
        models_cfg=models_config(),
        guidance=guidance,
    )
    payload = {
        "line": line_key,
        "angle": angle,
        "plan": plan,
        "code": code,
        "usage": usage.model_dump(),
    }
    save_checkpoint(workdir, name, payload)
    return payload


async def _scene_during_fix(
    workdir: Path,
    name: str,
    timing_json: str,
    script_out_json: str,
    code: str,
    missing: list[str],
    plan: str,
) -> dict[str, Any]:
    cached = load_checkpoint(workdir, name)
    if cached is not None:
        return cached
    hooks.record_marker("produce.scene_during_fix", {"name": name})
    hooks.maybe_pause("produce.scene_during_fix")
    timing = json.loads(timing_json)
    screen = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
    code, usage = await run_scene_during_fix(
        scene_ts=code,
        missing=missing,
        plan=plan,
        speech=speech_prompt(timing, screen),
        models_cfg=models_config(),
    )
    payload = {"code": code, "usage": usage.model_dump()}
    save_checkpoint(workdir, name, payload)
    return payload


async def _scene_compile_fix(
    workdir: Path, name: str, timing_json: str, script_out_json: str, code: str, error_text: str
) -> dict[str, Any]:
    cached = load_checkpoint(workdir, name)
    if cached is not None:
        return cached
    hooks.record_marker("produce.scene_compile_fix", {"name": name})
    hooks.maybe_pause("produce.scene_compile_fix")
    timing = json.loads(timing_json)
    screen = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
    code, usage = await run_scene_compile_fix(
        scene_ts=code,
        error_text=error_text,
        speech=speech_prompt(timing, screen),
        models_cfg=models_config(),
    )
    payload = {"code": code, "usage": usage.model_dump()}
    save_checkpoint(workdir, name, payload)
    return payload


async def _scene_screen_words(
    workdir: Path, name: str, report: dict[str, Any], sentences: list[dict[str, Any]]
) -> dict[str, Any]:
    cached = load_checkpoint(workdir, name)
    if cached is not None:
        return cached
    hooks.record_marker("produce.screen_words", {"name": name})
    hooks.maybe_pause("produce.screen_words")
    try:
        cfg = models_config()
        (lines, usages), (broken, language_usages) = await asyncio.gather(
            run_screen_words_check(report, sentences, models_cfg=cfg, model=script_model_name(cfg)),
            run_language_check(report, models_cfg=cfg, model=script_model_name(cfg)),
        )
        payload = {
            "lines": lines + broken,
            "usages": [usage.model_dump() for usage in usages + language_usages],
        }
    except Exception as exc:  # noqa: BLE001
        print(f"[screen words] check failed for {name}: {str(exc)[:200]}", flush=True)
        payload = {"lines": [], "usages": []}
    save_checkpoint(workdir, name, payload)
    return payload


async def _scene_preview(
    workdir: Path, name: str, timing_json: str, script_out_json: str, code: str
) -> dict[str, Any]:
    cached = load_checkpoint(workdir, name)
    if cached is not None:
        return cached
    hooks.record_marker("produce.preview", {"name": name})
    hooks.maybe_pause("produce.preview")
    timing = json.loads(timing_json)
    screen = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
    job = job_from_timing(timing, screen)
    # Through the common_steps entry so the director's render gate (slot,
    # "Waiting for the renderer" watcher) wraps this call too.
    outcome = await common_steps.render(
        job,
        "preview",
        scene_code=code,
        narration_path=timing["narration_path"],
        spool=renderer_spool(),
        deadline_s=preview_deadline_s(),
        poll_interval_s=render_poll_interval_s(),
    )
    result = outcome.result
    frames: list[dict[str, Any]] = []
    for rel, at_ms in zip(result.outputs.get("frames") or [], job.frames_ms or [], strict=False):
        frames.append(
            {"rel": str(rel), "at_ms": int(at_ms), "full_path": str(outcome.out_dir / str(rel))}
        )
    data = {
        "state": result.state,
        "error": result.error,
        "layout_problems": result.layout_problems,
        "layout_summary": result.layout_summary,
        "out_dir": str(outcome.out_dir),
        "preview_frames": frames,
    }
    report_path = outcome.out_dir / "report.json"
    data["report"] = json.loads(report_path.read_text()) if report_path.is_file() else {}
    save_checkpoint(workdir, name, data)
    return data


def job_from_timing(timing: dict[str, Any], screen: ScreenScript) -> RenderJob:
    from studio.production.creative.scene import build_render_job

    return build_render_job(timing, screen, mode="preview")


async def _scene_judge(workdir: Path, name: str, sheets: list[dict[str, Any]]) -> dict[str, Any]:
    cached = load_checkpoint(workdir, name)
    if cached is not None:
        return cached
    hooks.record_marker("produce.scene_judge", {"name": name})
    hooks.maybe_pause("produce.scene_judge")
    judgement, usage = await run_scene_judge(sheets, models_config())
    payload = {"judgement": judgement.model_dump(), "usage": usage.model_dump()}
    save_checkpoint(workdir, name, payload)
    return payload


async def _scene_edit(
    workdir: Path,
    name: str,
    timing_json: str,
    script_out_json: str,
    scene_code: str,
    plan: str,
    misses: list[dict[str, Any]],
    word_facts: list[str],
    silence_facts: list[str],
    during: list[str],
    layout: list[str],
    size: list[str],
    static_facts: list[str] | None = None,
) -> dict[str, Any]:
    cached = load_checkpoint(workdir, name)
    if cached is not None:
        return cached
    hooks.record_marker("produce.scene_edit", {"name": name})
    hooks.maybe_pause("produce.scene_edit")
    timing = json.loads(timing_json)
    screen = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
    code, usage = await run_scene_edit(
        scene_ts=scene_code,
        plan=plan,
        misses=misses,
        word_facts=word_facts,
        silence_facts=silence_facts,
        during_problems=during,
        sentences=sentence_frames(timing, screen),
        layout_facts=layout,
        size_facts=size,
        static_facts=static_facts,
        speech=speech_prompt(timing, screen),
        models_cfg=models_config(),
    )
    payload = {"code": code, "usage": usage.model_dump()}
    save_checkpoint(workdir, name, payload)
    return payload


async def _preview_and_sheet(
    *,
    revision_id_str: str,
    workdir: Path,
    timing_json: str,
    script_out_json: str,
    screen_json: str,
    key: str,
    code: str,
    sheet_dir: Path,
) -> dict[str, Any]:
    preview = await _scene_preview(workdir, key, timing_json, script_out_json, code)
    if preview.get("state") != "done":
        return {"valid": False, "preview": preview}
    timing = json.loads(timing_json)
    screen = ScreenScript.model_validate(json.loads(screen_json))
    frames_meta = sheet_frames(timing, screen)
    by_at = {
        int(frame["at_ms"]): Path(str(frame["full_path"]))
        for frame in preview.get("preview_frames") or []
    }
    entries: list[dict[str, Any]] = []
    for item in frames_meta:
        at_ms = int(item["at_ms"])
        path = by_at.get(at_ms)
        if path is None and by_at:
            nearest = min(by_at, key=lambda value: abs(value - at_ms))
            path = by_at[nearest]
        if path is None:
            continue
        entries.append({**item, "path": str(path)})
    if not entries:
        raise RuntimeError(f"preview for {key} returned no sentence frames")
    sheet_path = sheet_dir / f"{key}.png"
    await asyncio.to_thread(compose_sheet, entries, sheet_path)
    measured = await asyncio.to_thread(measure_width_fill, entries)
    report = preview.get("report") or {}
    return {
        "valid": True,
        "preview": preview,
        "report": report,
        "sheet_path": str(sheet_path),
        "sentences": sentence_frames(timing, screen),
        "sheet_entries": entries,
        "measured": measured,
        "silence_facts": empty_speech_moments(entries, measured, timing),
        "layout_facts": layout_fact_lines(preview),
        "size_facts": measured_size_lines(measured),
    }


async def _compile_candidate_preview(
    *,
    revision_id_str: str,
    workdir: Path,
    timing_json: str,
    script_out_json: str,
    candidate_key: str,
    code: str,
    plan: str,
    sheet_dir: Path,
    usages: list[dict[str, Any]],
    claim_texts: list[str],
) -> dict[str, Any]:
    """Compile/preview a scene; compile and during repairs are bounded, never stops."""
    screen_json = _screen_json(script_out_json)
    screen = ScreenScript.model_validate(json.loads(screen_json))
    timing = json.loads(timing_json)
    fixes = 0
    during_fixes = 0
    during_report = during_problems(code, plan)
    while during_report and during_fixes < 2:
        during_fixes += 1
        fixed = await _scene_during_fix(
            workdir,
            f"scene_during_fix_{candidate_key}_{during_fixes}",
            timing_json,
            script_out_json,
            code,
            during_report,
            plan,
        )
        usages.append(fixed["usage"])
        code = str(fixed["code"])
        during_report = during_problems(code, plan)
    screen_json = _screen_json(script_out_json)
    fixes = 0
    while True:
        outcome = await _preview_and_sheet(
            revision_id_str=revision_id_str,
            workdir=workdir,
            timing_json=timing_json,
            script_out_json=script_out_json,
            screen_json=screen_json,
            key=f"{candidate_key}_try{fixes}",
            code=code,
            sheet_dir=sheet_dir,
        )
        if outcome["valid"]:
            sentences = sentence_frames(timing, screen)
            words_out = await _scene_screen_words(
                workdir,
                f"scene_screen_words_{candidate_key}_try{fixes}",
                outcome.get("report") or {},
                sentences,
            )
            usages.extend(words_out.get("usages") or [])
            # The screen-number check is deterministic (scene source + renderer
            # report): it never rides the model-check checkpoint, so a resumed
            # run still catches a fabricated number.
            number_facts = screen_number_facts(
                outcome.get("report") or {},
                scene_ts=code,
                sentences=sentences,
                claim_texts=claim_texts,
            )
            word_facts = (
                spoken_words_not_shown(outcome.get("report") or {}, sentences)
                + number_facts
                + list(words_out.get("lines") or [])
            )
            return {
                **outcome,
                "code": code,
                "compile_fix_count": fixes,
                "during_problems": during_report,
                "word_facts": word_facts,
            }
        error_text = _render_error_text(outcome["preview"])
        if fixes >= SCENE_COMPILE_FIX_ATTEMPTS:
            return {
                "valid": False,
                "preview": outcome["preview"],
                "error": (
                    f"still fails after {SCENE_COMPILE_FIX_ATTEMPTS} compile fixes: {error_text}"
                ),
                "compile_fix_count": fixes,
                "during_problems": during_report,
                "word_facts": [],
            }
        fixes += 1
        fixed = await _scene_compile_fix(
            workdir,
            f"scene_compile_fix_{candidate_key}_{fixes}",
            timing_json,
            script_out_json,
            code,
            error_text,
        )
        usages.append(fixed["usage"])
        code = str(fixed["code"])


def _judge_sheets(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": str(record["id"]),
            "path": str(record["sheet_path"]),
            "sentences": [
                {"line_id": str(item["line_id"]), "text": str(item["text"])}
                for item in record["sentences"]
            ],
        }
        for record in records
    ]


async def _run_sheet_judge(
    revision_id_str: str,
    judge_key: str,
    records: list[dict[str, Any]],
    usages: list[dict[str, Any]],
) -> SceneJudge:
    payload = await _scene_judge(
        workdir_for(revision_id_str), f"scene_judge_{judge_key}", _judge_sheets(records)
    )
    usages.append(payload["usage"])
    return SceneJudge.model_validate(payload["judgement"])


class RemarkSheetCheck(BaseModel):
    """One owner remark answered for one candidate sheet (ADR 0020)."""

    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1)
    visible: bool
    why: str = Field(default="", max_length=600)


class RemarkSheetJudgement(BaseModel):
    """Every remark answered for one candidate sheet."""

    model_config = ConfigDict(extra="forbid")

    sheet_id: str = Field(min_length=1)
    checks: list[RemarkSheetCheck] = Field(default_factory=list)


class RemarkPreferenceOut(BaseModel):
    """Per-remark visibility answers for every candidate sheet, in order."""

    model_config = ConfigDict(extra="forbid")

    sheets: list[RemarkSheetJudgement] = Field(default_factory=list)


def _remark_png(path: str | Path) -> BinaryContent:
    return BinaryContent(data=Path(path).read_bytes(), media_type="image/png")


def _remark_judge_prompt() -> str:
    return (
        "You judge finished candidate scenes against the owner's remarks for one revision "
        "(ADR 0020). For every sheet, answer for each remark whether what the owner asked "
        "for is now visible in that candidate: look at the three pictures per spoken "
        "sentence and the sentences printed under them. The frames of the old video show "
        "what the scene looked like at the sentences the owner named, so the change can "
        "be compared with the old picture. Answer yes only when the picture itself shows "
        "the requested change; a name tag alone is not the change. Give one short why per "
        "remark. Return RemarkPreferenceOut with one entry per sheet, in sheet order, and "
        "one check per remark, in remark order."
    )


async def _scene_remark_judge(
    workdir: Path,
    name: str,
    sheets: list[dict[str, Any]],
    remarks: list[dict[str, Any]],
    old_frames: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """One vision call: for each candidate sheet, is each owner remark now visible?"""
    cached = load_checkpoint(workdir, name)
    if cached is not None:
        return cached
    hooks.record_marker("produce.scene_remark_judge", {"name": name})
    hooks.maybe_pause("produce.scene_remark_judge")
    model_name = vision_model_name()
    model = build_chat_model(model_name, models_config(), role_hint="creative_scene_remark_judge")
    expected_sheets = [str(sheet["id"]) for sheet in sheets]
    expected_remarks = [str(remark["id"]) for remark in remarks]
    agent: Agent[None, RemarkPreferenceOut] = Agent(
        model,
        name="scene_remark_judge",
        system_prompt=_remark_judge_prompt(),
        output_type=structured_output(RemarkPreferenceOut, model),
        model_settings=build_model_settings(effort="none", max_tokens=8192, timeout_s=300.0),
        retries=MODEL_RETRIES,
    )
    last_bad: list[str] = []

    @agent.output_validator
    def _check(out: RemarkPreferenceOut) -> RemarkPreferenceOut:
        answered = [item.sheet_id for item in out.sheets]
        if answered != expected_sheets:
            last_bad.append(f"sheets {answered} instead of {expected_sheets}")
            raise ModelRetry(f"answer for every sheet in this order: {expected_sheets}")
        for item in out.sheets:
            remark_ids = [check.request_id for check in item.checks]
            if remark_ids != expected_remarks:
                last_bad.append(f"sheet {item.sheet_id} remarks {remark_ids}")
                raise ModelRetry(
                    f"sheet {item.sheet_id} must answer every remark in this order: "
                    f"{expected_remarks}"
                )
        return out

    parts: list[Any] = [
        f"The owner's remarks for this revision ({len(remarks)}). For each sheet, answer "
        "whether what the owner asked for is now visible."
    ]
    for remark in remarks:
        named = ", ".join(str(line_id) for line_id in remark.get("line_ids") or [])
        sentences = "; ".join(
            f'sentence {item["line_id"]}: "{item["text"]}"'
            for item in remark.get("named_sentences") or []
        )
        detail = f"sentences named: {named}" if named else "names no single sentence (whole video)"
        if sentences:
            detail += f" ({sentences})"
        parts.append(
            f"REMARK {remark['id']} at {int(remark.get('at_ms', 0))} ms, {detail}: "
            f'"{remark.get("quote", "")}"'
        )
    for frame in old_frames or []:
        parts.append(
            f"FRAME of the old video for remark {frame['request_id']} at "
            f"{int(frame['at_ms'])} ms: {Path(str(frame['path'])).name}"
        )
        parts.append(_remark_png(frame["path"]))
    for sheet in sheets:
        parts.append(f"SHEET {sheet['id']}:")
        parts.append(_remark_png(sheet["path"]))
        parts.append("Sentences on this sheet, in order:")
        for entry in sheet["sentences"]:
            parts.append(f'- {entry["line_id"]}: "{entry["text"]}"')
    parts.append(
        "For every sheet in this order, for every remark in this order: is what the owner "
        "asked for visible in this sheet's pictures? (visible yes/no and a short why). "
        "Return RemarkPreferenceOut."
    )

    async def call() -> tuple[RemarkPreferenceOut, Any]:
        try:
            result = await agent.run(parts)
        except UnexpectedModelBehavior as exc:
            detail = f"; last problem: {last_bad[-1]}" if last_bad else ""
            raise RuntimeError("The remark judge returned invalid answers" + detail + ".") from exc
        return result.output, result.usage

    from studio.production.creative.scripting.retry import retry_call

    output, raw_usage = await retry_call(call, label="scene_remark_judge")
    usage = Usage(
        step="scene_remark_judge",
        model=model_name,
        requests=int(getattr(raw_usage, "requests", 0) or 0),
        input_tokens=int(getattr(raw_usage, "input_tokens", 0) or 0),
        output_tokens=int(getattr(raw_usage, "output_tokens", 0) or 0),
    )
    payload = {"judgement": output.model_dump(), "usage": usage.model_dump()}
    save_checkpoint(workdir, name, payload)
    return payload


async def _remark_preference(
    revision_id_str: str,
    judge_key: str,
    records: list[dict[str, Any]],
    chosen: dict[str, Any],
    remarks: list[dict[str, Any]],
    old_frames: list[dict[str, Any]] | None,
    usages: list[dict[str, Any]],
) -> dict[str, Any]:
    """Prefer the candidate that shows what the owner asked for; ties keep the judge's pick."""
    workdir = workdir_for(revision_id_str)
    payload = await _scene_remark_judge(
        workdir,
        f"scene_remark_judge_{judge_key}",
        _judge_sheets(records),
        remarks,
        old_frames,
    )
    usages.append(payload["usage"])
    judgement = RemarkPreferenceOut.model_validate(payload["judgement"])
    by_sheet = {item.sheet_id: item for item in judgement.sheets}
    scores: dict[str, int] = {}
    for record in records:
        sheet = by_sheet.get(str(record["id"]))
        scores[str(record["id"])] = (
            sum(1 for check in sheet.checks if check.visible) if sheet is not None else 0
        )
    best_id = str(chosen["id"])
    best_score = scores.get(best_id, 0)
    for record in records:
        candidate_id = str(record["id"])
        if scores.get(candidate_id, 0) > best_score:
            best_score = scores[candidate_id]
            best_id = candidate_id
    return {
        "chosen_id": best_id,
        "scores": scores,
        "checks": [item.model_dump() for item in judgement.sheets],
    }


def _findings_from_judgement(judgement: SceneJudge, record: dict[str, Any]) -> list[dict[str, Any]]:
    at_by_line = {str(item["line_id"]): int(item["at_ms"]) for item in record["sentences"]}
    return [
        {
            "line_id": item.line_id,
            "at_ms": at_by_line.get(item.line_id, 0),
            "severity": "low",
            "kind": "other",
            "problem": item.why,
            "concrete_change": "fix this sentence so the picture shows what it says",
        }
        for item in judgement.misses
    ]


def _make_best(
    record: dict[str, Any],
    judgement: SceneJudge,
    sheet_paths: list[str],
) -> dict[str, Any]:
    preview = record["preview"].get("layout_summary") or {}
    return {
        "code": str(record["code"]),
        "candidate": int(record["candidate"]),
        "plan_id": str(record.get("plan_id", "")),
        "plan": str(record.get("plan", "")),
        "angle": str(record.get("angle", "")),
        "judge": judgement.model_dump(),
        "findings": _findings_from_judgement(judgement, record),
        "silence_facts": list(record.get("silence_facts") or []),
        "sheet_path": str(record["sheet_path"]),
        "sheet_paths": sheet_paths,
        "sentences": record["sentences"],
        "measured": record["measured"],
        "during_problems": list(record.get("during_problems") or []),
        "word_facts": list(record.get("word_facts") or []),
        "layout_facts": record["layout_facts"],
        "size_facts": record["size_facts"],
        "layout_problems": list(record["preview"].get("layout_problems") or []),
        "layout_summary": preview,
        "preview_out_dir": str(record["preview"].get("out_dir") or ""),
    }


async def _build_scene_method(
    *,
    revision_id_str: str,
    start_json: str,
    timing_json: str,
    script_out_json: str,
    usages: list[dict[str, Any]],
    owner_block: str = "",
    remark_frames: list[dict[str, Any]] | None = None,
    remarks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Four independent plan/critic/rewrite/code/preview lines; judge; one correction.

    ``owner_block``, ``remark_frames`` and ``remarks`` are empty/None for a first
    production; a revision passes the owner's picture remarks as the block on top of
    the plan and code prompts, the old video's frames at the named sentences, and the
    remarks the judge answers per sheet (ADR 0020). While the method works, the
    revision's detail says in plain words which phase is running (``_note_scene_phase``),
    the same texts for a first production and a revision.
    """
    workdir = workdir_for(revision_id_str)
    sheet_dir = workdir / "sheets"
    sheet_dir.mkdir(parents=True, exist_ok=True)
    start = json.loads(start_json)
    # Every number drawn on screen must be one the video states (a spoken line
    # or a cited claim) or one the scene marks as illustrative (a hash, a toy
    # index, a computed constant): the claims this script cites feed the
    # deterministic screen-number check beside the model screen checks.
    screen_model = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
    ledger = (start.get("input") or {}).get("claims") or {}
    cited_ids = {claim_id for line in screen_model.lines for claim_id in line.claim_ids}
    claim_texts = [
        f"{claim.get('text', '')} {claim.get('quote') or ''}"
        for claim_id, claim in ledger.items()
        if claim_id in cited_ids
    ]
    attempts: list[dict[str, Any]] = []
    # One nonce per run of the method: a restart sets the phases again, and a
    # retry is not silenced by the effects of the run before it.
    attempt = uuid.uuid4().hex[:12]

    async def note(phase_key: str, detail: str, progress: float) -> None:
        await _note_scene_phase(revision_id_str, attempt, phase_key, detail, progress)

    if start.get("combine") is not None:
        await note("combine", "Building the scene from the combined script", _SCENE_PROGRESS_LINES)
        code = str(start["combine"].get("scene_code") or "")
        record = {
            "id": "1",
            "candidate": 1,
            "line": "combine",
            "angle": "combined",
            "plan": "",
            "code": code,
        }
        compiled = await _compile_candidate_preview(
            revision_id_str=revision_id_str,
            workdir=workdir,
            timing_json=timing_json,
            script_out_json=script_out_json,
            candidate_key="combine",
            code=code,
            plan="",
            sheet_dir=sheet_dir,
            usages=usages,
            claim_texts=claim_texts,
        )
        if not compiled.get("valid"):
            raise RuntimeError("Combined parent scene failed: " + str(compiled.get("error")))
        records = [{**record, **compiled}]
        attempts.append({"candidate": 1, "valid": True})
    else:
        await note("lines", "Writing four ways to show it", _SCENE_PROGRESS_LINES)
        written_count = 0
        preview_count = 0

        async def one_line(index: int) -> dict[str, Any]:
            nonlocal written_count, preview_count
            line_key = f"line{index}"
            try:
                plan_payload = await _scene_plan(
                    workdir, line_key, start_json, timing_json, script_out_json, owner_block
                )
                usages.append(plan_payload["usage"])
                critic_payload = await _scene_critic(workdir, line_key, plan_payload["plan"])
                usages.append(critic_payload["usage"])
                rewrite_payload = await _scene_rewrite(
                    workdir,
                    line_key,
                    start_json,
                    timing_json,
                    script_out_json,
                    plan_payload["plan"],
                    critic_payload["critic"],
                    owner_block,
                )
                usages.append(rewrite_payload["usage"])
                code_payload = await _scene_code(
                    workdir,
                    line_key,
                    start_json,
                    timing_json,
                    script_out_json,
                    rewrite_payload["plan"],
                    owner_block,
                    remark_frames,
                )
                usages.append(code_payload["usage"])
                written_count += 1
                await note(
                    f"lines_written_{written_count}",
                    f"Writing four ways to show it ({written_count} of 4 written)",
                    _SCENE_PROGRESS_LINES,
                )
                compiled = await _compile_candidate_preview(
                    revision_id_str=revision_id_str,
                    workdir=workdir,
                    timing_json=timing_json,
                    script_out_json=script_out_json,
                    candidate_key=line_key,
                    code=str(code_payload["code"]),
                    plan=str(code_payload["plan"]),
                    sheet_dir=sheet_dir,
                    usages=usages,
                    claim_texts=claim_texts,
                )
                if compiled.get("valid"):
                    preview_count += 1
                    await note(
                        f"previews_{preview_count}",
                        f"Rendering the previews ({preview_count} of 4)",
                        _SCENE_PROGRESS_LINES,
                    )
            except Exception as exc:  # noqa: BLE001 - a failed line drops out
                return {"candidate": index, "valid": False, "error": str(exc)[:400]}
            if not compiled.get("valid"):
                return {
                    "candidate": index,
                    "valid": False,
                    "compile_fix_count": compiled.get("compile_fix_count"),
                    "error": compiled.get("error"),
                }
            return {
                "candidate": index,
                "valid": True,
                "compile_fix_count": compiled.get("compile_fix_count"),
                "line": line_key,
                **code_payload,
                **compiled,
            }

        stopped = list((load_checkpoint(workdir, "scene_lines_stopped") or {}).get("stopped") or [])
        items = [
            (f"line{index}", one_line(index))
            for index in range(1, 5)
            if f"line{index}" not in stopped
        ]

        def record_stopped(remaining: list[str]) -> None:
            save_checkpoint(
                workdir, "scene_lines_stopped", {"stopped": sorted(set(stopped) | set(remaining))}
            )

        results = await first_good_lines(
            items,
            needed=2,
            grace_s=float(os.environ.get("STUDIO_CREATIVE_LINE_GRACE_S", "90")),
            on_stop=record_stopped,
        )
        records = [
            {
                "id": str(result["candidate"]),
                "angle": result["angle"],
                "plan": result["plan"],
                "code": result["code"],
                **result,
            }
            for result in results
            if result.get("valid")
        ]
        attempts = [
            {
                "candidate": result["candidate"],
                "valid": bool(result.get("valid")),
                "compile_fix_count": result.get("compile_fix_count"),
                "layout_problem_count": None,
                "error": result.get("error"),
            }
            for result in results
        ]
        if not records:
            details = "; ".join(
                f"line {item['candidate']}: {item.get('error')}" for item in attempts
            )
            from studio.production.creative.common_steps import (
                renderer_slow_summary,
                renderer_unreachable_summary,
            )

            attempt_errors = [item.get("error") for item in attempts]
            slow = renderer_slow_summary(attempt_errors)
            if slow is not None:
                raise RuntimeError(slow)
            unreachable = renderer_unreachable_summary(attempt_errors)
            if unreachable is not None:
                raise RuntimeError(unreachable)
            raise RuntimeError(f"No scene line compiled: {details[:900]}")

    await note("judge", "Choosing the clearest version", _SCENE_PROGRESS_JUDGE)
    judgement = await _run_sheet_judge(revision_id_str, "initial", records, usages)
    chosen = next(item for item in records if item["id"] == judgement.best)
    chosen = pick_preferred_scene(chosen, records)
    remark_preference: dict[str, Any] | None = None
    if remarks:
        await note(
            "remarks",
            "Checking your remarks against the new pictures",
            _SCENE_PROGRESS_REMARKS,
        )
        try:
            remark_preference = await _remark_preference(
                revision_id_str, "initial", records, chosen, remarks, remark_frames, usages
            )
        except Exception as exc:  # noqa: BLE001 - a judge finding warns, never rejects (ADR 0007)
            remark_preference = {
                "chosen_id": str(chosen["id"]),
                "scores": {},
                "checks": [],
                "warning": f"the remark judge did not answer ({str(exc)[:160]}); the sheet "
                "judge's pick stands",
            }
        preferred = next(
            (item for item in records if item["id"] == remark_preference["chosen_id"]), None
        )
        if preferred is not None:
            chosen = preferred
    best = _make_best(chosen, judgement, [chosen["sheet_path"]])
    best["remark_checks"] = remark_preference
    best["line"] = chosen.get("line", "")
    rounds: list[dict[str, Any]] = []
    misses = [item.model_dump() for item in judgement.misses]
    word_facts = word_facts_of(best)
    silence_facts = list(best.get("silence_facts") or [])
    during = list(best.get("during_problems") or [])
    # A measured finding that an object is cut off at the picture edge feeds the one correction
    # like the other findings: the chosen version is corrected before the final render. If a cut
    # remains on the final render it stays a warning on the revision (ADR 0007).
    cut_findings = [
        problem
        for problem in best["layout_problems"]
        if str(problem.get("code", "")) == "object_cut_at_edge"
    ]
    # A picture that never changes while the narration moves on feeds this correction like
    # the other findings: the measured static stretch names the sentences it covers, so the
    # chosen version is made to show them before the final render. What remains on the final
    # render becomes a warning on the final_frames check (ADR 0007).
    try:
        static_facts = await asyncio.to_thread(
            preview_static_facts,
            chosen.get("preview") or {},
            json.loads(timing_json),
            ScreenScript.model_validate(json.loads(script_out_json)["screen"]),
        )
    except Exception as exc:  # noqa: BLE001 - a measured fact warns, never rejects
        logger.warning("static stretch preview check failed (%s)", str(exc)[:200])
        static_facts = []
    if misses or word_facts or silence_facts or during or cut_findings or static_facts:
        await note("correction", "Correcting the chosen version", _SCENE_PROGRESS_CORRECTION)
        edited = await _scene_edit(
            workdir,
            "scene_edit_correction1",
            timing_json,
            script_out_json,
            str(best["code"]),
            str(best["plan"]),
            misses,
            word_facts,
            silence_facts,
            during,
            list(best["layout_facts"]),
            list(best["size_facts"]),
            static_facts=static_facts,
        )
        usages.append(edited["usage"])
        compiled = await _compile_candidate_preview(
            revision_id_str=revision_id_str,
            workdir=workdir,
            timing_json=timing_json,
            script_out_json=script_out_json,
            candidate_key="correction1",
            code=str(edited["code"]),
            plan=str(best["plan"]),
            sheet_dir=sheet_dir,
            usages=usages,
            claim_texts=claim_texts,
        )
        if not compiled.get("valid"):
            rounds.append(
                {
                    "round": 1,
                    "kept": "old",
                    "cut_findings": len(cut_findings),
                    "static_findings": len(static_facts),
                    "reason": compiled.get("error") or "the correction did not compile",
                }
            )
        else:
            old_record = {
                "id": "old",
                "candidate": best["candidate"],
                "sheet_path": best["sheet_path"],
                "sentences": best["sentences"],
                "measured": best["measured"],
                "layout_facts": best["layout_facts"],
                "size_facts": best["size_facts"],
                "preview": {
                    "state": "done",
                    "layout_problems": best["layout_problems"],
                    "layout_summary": best["layout_summary"],
                },
            }
            new_record = {
                "id": "new",
                "candidate": best["candidate"],
                "plan_id": best["plan_id"],
                "plan": best["plan"],
                "angle": best["angle"],
                **compiled,
            }
            compare = await _run_sheet_judge(
                revision_id_str, "correction_compare", [old_record, new_record], usages
            )
            picked_new = pick_corrected(compare.best == "new", old_record, new_record)
            if picked_new:
                best = _make_best(new_record, compare, [new_record["sheet_path"]])
                best["line"] = chosen.get("line", "")
                kept = "new"
            else:
                kept = "old"
            rounds.append(
                {
                    "round": 1,
                    "kept": kept,
                    "misses": len(compare.misses),
                    "cut_findings": len(cut_findings),
                    "static_findings": len(static_facts),
                    "layout_problem_count": len(compiled["preview"].get("layout_problems") or []),
                }
            )
    best["rounds"] = rounds
    best["attempts"] = attempts
    return best


@DBOS.step(name="creative.scene.build", preemptible=True)
async def step_build_scene(
    revision_id_str: str, start_json: str, timing_json: str, script_out_json: str
) -> str:
    """The whole scene in one durable step, so that Stop ends it at once.

    Its parts run at the same time, which DBOS cannot replay as single steps. Every model call and
    preview is saved in the work folder instead: after a crash the step starts again and goes on
    from those.
    """
    usages: list[dict[str, Any]] = []
    best = await _build_scene_method(
        revision_id_str=revision_id_str,
        start_json=start_json,
        timing_json=timing_json,
        script_out_json=script_out_json,
        usages=usages,
    )
    return _json({"best": best, "usages": usages})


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
            "judge": best.get("judge"),
            "plan": best.get("plan", ""),
            "plan_id": best.get("plan_id", ""),
            "word_facts": best.get("word_facts") or [],
            "sheets": best.get("sheet_paths") or [],
            "attempts": best.get("attempts") or [],
            "rounds": best.get("rounds") or [],
            "visual_review_rounds": len(best.get("rounds") or []),
            "candidate_attempts": best.get("candidate_attempts") or [],
            "composition_problems": best.get("layout_problems") or [],
            "measured_size": best.get("size_facts") or [],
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


def _scene_judge_warning_check(best: dict[str, Any]) -> dict[str, Any]:
    findings = list(best.get("findings") or [])
    if not findings:
        return {
            "code": "scene_sheets",
            "label": "Scene sheet judge",
            "status": "pass",
            "detail": "Every sentence on the best scene sheet showed what was said.",
        }
    parts = [
        f"at {int(item.get('at_ms', 0)) // 1000} s line {item.get('line_id', '')}: "
        f"{item.get('problem', '')}"
        for item in findings[:10]
    ]
    if len(findings) > 10:
        parts.append(f"and {len(findings) - 10} more")
    return {
        "code": "scene_sheets",
        "label": "Scene sheet judge",
        "status": "warn",
        "detail": f"{len(findings)} remaining sentence warning(s): " + "; ".join(parts)[:500],
    }


def _word_warning_check(best: dict[str, Any]) -> dict[str, Any]:
    facts = list(best.get("word_facts") or [])
    if not facts:
        return {
            "code": "scene_words",
            "label": "Words on screen",
            "status": "pass",
            "detail": "No sentence was flagged for wrong words on screen.",
        }
    return {
        "code": "scene_words",
        "label": "Words on screen",
        "status": "warn",
        "detail": "; ".join(facts)[:800],
    }


def _reworded_warning_checks(reworded: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One warn check per sentence the voice said unclearly and was reworded
    (the video still finishes; the rewording is recorded, never hidden)."""
    return [
        {
            "code": "narration_reworded",
            "label": "Narration reworded",
            "status": "warn",
            "detail": (
                f"sentence {item['id']} was reworded because the voice said it "
                f"unclearly: {item['old']} -> {item['new']}"
            ),
        }
        for item in reworded
    ]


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
        # A reworded sentence makes the reworded script the revision's script:
        # timing, scene, captions and checks all read it from here on.
        if json.loads(narration_json).get("script_out"):
            script_out_json = _json(json.loads(narration_json)["script_out"])
        timing_json = await step_time_produce(
            revision_id_str, start_json, script_out_json, narration_json
        )
    timing = json.loads(timing_json)
    narration_data = json.loads(narration_json)
    screen_json = _json(json.loads(script_out_json)["screen"])
    scene_usages: list[dict[str, Any]] = []
    project_id_str = str(start_data["input"]["project_id"])
    cached_best = json.loads(await step_scene_existing_best(revision_id_str))
    final_json = ""
    final_data: dict[str, Any] = {}
    sanity_json = ""
    sanity: dict[str, Any] = {}
    best: dict[str, Any] = {}
    best_code = ""
    if cached_best is not None:
        best = json.loads(
            await step_scene_save_best(revision_id_str, start_json, _json(cached_best))
        )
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
        if final_data.get("state") != "done":
            raise RuntimeError("Final render failed: " + _render_error_text(final_data))
        sanity_json = await step_final_sanity(
            revision_id_str,
            int(timing["duration_ms"]),
            final_json,
            "produce.final_sanity",
            timing_json,
            screen_json,
        )
        sanity = json.loads(sanity_json)
    else:
        built = json.loads(
            await step_build_scene(revision_id_str, start_json, timing_json, script_out_json)
        )
        best = built["best"]
        scene_usages.extend(built["usages"])
        attempts = list(best.get("attempts") or [])
        best["candidate_attempts"] = [
            {
                "candidate": item.get("candidate"),
                "invalid": not bool(item.get("valid")),
                "compile_fix_count": item.get("compile_fix_count"),
                "layout_problem_count": item.get("layout_problem_count"),
                "error": item.get("error"),
            }
            for item in attempts
        ]
        best = json.loads(await step_scene_save_best(revision_id_str, start_json, _json(best)))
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
        if final_data.get("state") != "done":
            raise RuntimeError("Final render failed: " + _render_error_text(final_data))
        sanity_json = await step_final_sanity(
            revision_id_str,
            int(timing["duration_ms"]),
            final_json,
            "produce.final_sanity",
            timing_json,
            screen_json,
        )
        sanity = json.loads(sanity_json)
    findings = list(best.get("findings") or [])
    extra_checks = [
        _scene_judge_warning_check(best),
        _word_warning_check(best),
        sanity["check"],
        caption_timing_warning(list(timing.get("caption_violations") or [])),
        *_reworded_warning_checks(list(narration_data.get("reworded") or [])),
    ]
    checks_json = await step_checks(
        revision_id_str,
        _json(start_data["input"]),
        screen_json,
        narration_json,
        timing_json,
        final_json,
        _json(extra_checks),
        "produce.checks",
        _json((start_data.get("guidance") or {}).get("glossary") or {}),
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
        "candidate_attempts": best.get("candidate_attempts") or [],
        "rounds": best.get("rounds") or [],
        "judge": best.get("judge"),
        "scene_plan": best.get("plan", ""),
        "scene_plan_id": best.get("plan_id", ""),
        "during_problems": best.get("during_problems") or [],
        "silence_facts": best.get("silence_facts") or [],
        "word_facts": best.get("word_facts") or [],
        "sheets": best.get("sheet_paths") or [],
        "measured_size": best.get("size_facts") or [],
        "composition_problems": best.get("layout_problems") or [],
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
