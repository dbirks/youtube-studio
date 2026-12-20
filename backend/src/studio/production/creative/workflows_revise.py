"""Durable revise workflow: the owner's remarks become change requests, edit script
and scene code, keep unchanged segment audio, render once, compare before/after
frames at each remarked time, and write the change_summary. Old revision is untouched.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any

from dbos import DBOS
from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import ModelRetry
from sqlalchemy import text

from studio.core.media import resolve_artifact_path
from studio.director.db import get_sync_engine, utcnow
from studio.director.policy import plain_style
from studio.production.creative import hooks
from studio.production.creative.agents import ModelRepairFailed
from studio.production.creative.common_steps import (
    close_client,
    database_url,
    make_client,
    media_dir,
    models_config,
    run_glossary,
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
from studio.production.creative.config import MAX_SCENE_FIX_ROUNDS, script_model_name
from studio.production.creative.db import (
    REVISION_COMPARE_KIND,
    create_revision_from_base,
    load_creative_manifest,
    load_production_input,
    load_remark_requests,
    load_scene_source,
    save_creative_artifact,
    save_failed_checks,
    save_scene_source_artifact,
    set_revision_guidance_version,
    transition_revision,
)
from studio.production.creative.reword import reword_once
from studio.production.creative.scene import (
    extract_frame_at,
    scene_context_prompt,
    sentence_frames,
)
from studio.production.creative.scene_agents import (
    run_revision_scene,
    run_scene_compile_fix,
)
from studio.production.creative.schemas import RevisionComparison, ScreenScript
from studio.production.creative.screen_words import (
    screen_number_facts,
    spoken_words_not_shown,
)
from studio.production.creative.scripting import (
    load_guidance,
    repair_repeated_clauses,
    revise_script_words,
    run_struct_agent,
)
from studio.production.creative.selective_narration import selective_narrate
from studio.production.creative.state import (
    load_checkpoint,
    save_checkpoint,
    script_from_screen,
    serialize_narration,
    serialize_timing,
    voice_from_script,
)
from studio.production.creative.static_stretch import preview_static_facts
from studio.production.creative.vision_agents import run_revision_compare
from studio.production.creative.workflows_produce import (
    _reworded_warning_checks,
    _scene_edit,
    _scene_screen_words,
    _unclear_sentences,
)
from studio.production.media.narration import renarrate_reworded
from studio.production.media.script import CheckRow
from studio.production.media.timing import caption_timing_warning
from studio.production.media.timing import time as time_stage

logger = logging.getLogger(__name__)


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False)


def _error_text(exc: BaseException) -> str:
    return plain_style(str(exc).strip() or "the revision failed", max_len=500)


def revise_revision_id(base_revision_id: str, run_id_str: str | None, note: str | None) -> str:
    from studio.director.db import det_uuid

    suffix = run_id_str or note or base_revision_id
    return str(det_uuid(f"revise-rev:{base_revision_id}:{suffix}"))


def _fallback_screen_from_revision(revision: dict[str, Any], title: str) -> dict[str, Any]:
    lines = []
    for idx, row in enumerate(revision.get("script") or []):
        lines.append(
            {
                "id": str(row.get("id") or f"s{idx + 1}"),
                "scene_id": str(row.get("scene_id", "a")),
                "text": str(row.get("written", "")),
                "claim_ids": list(row.get("claim_ids") or []),
                "pause_after_ms": 250,
            }
        )
    scenes = [
        {
            "id": str(row.get("id", "scene")),
            "title": str(row.get("title") or "Scene"),
            "showing": str(row.get("showing", "")),
            "simplifies": str(row.get("simplifies", "")),
        }
        for row in (revision.get("scenes") or [])
    ]
    if not scenes:
        scenes = [{"id": "a", "title": "Scene", "showing": "", "simplifies": ""}]
    return {
        "language": "en",
        "title": title,
        "scenes": scenes,
        "lines": lines,
        "markers": [],
    }


@DBOS.step(name="creative.revise.start", preemptible=True)
async def step_start_revise(
    project_id_str: str,
    base_revision_id_str: str,
    revision_id_str: str,
    run_id_str: str | None,
    note: str | None,
) -> str:
    hooks.record_marker("revise.start", {"revision_id": revision_id_str})
    hooks.maybe_pause("revise.start")
    db = database_url()
    base_id = uuid.UUID(base_revision_id_str)
    new_id = create_revision_from_base(
        db,
        base_revision_id=base_id,
        run_id=uuid.UUID(run_id_str) if run_id_str else None,
        note=note,
    )
    if str(new_id) != revision_id_str:
        revision_id_str = str(new_id)
    input_data = load_production_input(db, new_id, uuid.UUID(project_id_str))
    manifest = load_creative_manifest(db, base_id)
    base_input = load_production_input(db, base_id, uuid.UUID(project_id_str))
    scene_code = load_scene_source(db, base_id) or ""
    requests = load_remark_requests(db, base_id, note=note)
    if manifest is not None and manifest.get("screen_script"):
        previous_screen = manifest["screen_script"]
        if manifest.get("scene_ts"):
            scene_code = str(manifest["scene_ts"])
    else:
        previous_screen = _fallback_screen_from_revision(
            base_input["revision"], str(input_data["candidate_title"])
        )
        manifest = None
    # ADR 0020: every remark is classified words vs picture before the script
    # step runs, so only words remarks reach the words edit and a picture
    # remark never rewrites the narration. The classification is part of this
    # step's saved output, so a restart repeats no model call.
    classify_warnings: list[str] = []
    remark_kinds: dict[str, str] = {}
    remark_whys: dict[str, str] = {}
    if requests:
        remark_kinds, remark_whys = await _classify_remarks(
            requests=requests,
            sentences=_sentence_prompt_lines(
                ScreenScript.model_validate(previous_screen),
                (manifest or {}).get("line_bounds") or {},
            ),
            warnings=classify_warnings,
        )
    payload = {
        "input": input_data,
        "base_revision_id": base_revision_id_str,
        "base_manifest": manifest,
        "base_screen": previous_screen,
        "base_scene_code": scene_code,
        "requests": requests,
        "run_id": run_id_str,
        "remark_kinds": remark_kinds,
        "remark_whys": remark_whys,
        "classify_warnings": classify_warnings,
    }
    # The owner's accepted guidance is read once per run and stored in this
    # step's output, so a restart after a new version was accepted keeps the
    # text this revision was made with; a revision of an old video carries
    # the guidance of today, not the base's version id.
    guidance = load_guidance(db, uuid.UUID(project_id_str))
    set_revision_guidance_version(db, new_id, guidance.get("version_id"))
    payload["guidance"] = guidance
    save_checkpoint(
        workdir_for(revision_id_str),
        "mode",
        {
            "kind": "revise",
            "base_revision_id": base_revision_id_str,
            "project_id": project_id_str,
            "run_id": run_id_str,
            "note": note,
        },
    )
    save_checkpoint(workdir_for(revision_id_str), "revise_start", payload)
    transition_revision(
        db,
        new_id,
        "scripting",
        detail="Reading your remarks and editing the script",
        progress=0.05,
    )
    from studio.director.db_work import update_run_state

    if run_id_str:
        update_run_state(
            db,
            run_id=uuid.UUID(run_id_str),
            state="running",
            workflow_id=DBOS.workflow_id,
        )
    if requests:
        save_creative_artifact(
            db,
            revision_id=new_id,
            project_id=uuid.UUID(project_id_str),
            kind="change_requests",
            title="What you asked for",
            content={"requests": requests},
        )
    return _json(payload)


@DBOS.step(name="creative.revise.script", preemptible=True)
async def step_revise_script(revision_id_str: str, start_json: str) -> str:
    workdir = workdir_for(revision_id_str)
    cached = load_checkpoint(workdir, "revise_script")
    if cached is None:
        hooks.record_marker("revise.script", {"revision_id": revision_id_str})
        hooks.maybe_pause("revise.script")
        start = json.loads(start_json)
        input_data = start["input"]
        ledger = input_data["claims"]
        # Only the remarks that ask for a change in the words reach the words
        # edit (ADR 0020): a picture remark rebuilds the scene and leaves the
        # narration untouched. With no words remark the base script is reused
        # exactly and no model call touches the words. A start payload without
        # the classification (a revision started before it was recorded) takes
        # the careful path: every remark is a picture remark.
        requests = list(start.get("requests") or [])
        kinds = {str(k): str(v) for k, v in (start.get("remark_kinds") or {}).items()}
        words_requests = [
            request for request in requests if kinds.get(str(request["id"])) == "words"
        ]
        if words_requests:
            revised = await revise_script_words(
                screen=ScreenScript.model_validate(start["base_screen"]),
                requests=words_requests,
                ledger=ledger,
                models_cfg=models_config(),
                title=str(input_data.get("project_title", "")),
                guidance=str((start.get("guidance") or {}).get("teaching") or ""),
            )
            cached = {
                "screen": revised["screen"],
                "usages": revised["usages"],
            }
        else:
            cached = {"screen": start["base_screen"], "usages": []}
        save_checkpoint(workdir, "revise_script", cached)
        save_creative_artifact(
            database_url(),
            revision_id=uuid.UUID(revision_id_str),
            project_id=uuid.UUID(input_data["project_id"]),
            kind="edited_script",
            title="Edited script",
            content=cached,
        )
    transition_revision(
        database_url(),
        uuid.UUID(revision_id_str),
        "voicing",
        detail="Recording edited lines and keeping unchanged segment audio",
        progress=0.22,
    )
    return _json(cached)


@DBOS.step(name="creative.revise.narrate", preemptible=True)
async def step_revise_narrate(revision_id_str: str, start_json: str, script_out_json: str) -> str:
    workdir = workdir_for(revision_id_str)
    cached = load_checkpoint(workdir, "revise_narration")
    if cached is not None:
        return _json(cached)
    hooks.record_marker("revise.narrate", {"revision_id": revision_id_str})
    hooks.maybe_pause("revise.narrate")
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
        result = await selective_narrate(
            script,
            client,
            glossary=run_glossary(start),
            out_dir=workdir / "narration",
            old_manifest=start.get("base_manifest"),
            media_dir=media_dir(),
        )
        if result.status == "fail":
            # As in first production: a sentence the voice cannot say clearly
            # is reworded once (not the end of the revision). The rewording
            # call is checkpointed, so a restarted step never rewords twice;
            # only the reworded sentences are re-recorded and every other
            # segment keeps the take this revision just recorded.
            reword = await reword_once(
                workdir,
                screen=screen,
                sentences=_unclear_sentences(result),
                models_cfg=models_cfg,
                model_name=script_model_name(models_cfg),
            )
            hooks.record_marker("revise.reword", {"revision_id": revision_id_str})
            hooks.maybe_pause("revise.reword")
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
        reason = "Revised narration did not match edited script: " + "; ".join(failures[:6])
        if reworded:
            reason += " after one rewording"
        raise RuntimeError(reason[:900])
    payload = serialize_narration(result)
    payload["reworded"] = reworded
    if reworded and reword is not None:
        # A reworded sentence makes the reworded script the revision's script:
        # timing, remark plan, scene, captions and checks read it from here on.
        payload["script_out"] = {
            **script_out,
            "screen": reword["screen"],
            "usages": [*list(script_out.get("usages") or []), *(reword.get("usages") or [])],
            "reworded": reworded,
            "reword_warnings": list(reword.get("warnings") or []),
        }
    save_checkpoint(workdir, "revise_narration", payload)
    return _json(payload)


@DBOS.step(name="creative.revise.time", preemptible=True)
async def step_revise_time(
    revision_id_str: str,
    start_json: str,
    script_out_json: str,
    narration_json: str,
) -> str:
    from studio.production.creative.state import deserialize_narration

    workdir = workdir_for(revision_id_str)
    cached = load_checkpoint(workdir, "revise_timing")
    if cached is None:
        hooks.record_marker("revise.time", {"revision_id": revision_id_str})
        hooks.maybe_pause("revise.time")
        start = json.loads(start_json)
        input_data = start["input"]
        screen = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
        voice = voice_from_script({"voice": input_data.get("revision", {}).get("voice", {})})
        script = script_from_screen(screen.model_dump(mode="json"), voice)
        glossary = run_glossary(start)
        narration = deserialize_narration(json.loads(narration_json), glossary)
        client = make_client(models_config())
        try:
            timing = await time_stage(
                script,
                narration,
                client=client,
                out_path=workdir / "narration-timed.wav",
            )
        finally:
            await close_client(client)
        # A short caption is style, not integrity (ADR 0007): the violations
        # stay in the timing payload and surface as the "caption_timing"
        # warning check instead of failing the revision.
        seconds = timing.duration_ms / 1000.0
        if not 45.0 <= seconds <= 90.0:
            raise RuntimeError(
                f"The revised narration is {seconds:.1f} seconds; keep it between 45 and 90."
            )
        cached = serialize_timing(
            timing,
            {
                "duration_ms": timing.duration_ms,
                "narration_path": str(timing.narration_path),
                "sample_rate": timing.sample_rate,
                "caption_violations": timing.caption_violations,
            },
        )
        save_checkpoint(workdir, "revise_timing", cached)
    transition_revision(
        database_url(),
        uuid.UUID(revision_id_str),
        "animating",
        detail="Editing the scene code for the requested change",
        progress=0.36,
    )
    return _json(cached)


class RemarkClassItem(BaseModel):
    """What one owner remark asks to change: words or the picture (ADR 0020)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    kind: str = Field(min_length=1, max_length=16)
    why: str = Field(default="", max_length=600)


class RemarkClasses(BaseModel):
    """One class per remark, in remark order."""

    model_config = ConfigDict(extra="forbid")

    classes: list[RemarkClassItem] = Field(default_factory=list)


class RemarkTargetItem(BaseModel):
    """The spoken sentences one remark's quote refers to; empty means the whole video."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    line_ids: list[str] = Field(default_factory=list)


class RemarkTargets(BaseModel):
    """One target per picture remark, in remark order."""

    model_config = ConfigDict(extra="forbid")

    targets: list[RemarkTargetItem] = Field(default_factory=list)


_REMARK_CLASS_SYSTEM = (
    "You read the owner's spoken remarks about a finished video and say what each remark "
    "asks to change. kind is 'words' when the remark only asks for a change in the spoken "
    "or written words (a sentence rephrased, a word replaced, a name said differently). "
    "kind is 'picture' when the remark asks for a change in what the video shows or how it "
    "behaves (objects, labels, lighting, motion, what is on screen), even when it also "
    "mentions words. When a remark could be read either way, answer 'picture': rebuilding "
    "the scene with the scene method is the careful path, and it never rewrites words "
    "without a words remark. Give one short why per remark."
)

_REMARK_TARGET_SYSTEM = (
    "You read the owner's remarks about the picture of a finished video and find which "
    "spoken sentences each remark is about. The remark's quote is the owner's exact text. "
    "For every remark, give the ids of the spoken sentences the quote refers to — the "
    "sentence the owner is looking at or describing when the words point at one. An empty "
    "list means the remark is about the whole video, not about one sentence. Only ids that "
    "appear in the sentence list may be used."
)


def _sentence_prompt_lines(screen: ScreenScript, bounds: dict[str, Any]) -> str:
    """The spoken sentences with their times, one per line, for remark prompts."""
    rows: list[str] = []
    for line in screen.lines:
        done = bounds.get(line.id) or {}
        start = int(done.get("start_ms", 0))
        end = int(done.get("end_ms", 0))
        rows.append(f'- {line.id} ({start}-{end} ms): "{line.text}"')
    return "\n".join(rows) or "(no sentences)"


def _line_at_ms(bounds: dict[str, Any], at_ms: int) -> str:
    """The sentence being spoken at *at_ms*, for the pinned-time fallback (ADR 0020)."""
    for line_id, done in bounds.items():
        start = int((done or {}).get("start_ms", 0))
        end = int((done or {}).get("end_ms", 0))
        if start <= at_ms < end:
            return str(line_id)
    return ""


def _owner_remark_block(
    requests: list[dict[str, Any]],
    screen_by_id: dict[str, str],
    frames: list[dict[str, Any]],
    previous_plan: str,
) -> str:
    """The owner's picture remarks as one prompt block, in the pattern of
    ``owner_guidance_block``: on top of the plan and code prompts, the request wins
    over the general craft advice, never over the checked facts (ADR 0020)."""
    lines: list[str] = []
    for request in requests:
        named = [
            f'sentence {line_id}: "{screen_by_id.get(str(line_id), "")}"'
            for line_id in request.get("line_ids") or []
            if screen_by_id.get(str(line_id))
        ]
        frame_names = ", ".join(
            Path(str(frame["path"])).name
            for frame in frames
            if str(frame.get("request_id", "")) == str(request.get("id", ""))
        )
        head = (
            f'- The remark "{request.get("quote", "")}" (recorded at '
            f"{int(request.get('at_ms', 0))} ms"
        )
        if request.get("scene_title"):
            head += f", scene '{request.get('scene_title', '')}'"
        head += ") "
        if named:
            head += "names " + "; ".join(named) + "."
        else:
            head += "names no single sentence; it is about the whole video."
        if frame_names:
            head += f" Frames of the old video at the named sentences: {frame_names}."
        lines.append(head)
    block = (
        "What the owner asked for in this revision (the owner's request wins over the "
        "general craft advice, never over the checked facts):\n" + "\n".join(lines)
    )
    block += (
        "\n\nRead the owner's quantities literally: 'drop most of the name tags' "
        "keeps the few name tags that tell the viewer which thing is which (for "
        "example, which stack is which model) and removes the rest — most, not "
        "all."
    )
    block += "\n\nThe previous plan this revision rebuilds from:\n" + (
        previous_plan or "(no plan stored)"
    )
    return block


async def _classify_remarks(
    *,
    requests: list[dict[str, Any]],
    sentences: str,
    warnings: list[str],
) -> tuple[dict[str, str], dict[str, str]]:
    """Classify every remark words or picture (ADR 0020): one checkpointed text
    call. A remark that could be read either way is a picture remark —
    rebuilding the scene with the scene method never rewrites words without a
    words remark — and a failed classification treats every remark as a
    picture remark (the careful path). Returns ``(kinds, whys)`` per remark id.
    """
    kinds: dict[str, str] = {}
    whys: dict[str, str] = {}
    known_ids = [str(request["id"]) for request in requests]
    remark_lines = "\n".join(
        f'- id {request["id"]}: "{request.get("quote", "")}"' for request in requests
    )

    def _validate_classes(out: RemarkClasses) -> None:
        seen = [item.id for item in out.classes]
        if sorted(seen) != sorted(known_ids) or any(
            item.kind not in ("words", "picture") for item in out.classes
        ):
            raise ModelRetry(
                "answer every remark id exactly once with kind 'words' or 'picture': "
                + ", ".join(known_ids)
            )

    try:
        models_cfg = models_config()
        output, _usage = await run_struct_agent(
            system_prompt=_REMARK_CLASS_SYSTEM,
            user_prompt=(
                "The video's spoken sentences:\n"
                + sentences
                + "\n\nThe owner's remarks:\n"
                + remark_lines
                + "\n\nFor every remark, give its id, kind ('words' or 'picture') and one "
                "short why."
            ),
            schema=RemarkClasses,
            models_cfg=models_cfg,
            model_name=script_model_name(models_cfg),
            step="remark_classify",
            effort="none",
            temperature=0.2,
            validate=_validate_classes,
        )
        for item in output.classes:
            kinds[str(item.id)] = str(item.kind)
            whys[str(item.id)] = str(item.why)
    except Exception as exc:  # noqa: BLE001 - the careful path is the scene method
        warnings.append(
            f"the remark classification did not complete ({str(exc)[:160]}); every remark "
            "is treated as a picture remark"
        )
        kinds = {request_id: "picture" for request_id in known_ids}
    return kinds, whys


@DBOS.step(name="creative.revise.remark_plan", preemptible=True)
async def step_revise_remark_plan(
    revision_id_str: str,
    start_json: str,
    script_out_json: str,
    timing_json: str,
) -> str:
    """Resolve the picture remarks' quotes to spoken sentence ids before the
    scene is rebuilt (ADR 0020).

    The classification itself runs in the start step (before the script step,
    so only words remarks reach the words edit); a start payload without it is
    classified here. The quote comes first: a checkpointed text model call
    returns the script line ids the remark refers to, or the whole video. Only
    when the quote names nothing does the pinned time decide, through the
    sentence being spoken at ``at_ms``. The result is recorded in the
    ``remark_targets`` artifact and this step's checkpoint.
    """
    workdir = workdir_for(revision_id_str)
    cached = load_checkpoint(workdir, "revise_remark_plan")
    if cached is not None:
        return _json(cached)
    hooks.record_marker("revise.remark_plan", {"revision_id": revision_id_str})
    hooks.maybe_pause("revise.remark_plan")
    start = json.loads(start_json)
    requests = list(start.get("requests") or [])
    warnings: list[str] = list(start.get("classify_warnings") or [])
    if not requests:
        payload = {"requests": [], "picture_requests": [], "warnings": warnings}
        save_checkpoint(workdir, "revise_remark_plan", payload)
        return _json(payload)
    screen = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
    timing = json.loads(timing_json)
    bounds = timing.get("line_bounds") or {}
    sentences = _sentence_prompt_lines(screen, bounds)
    model_name = script_model_name(models_config())
    models_cfg = models_config()
    # 1. Classify: the start step classified every remark before the script
    # step ran; a start payload without the classification (a revision that
    # started before it was recorded) is classified here, as before.
    stored_kinds = {str(k): str(v) for k, v in (start.get("remark_kinds") or {}).items()}
    if stored_kinds:
        kinds = dict(stored_kinds)
        whys = {str(k): str(v) for k, v in (start.get("remark_whys") or {}).items()}
        for request in requests:
            kinds.setdefault(str(request["id"]), "picture")
    else:
        kinds, whys = await _classify_remarks(
            requests=requests, sentences=sentences, warnings=warnings
        )
    # 2. Quote-first target resolution for the picture remarks.
    picture_requests = [
        request for request in requests if kinds.get(str(request["id"]), "picture") == "picture"
    ]
    targets: dict[str, list[str]] = {}
    target_source: dict[str, str] = {}
    if picture_requests:
        picture_lines = "\n".join(
            f'- id {request["id"]}: "{request.get("quote", "")}"' for request in picture_requests
        )
        picture_ids = [str(request["id"]) for request in picture_requests]
        valid_line_ids = {line.id for line in screen.lines}

        def _validate_targets(out: RemarkTargets) -> None:
            seen = [item.id for item in out.targets]
            if sorted(seen) != sorted(picture_ids):
                raise ModelRetry(
                    "answer every picture remark id exactly once: " + ", ".join(picture_ids)
                )
            for item in out.targets:
                if any(line_id not in valid_line_ids for line_id in item.line_ids):
                    raise ModelRetry(
                        "only sentence ids from the sentence list may be used: "
                        + ", ".join(sorted(valid_line_ids))
                    )

        try:
            output, _usage = await run_struct_agent(
                system_prompt=_REMARK_TARGET_SYSTEM,
                user_prompt=(
                    "The video's spoken sentences, with times:\n" + sentences + "\n\n"
                    "The owner's remarks about the picture:\n"
                    + picture_lines
                    + "\n\nFor every remark, give the ids of the spoken sentences the quote "
                    "refers to; an empty list means the whole video."
                ),
                schema=RemarkTargets,
                models_cfg=models_cfg,
                model_name=model_name,
                step="remark_targets",
                effort="none",
                temperature=0.2,
                validate=_validate_targets,
            )
            for item in output.targets:
                line_ids = [line_id for line_id in item.line_ids if line_id in valid_line_ids]
                targets[str(item.id)] = line_ids
                target_source[str(item.id)] = "quote" if line_ids else "time"
        except Exception as exc:  # noqa: BLE001 - the pinned time is the fallback
            warnings.append(
                f"the quote resolution did not complete ({str(exc)[:160]}); the pinned "
                "times decide the sentences"
            )
            for request in picture_requests:
                targets[str(request["id"])] = []
                target_source[str(request["id"])] = "time"
    resolved: list[dict[str, Any]] = []
    for request in requests:
        request_id = str(request["id"])
        kind = kinds.get(request_id, "picture")
        entry = {**request, "kind": kind, "why": whys.get(request_id, "")}
        if kind == "picture":
            line_ids = targets.get(request_id) or []
            source = target_source.get(request_id, "time")
            if source != "quote":
                at_line = _line_at_ms(bounds, int(request.get("at_ms", 0)))
                line_ids = [at_line] if at_line else []
                source = "time" if at_line else "whole"
            entry["line_ids"] = line_ids
            entry["target"] = source
        else:
            entry["line_ids"] = []
            entry["target"] = ""
        resolved.append(entry)
    picture_resolved = [entry for entry in resolved if entry["kind"] == "picture"]
    payload = {
        "requests": resolved,
        "picture_requests": picture_resolved,
        "warnings": warnings,
    }
    await asyncio.to_thread(
        save_creative_artifact,
        database_url(),
        revision_id=uuid.UUID(revision_id_str),
        project_id=uuid.UUID(start["input"]["project_id"]),
        kind="remark_targets",
        title="What your remarks name",
        content=payload,
    )
    save_checkpoint(workdir, "revise_remark_plan", payload)
    return _json(payload)


@DBOS.step(name="creative.revise.scene_initial", preemptible=True)
async def step_revise_scene_initial(
    revision_id_str: str,
    start_json: str,
    timing_json: str,
    script_out_json: str,
) -> str:
    workdir = workdir_for(revision_id_str)
    cached = load_checkpoint(workdir, "revise_scene_initial")
    if cached is not None:
        return _json(cached)
    hooks.record_marker("revise.scene", {"revision_id": revision_id_str})
    hooks.maybe_pause("revise.scene")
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
    frames_dir = workdir / "revise_remark_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    frames = []
    requests = list(start.get("requests") or [])
    if requests and start.get("base_revision_id"):
        base_video = _base_video_path(str(start["base_revision_id"]), media_dir())
        base_duration = int((start.get("base_manifest") or {}).get("duration_ms") or 60000)
        for index, request in enumerate(requests):
            at_ms = int(request.get("at_ms", 0))
            target = frames_dir / f"remark-{index:02d}-{at_ms}ms.png"
            try:
                await asyncio.to_thread(
                    extract_frame_at, base_video, max(0, min(at_ms, base_duration - 100)), target
                )
            except Exception:  # offline fake video has no decodable frame
                continue
            frames.append(
                {"request_id": str(request.get("id", "")), "at_ms": at_ms, "path": str(target)}
            )
    previous_plan = str((start.get("base_manifest") or {}).get("scene_plan") or "")
    code, plan, usage = await run_revision_scene(
        previous_code=str(start.get("base_scene_code") or ""),
        previous_plan=previous_plan,
        requests_json=_json(start["requests"]),
        context_prompt=context,
        models_cfg=models_config(),
        frames=frames,
        guidance=str((start.get("guidance") or {}).get("visual") or ""),
    )
    payload = {"code": code, "plan": plan, "usage": usage.model_dump()}
    save_checkpoint(workdir, "revise_scene_initial", payload)
    return _json(payload)


@DBOS.step(name="creative.revise.scene_method", preemptible=True)
async def step_revise_scene_method(
    revision_id_str: str,
    start_json: str,
    timing_json: str,
    script_out_json: str,
    remark_plan_json: str,
) -> str:
    """A picture remark rebuilds the scene with the whole scene method (ADR 0020):
    plan, critic, rewrite and code lines, previews, judge, one correction — with the
    owner's remarks on top of the plan and code prompts, the previous plan, frames of
    the old video at the named sentences, and a judge that answers per remark whether
    what the owner asked for is now visible. Every model call and preview is saved in
    the work folder, so a restart continues from those (one durable step pattern)."""
    from studio.production.creative.workflows_produce import _build_scene_method

    workdir = workdir_for(revision_id_str)
    cached = load_checkpoint(workdir, "revise_scene_method")
    if cached is not None:
        return _json(cached)
    hooks.record_marker("revise.scene", {"revision_id": revision_id_str})
    hooks.record_marker("revise.scene_method", {"revision_id": revision_id_str})
    hooks.maybe_pause("revise.scene")
    start = json.loads(start_json)
    timing = json.loads(timing_json)
    screen = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
    remark_plan = json.loads(remark_plan_json)
    picture_requests = list(remark_plan.get("picture_requests") or [])
    screen_by_id = {line.id: line.text for line in screen.lines}
    bounds = timing.get("line_bounds") or {}
    # A few frames of the old video at the sentences the remarks name.
    frames_dir = workdir / "revise_remark_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    frames: list[dict[str, Any]] = []
    if picture_requests and start.get("base_revision_id"):
        base_video = _base_video_path(str(start["base_revision_id"]), media_dir())
        base_duration = int((start.get("base_manifest") or {}).get("duration_ms") or 60000)
        for index, request in enumerate(picture_requests):
            named = [str(line_id) for line_id in request.get("line_ids") or []][:2]
            times = [
                (line_id, int((bounds.get(line_id) or {}).get("start_ms", 0))) for line_id in named
            ]
            if not times:
                times = [("", int(request.get("at_ms", 0)))]
            for line_id, at_ms in times:
                target = frames_dir / f"remark-{index:02d}-{at_ms}ms.png"
                try:
                    await asyncio.to_thread(
                        extract_frame_at,
                        base_video,
                        max(0, min(at_ms, base_duration - 100)),
                        target,
                    )
                except Exception:  # offline fake video has no decodable frame
                    continue
                frames.append(
                    {
                        "request_id": str(request.get("id", "")),
                        "at_ms": at_ms,
                        "path": str(target),
                        "line_id": line_id,
                    }
                )
    previous_plan = str((start.get("base_manifest") or {}).get("scene_plan") or "")
    owner_block = _owner_remark_block(picture_requests, screen_by_id, frames, previous_plan)
    remarks = [
        {
            "id": str(request["id"]),
            "quote": str(request.get("quote", "")),
            "at_ms": int(request.get("at_ms", 0)),
            "line_ids": [str(line_id) for line_id in request.get("line_ids") or []],
            "named_sentences": [
                {"line_id": str(line_id), "text": screen_by_id.get(str(line_id), "")}
                for line_id in request.get("line_ids") or []
            ],
        }
        for request in picture_requests
    ]
    usages: list[dict[str, Any]] = []
    best = await _build_scene_method(
        revision_id_str=revision_id_str,
        start_json=start_json,
        timing_json=timing_json,
        script_out_json=script_out_json,
        usages=usages,
        owner_block=owner_block,
        remark_frames=frames,
        remarks=remarks,
    )
    payload = {
        "code": str(best["code"]),
        "plan": str(best.get("plan", "")),
        "usages": usages,
        "judge": best.get("judge"),
        "remark_checks": best.get("remark_checks"),
        "attempts": best.get("attempts") or [],
        "rounds": best.get("rounds") or [],
    }
    save_checkpoint(workdir, "revise_scene_method", payload)
    return _json(payload)


@DBOS.step(name="creative.revise.scene_fix_error", preemptible=True)
async def step_revise_scene_fix_error(
    revision_id_str: str,
    start_json: str,
    timing_json: str,
    script_out_json: str,
    scene_code: str,
    error_text: str,
    fix_index: int,
) -> str:
    workdir = workdir_for(revision_id_str)
    checkpoint_name = f"revise_scene_fix_error_{fix_index}"
    cached = load_checkpoint(workdir, checkpoint_name)
    if cached is not None:
        return _json(cached)
    hooks.record_marker("revise.scene_fix_error", {"index": fix_index})
    hooks.maybe_pause("revise.scene_fix_error")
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
    code, usage = await run_scene_compile_fix(
        scene_ts=scene_code,
        error_text=error_text,
        speech=context,
        models_cfg=models_config(),
    )
    payload = {"code": code, "usage": usage.model_dump()}
    save_checkpoint(workdir, checkpoint_name, payload)
    return _json(payload)


@DBOS.step(name="creative.revise.scene_fix_layout", preemptible=True)
async def step_revise_scene_fix_layout(
    revision_id_str: str,
    start_json: str,
    timing_json: str,
    script_out_json: str,
    scene_code: str,
    layout_json: str,
    round_index: int,
) -> str:
    workdir = workdir_for(revision_id_str)
    checkpoint_name = f"revise_scene_fix_layout_{round_index}"
    cached = load_checkpoint(workdir, checkpoint_name)
    if cached is not None:
        return _json(cached)
    hooks.record_marker("revise.scene_fix_layout", {"round": round_index})
    hooks.maybe_pause("revise.scene_fix_layout")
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
    code, usage = await run_scene_compile_fix(
        scene_ts=scene_code,
        error_text="Measured layout facts:\n" + layout_json,
        speech=context,
        models_cfg=models_config(),
    )
    payload = {"code": code, "usage": usage.model_dump()}
    save_checkpoint(workdir, checkpoint_name, payload)
    return _json(payload)


@DBOS.step(name="creative.revise.scene_save", preemptible=True)
async def step_revise_scene_save(revision_id_str: str, start_json: str, scene_json: str) -> str:
    workdir = workdir_for(revision_id_str)
    hooks.record_marker("revise.scene_save", {"revision_id": revision_id_str})
    hooks.maybe_pause("revise.scene_save")
    scene = json.loads(scene_json)
    save_checkpoint(workdir, "revise_scene_best", scene)
    input_data = json.loads(start_json)["input"]
    extra: dict[str, Any] = {
        "attempts": scene.get("attempts") or [],
        "plan": scene.get("plan", ""),
    }
    for key in ("judge", "remark_checks", "rounds", "method_attempts"):
        if scene.get(key) is not None:
            extra[key] = scene[key]
    save_scene_source_artifact(
        database_url(),
        revision_id=uuid.UUID(revision_id_str),
        project_id=uuid.UUID(input_data["project_id"]),
        scene_ts=str(scene["code"]),
        extra=extra,
    )
    transition_revision(
        database_url(),
        uuid.UUID(revision_id_str),
        "rendering",
        detail="Rendering the revised video",
        progress=0.55,
    )
    return _json(scene)


def _base_video_path(revision_id: str, media_dir: Path) -> Path:
    eng = get_sync_engine(database_url())
    with eng.connect() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT a.path FROM artifact a "
                    "JOIN revision r ON r.video_artifact_id = a.id WHERE r.id = :rid"
                ),
                {"rid": uuid.UUID(revision_id)},
            )
            .mappings()
            .first()
        )
        if row is None:
            row = (
                conn.execute(
                    text(
                        "SELECT path FROM artifact WHERE revision_id = :rid "
                        "AND kind = 'video_mp4' ORDER BY created_at DESC LIMIT 1"
                    ),
                    {"rid": uuid.UUID(revision_id)},
                )
                .mappings()
                .first()
            )
    if row is None or not row["path"]:
        raise RuntimeError("The old revision has no stored video to compare against.")
    return resolve_artifact_path(media_dir, row["path"])


def _write_change_summary(revision_id: str, summary: str, cause_quote: str | None) -> None:
    from studio.director.db import append_event_sync

    eng = get_sync_engine(database_url())
    with eng.begin() as conn:
        row = (
            conn.execute(
                text("SELECT project_id FROM revision WHERE id = :id"),
                {"id": uuid.UUID(revision_id)},
            )
            .mappings()
            .first()
        )
        if row is None:
            return
        conn.execute(
            text(
                "UPDATE revision SET change_summary = :summary, cause_quote = :quote, "
                "updated_at = :now WHERE id = :id"
            ),
            {
                "summary": summary,
                "quote": cause_quote,
                "now": utcnow(),
                "id": uuid.UUID(revision_id),
            },
        )
        append_event_sync(conn, "revision.updated", row["project_id"], uuid.UUID(revision_id))


#: The before/after comparison frames follow each remark's resolved target
#: (ADR 0020 follow-up): a frame inside each named sentence — its start plus
#: ~40% of its length, where the sentence is fully on screen — taken from each
#: video's own line bounds; a whole-video remark compares three evenly spaced
#: frames; a remark pinned to a time, a words remark or an unresolved request
#: keeps the pinned time on both videos.
_COMPARE_SENTENCE_OFFSET = 0.4
_COMPARE_WHOLE_FRACTIONS = (1 / 6, 1 / 2, 5 / 6)
_COMPARE_MAX_NAMED_SENTENCES = 3


def _sentence_frame_ms(bounds: dict[str, Any], line_id: str, fallback_ms: int) -> int:
    """A frame time inside the sentence *line_id*: its start plus ~40% of its
    length; *fallback_ms* when this video's bounds do not know the sentence
    (the new script may differ from the old one)."""
    done = bounds.get(str(line_id)) or {}
    start = int(done.get("start_ms", -1))
    end = int(done.get("end_ms", -1))
    if start < 0 or end <= start:
        return fallback_ms
    return int(start + _COMPARE_SENTENCE_OFFSET * (end - start))


def _compare_frame_plan(
    requests: list[dict[str, Any]],
    *,
    base_bounds: dict[str, Any],
    new_bounds: dict[str, Any],
    base_duration: int,
    new_duration: int,
    base_text: dict[str, str],
    new_text: dict[str, str],
) -> list[dict[str, Any]]:
    """One frame plan per remark: which video, which side, which time (and
    which named sentence), so the comparison looks at the sentence the remark
    names instead of only the pinned time (ADR 0020 follow-up)."""
    plan: list[dict[str, Any]] = []
    for index, request in enumerate(requests):
        request_id = str(request.get("id", ""))
        at_ms = int(request.get("at_ms", 0))
        kind = str(request.get("kind") or "")
        target = str(request.get("target") or "")
        line_ids = [str(line_id) for line_id in request.get("line_ids") or []]
        named = (
            line_ids[:_COMPARE_MAX_NAMED_SENTENCES]
            if kind == "picture" and target == "quote"
            else []
        )
        if named:
            for slot, line_id in enumerate(named):
                for side, bounds, text_by_id in (
                    ("before", base_bounds, base_text),
                    ("after", new_bounds, new_text),
                ):
                    plan.append(
                        {
                            "request_id": request_id,
                            "side": side,
                            "index": index,
                            "slot": slot,
                            "at_ms": _sentence_frame_ms(bounds, line_id, at_ms),
                            "line_id": line_id,
                            "sentence": text_by_id.get(line_id, ""),
                        }
                    )
        elif kind == "picture" and target == "whole":
            for slot, fraction in enumerate(_COMPARE_WHOLE_FRACTIONS):
                for side, duration in (("before", base_duration), ("after", new_duration)):
                    plan.append(
                        {
                            "request_id": request_id,
                            "side": side,
                            "index": index,
                            "slot": slot,
                            "at_ms": int(duration * fraction),
                            "line_id": "",
                            "sentence": "",
                        }
                    )
        else:
            for side in ("before", "after"):
                plan.append(
                    {
                        "request_id": request_id,
                        "side": side,
                        "index": index,
                        "slot": 0,
                        "at_ms": at_ms,
                        "line_id": "",
                        "sentence": "",
                    }
                )
    return plan


@DBOS.step(name="creative.revise.compare", preemptible=True)
async def step_revise_compare(
    revision_id_str: str,
    base_revision_id_str: str,
    start_json: str,
    timing_json: str,
    final_json: str,
    remark_plan_json: str = "",
    script_out_json: str = "",
    checkpoint_suffix: str = "",
) -> str:
    workdir = workdir_for(revision_id_str)
    checkpoint_name = f"revise_compare{checkpoint_suffix}"
    cached = load_checkpoint(workdir, checkpoint_name)
    if cached is not None:
        return _json(cached)
    hooks.record_marker("revise.compare", {"revision_id": revision_id_str})
    hooks.maybe_pause("revise.compare")
    start = json.loads(start_json)
    requests = list(start.get("requests") or [])
    timing = json.loads(timing_json)
    final_data = json.loads(final_json)
    duration = int(timing["duration_ms"])
    frames_dir = workdir / "compare_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    from studio.production.creative.config import override as get_override

    # The resolved targets (ADR 0020): each remark's frames follow the
    # sentences its quote names, in each video's own line bounds; a start
    # payload or remark plan without the resolution keeps the pinned time.
    remark_plan = json.loads(remark_plan_json) if remark_plan_json else {}
    resolved_by_id = {str(entry.get("id")): entry for entry in remark_plan.get("requests") or []}
    resolved = [resolved_by_id.get(str(request["id"]), request) for request in requests]
    base_manifest = start.get("base_manifest") or {}
    base_bounds = base_manifest.get("line_bounds") or {}
    base_duration = int(base_manifest.get("duration_ms") or duration)
    base_screen = start.get("base_screen") or {}
    base_text = {
        str(line.get("id")): str(line.get("text", "")) for line in base_screen.get("lines") or []
    }
    new_text: dict[str, str] = {}
    if script_out_json:
        new_screen = ScreenScript.model_validate(json.loads(script_out_json)["screen"])
        new_text = {line.id: line.text for line in new_screen.lines}
    for entry in resolved:
        named_ids = [str(x) for x in entry.get("line_ids") or []]
        if entry.get("kind") == "picture" and entry.get("target") == "quote" and named_ids:
            entry["named_sentences"] = [
                {
                    "line_id": line_id,
                    "text": new_text.get(line_id) or base_text.get(line_id, ""),
                }
                for line_id in named_ids[:_COMPARE_MAX_NAMED_SENTENCES]
            ]
    plan = _compare_frame_plan(
        resolved,
        base_bounds=base_bounds,
        new_bounds=timing.get("line_bounds") or {},
        base_duration=base_duration,
        new_duration=duration,
        base_text=base_text,
        new_text=new_text,
    )
    custom = get_override("compare_frame")
    frames: list[dict[str, Any]] = []
    before_video = _base_video_path(base_revision_id_str, media_dir())
    after_video = Path(final_data["out_dir"]) / "video.mp4"
    if custom is not None:
        custom_frames = custom(
            {
                "base_revision_id": base_revision_id_str,
                "before_video": str(before_video),
                "after_video": str(after_video),
                "requests": resolved,
                "frames_dir": str(frames_dir),
                "duration_ms": duration,
                "frame_plan": plan,
            }
        )
        frames = list(custom_frames)
    else:
        for entry in plan:
            side = str(entry["side"])
            video = before_video if side == "before" else after_video
            limit = base_duration if side == "before" else duration
            target = frames_dir / f"{side}-{int(entry['index']):02d}-{int(entry['slot']):02d}.png"
            await asyncio.to_thread(
                extract_frame_at, video, max(0, min(int(entry["at_ms"]), limit - 100)), target
            )
            frame: dict[str, Any] = {
                "request_id": str(entry["request_id"]),
                "side": side,
                "filename": target.name,
                "path": str(target),
                "at_ms": int(entry["at_ms"]),
            }
            if entry.get("line_id"):
                frame["line_id"] = str(entry["line_id"])
                if entry.get("sentence"):
                    frame["sentence"] = str(entry["sentence"])
            frames.append(frame)
    # The comparison checks a finished video; an unusable answer from the check model must not
    # throw that video away (seen live: "returned invalid outcomes" failed a rendered revision).
    comparison: RevisionComparison | None
    usages: list[dict[str, Any]] = []
    try:
        comparison, usage = await run_revision_compare(resolved, frames, models_config())
        usages.append(usage.model_dump())
    except ModelRepairFailed as exc:
        logger.warning("revision comparison unusable (%s); keeping the video", str(exc)[:200])
        comparison = None
    labels = {"done": "Done", "partly": "Partly", "not_done": "Not done"}
    if comparison is not None:
        lines = [
            f'{labels[outcome.status]}: "{outcome.quote}" at {outcome.at_ms} ms — '
            f"{outcome.detail} (before {outcome.before_frame}, after {outcome.after_frame})"
            for outcome in comparison.outcomes
        ]
    else:
        lines = [
            f'Not checked: "{request["quote"]}" - the before and after frames could not be '
            "compared this time; watch the new version to see whether it changed."
            for request in resolved
        ]
    # A script repair (the repeated-clause rule over the whole revised script)
    # is part of what changed in this revision: it is recorded here, next to
    # the requested changes.
    repair_lines = []
    if script_out_json:
        for repair in json.loads(script_out_json).get("script_repairs") or []:
            verb = "dropped" if repair.get("action") == "dropped" else "trimmed"
            repair_lines.append(
                f'Script repair: {verb} the sentence "{repair.get("sentence", "")}" '
                f"from line {repair.get('line_id', '')} - it repeated the clause "
                f'"{repair.get("clause", "")}" word for word.'
            )
    model_summary = comparison.summary if comparison is not None else ""
    change_summary = "\n".join([*lines, *repair_lines]) + (
        "\n" + model_summary if model_summary else ""
    )
    cause_quote = (
        str(start.get("note") or resolved[0]["quote"]) if resolved else str(start.get("note") or "")
    )
    await asyncio.to_thread(_write_change_summary, revision_id_str, change_summary, cause_quote)
    status = (
        "pass"
        if comparison is not None
        and all(outcome.status == "done" for outcome in comparison.outcomes)
        else "warn"
    )
    comparison_check = {
        "code": "change_requests",
        "label": "Requested changes",
        "status": status,
        "detail": change_summary,
    }
    payload = {
        "requests": resolved,
        "outcomes": (
            [outcome.model_dump() for outcome in comparison.outcomes] if comparison else []
        ),
        "change_summary": change_summary,
        "model_summary": model_summary,
        "usages": usages,
        "comparison_check": comparison_check,
    }
    await asyncio.to_thread(
        save_creative_artifact,
        database_url(),
        revision_id=uuid.UUID(revision_id_str),
        project_id=uuid.UUID(start["input"]["project_id"]),
        kind=REVISION_COMPARE_KIND,
        title="Before and after comparison",
        content=payload,
    )
    save_checkpoint(workdir, checkpoint_name, payload)
    return _json(payload)


@DBOS.step(name="creative.revise.existing_scene", preemptible=True)
async def step_revise_existing_scene(revision_id_str: str) -> str:
    cached = load_checkpoint(workdir_for(revision_id_str), "revise_scene_best")
    return _json(cached) if cached is not None else "null"


def _render_error_text(data: dict[str, Any]) -> str:
    error = data.get("error") or {}
    code = error.get("code") or "render_failed"
    scene_line = error.get("scene_line") or ""
    message = str(error.get("message") or data.get("state") or "render failed")
    prefix = f"{code} ({scene_line})" if scene_line else str(code)
    return f"{prefix}: {message}"


@DBOS.step(name="creative.revise.script_checks", preemptible=True)
async def step_revise_script_checks(revision_id_str: str, script_out_json: str) -> str:
    """The deterministic script checks a first production runs while writing,
    over the WHOLE revised script.

    A revision keeps unchanged lines and never checks them, so a clause the
    base script repeated survived every revision (seen live 2026-12-19: the
    round-2 script said "..., but they differ in how they gate." and then
    "But they differ in how they gate."). The repeated clause is repaired as a
    minimal edit BEFORE narration records the script, and the repair is
    recorded for the change_summary. A script with no fault comes back
    untouched; the step is checkpointed, so a restart never repairs twice.
    """
    workdir = workdir_for(revision_id_str)
    cached = load_checkpoint(workdir, "revise_script_checks")
    if cached is not None:
        return _json(cached)
    hooks.record_marker("revise.script_checks", {"revision_id": revision_id_str})
    hooks.maybe_pause("revise.script_checks")
    script_out = json.loads(script_out_json)
    screen = ScreenScript.model_validate(script_out["screen"])
    new_screen, repairs = repair_repeated_clauses(screen)
    payload = dict(script_out)
    if repairs:
        payload["screen"] = new_screen.model_dump(mode="json")
        payload["script_repairs"] = repairs
    save_checkpoint(workdir, "revise_script_checks", payload)
    return _json(payload)


def _claim_texts(start: dict[str, Any], screen: ScreenScript) -> list[str]:
    """The cited claims' texts: the screen-number check's stated numbers."""
    ledger = (start.get("input") or {}).get("claims") or {}
    cited = {claim_id for line in screen.lines for claim_id in line.claim_ids}
    return [
        f"{claim.get('text', '')} {claim.get('quote') or ''}"
        for claim_id, claim in ledger.items()
        if claim_id in cited
    ]


@DBOS.step(name="creative.revise.preview_checks", preemptible=True)
async def step_revise_preview_checks(
    revision_id_str: str,
    start_json: str,
    timing_json: str,
    screen_json: str,
    preview_json: str,
    code: str,
) -> str:
    """The checks a first production runs on every preview, on the revise
    preview too, BEFORE the final render: the static-picture facts (an empty
    picture caught here can still be corrected), the deterministic screen-number
    check and the screen words/language check. Checkpointed per scene code, so
    a restart does not pay for the model calls twice."""
    workdir = workdir_for(revision_id_str)
    code_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()[:12]
    checkpoint_name = f"revise_preview_checks_{code_hash}"
    cached = load_checkpoint(workdir, checkpoint_name)
    if cached is not None:
        return _json(cached)
    hooks.record_marker("revise.preview_checks", {"revision_id": revision_id_str})
    hooks.maybe_pause("revise.preview_checks")
    start = json.loads(start_json)
    timing = json.loads(timing_json)
    screen = ScreenScript.model_validate(json.loads(screen_json))
    preview = json.loads(preview_json)
    report: dict[str, Any] = {}
    report_path = Path(preview.get("out_dir") or "") / "report.json"
    if report_path.is_file():
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except ValueError:
            report = {}
    sentences = sentence_frames(timing, screen)
    static_facts = await asyncio.to_thread(preview_static_facts, preview, timing, screen)
    number_facts = screen_number_facts(
        report, scene_ts=code, sentences=sentences, claim_texts=_claim_texts(start, screen)
    )
    words_out = await _scene_screen_words(
        workdir, f"revise_screen_words_{code_hash}", report, sentences
    )
    payload = {
        "static_facts": static_facts,
        "word_facts": [
            *spoken_words_not_shown(report, sentences),
            *number_facts,
            *list(words_out.get("lines") or []),
        ],
        "usages": list(words_out.get("usages") or []),
    }
    save_checkpoint(workdir, checkpoint_name, payload)
    return _json(payload)


@DBOS.step(name="creative.revise.scene_correction", preemptible=True)
async def step_revise_scene_correction(
    revision_id_str: str,
    timing_json: str,
    script_out_json: str,
    code: str,
    plan: str,
    facts_json: str,
) -> str:
    """The ONE correction a first production gives the chosen version, fed the
    preview's measured facts (static picture, wrong or missing screen words,
    fabricated numbers). The words-only revise path had no preview checks at
    all, so the live round-2 revision kept an empty picture through the final
    render; the corrected code goes back through the preview loop."""
    hooks.record_marker("revise.scene_correction", {"revision_id": revision_id_str})
    hooks.maybe_pause("revise.scene_correction")
    facts = json.loads(facts_json)
    edited = await _scene_edit(
        workdir_for(revision_id_str),
        "revise_scene_correction",
        timing_json,
        script_out_json,
        code,
        plan,
        [],
        list(facts.get("word_facts") or []),
        [],
        [],
        [],
        [],
        static_facts=list(facts.get("static_facts") or []),
    )
    return _json(edited)


def _revise_word_warning_check(word_facts: list[str]) -> dict[str, Any] | None:
    """The preview findings the one correction could not fix stay a visible
    warning (ADR 0007), like the scene_words check of a first production; a
    static picture that remains is named by the final_frames check itself."""
    if not word_facts:
        return None
    return {
        "code": "scene_words",
        "label": "Words on screen",
        "status": "warn",
        "detail": "; ".join(word_facts)[:800],
    }


async def _drive_revise(
    project_id_str: str,
    base_revision_id_str: str,
    revision_id_str: str,
    run_id_str: str | None,
    note: str | None,
) -> dict[str, Any]:
    from studio.production.creative.state import plain_failure_reason

    start_json = await step_start_revise(
        project_id_str, base_revision_id_str, revision_id_str, run_id_str, note
    )
    start = json.loads(start_json)
    revision_id_str = str(start["input"]["revision_id"])
    script_out_json = await step_revise_script(revision_id_str, start_json)
    # A revision keeps unchanged lines and never checks them, so the whole
    # revised script gets the deterministic script checks (a repeated clause is
    # repaired as a minimal edit) BEFORE narration records it.
    script_out_json = await step_revise_script_checks(revision_id_str, script_out_json)
    narration_json = await step_revise_narrate(revision_id_str, start_json, script_out_json)
    narration_data = json.loads(narration_json)
    # A reworded sentence makes the reworded script the revision's script:
    # timing, remark plan, scene, captions and checks read it from here on.
    if narration_data.get("script_out"):
        script_out_json = _json(narration_data["script_out"])
    timing_json = await step_revise_time(
        revision_id_str, start_json, script_out_json, narration_json
    )
    timing = json.loads(timing_json)
    screen_json = _json(json.loads(script_out_json)["screen"])
    remark_plan_json = await step_revise_remark_plan(
        revision_id_str, start_json, script_out_json, timing_json
    )
    remark_plan = json.loads(remark_plan_json)
    scene_usages: list[dict[str, Any]] = []
    preview_word_facts: list[str] = []
    cached_scene = json.loads(await step_revise_existing_scene(revision_id_str))
    if cached_scene is not None:
        scene = cached_scene
    else:
        if remark_plan.get("picture_requests"):
            # A picture remark rebuilds the scene with the whole scene method (ADR 0020).
            initial = json.loads(
                await step_revise_scene_method(
                    revision_id_str,
                    start_json,
                    timing_json,
                    script_out_json,
                    remark_plan_json,
                )
            )
            scene_usages.extend(initial.get("usages") or [])
            method_scene = {
                "judge": initial.get("judge"),
                "remark_checks": initial.get("remark_checks"),
                "rounds": initial.get("rounds") or [],
                "method_attempts": initial.get("attempts") or [],
            }
        else:
            # Words-only remarks keep today's path: the remark edit of the plan and code.
            initial = json.loads(
                await step_revise_scene_initial(
                    revision_id_str, start_json, timing_json, script_out_json
                )
            )
            scene_usages.append(initial["usage"])
            method_scene = {}
        code = str(initial["code"])
        scene_plan = str(initial.get("plan", ""))
        # The picture path rebuilds the scene with the whole scene method, which
        # runs the screen-word, screen-number and static-picture checks and the
        # one correction inside it; the words-only path runs them below, on the
        # preview, before the final render.
        words_only = not remark_plan.get("picture_requests")
        fix_rounds = 0
        picture_started = time.monotonic()
        attempts: list[dict[str, Any]] = []
        checks_done = 0
        while True:
            preview_json = await step_render_preview(
                revision_id_str,
                timing_json,
                screen_json,
                code,
                "revise.preview",
            )
            preview = json.loads(preview_json)
            if preview["state"] != "done":
                error_text = _render_error_text(preview)
                if (
                    fix_rounds >= MAX_SCENE_FIX_ROUNDS
                    or time.monotonic() - picture_started >= 720.0
                ):
                    raise RuntimeError(
                        f"The edited scene still fails after {MAX_SCENE_FIX_ROUNDS} "
                        f"error-fix rounds: {error_text}"
                    )
                fix_rounds += 1
                fixed = json.loads(
                    await step_revise_scene_fix_error(
                        revision_id_str,
                        start_json,
                        timing_json,
                        script_out_json,
                        code,
                        error_text,
                        fix_rounds,
                    )
                )
                scene_usages.append(fixed["usage"])
                code = str(fixed["code"])
                attempts.append({"round": fix_rounds, "fixed_error": True})
                continue
            if words_only:
                # The checks a first production runs on every preview, before
                # the final render: an empty picture caught here can still be
                # corrected. One correction round, like the scene method's; a
                # finding that remains stays a visible warning (ADR 0007).
                facts = json.loads(
                    await step_revise_preview_checks(
                        revision_id_str,
                        start_json,
                        timing_json,
                        screen_json,
                        preview_json,
                        code,
                    )
                )
                found_static = list(facts.get("static_facts") or [])
                found_words = list(facts.get("word_facts") or [])
                if (found_static or found_words) and checks_done == 0:
                    checks_done = 1
                    corrected = json.loads(
                        await step_revise_scene_correction(
                            revision_id_str,
                            timing_json,
                            script_out_json,
                            code,
                            scene_plan,
                            _json(facts),
                        )
                    )
                    scene_usages.append(corrected["usage"])
                    code = str(corrected["code"])
                    attempts.append(
                        {
                            "round": fix_rounds,
                            "corrected": True,
                            "static_findings": len(found_static),
                            "word_findings": len(found_words),
                        }
                    )
                    continue
                if found_static or found_words:
                    preview_word_facts = found_words
            attempts.append(
                {
                    "round": fix_rounds,
                    "layout_problem_count": len(preview.get("layout_problems") or []),
                }
            )
            break
        scene = {
            "code": code,
            "plan": str(initial.get("plan", "")),
            "attempts": attempts,
            **method_scene,
        }
    scene_json = await step_revise_scene_save(revision_id_str, start_json, _json(scene))
    scene = json.loads(scene_json)
    final_json = await step_render_final(
        revision_id_str,
        timing_json,
        screen_json,
        str(scene["code"]),
        "revise_final_render",
        "revise.final_render",
    )
    final_data = json.loads(final_json)
    if final_data["state"] != "done":
        raise RuntimeError("Final render failed: " + _render_error_text(final_data))
    compare_json = await step_revise_compare(
        revision_id_str,
        base_revision_id_str,
        start_json,
        timing_json,
        final_json,
        remark_plan_json,
        script_out_json,
    )
    compare = json.loads(compare_json)
    sanity_json = await step_final_sanity(
        revision_id_str,
        int(timing["duration_ms"]),
        final_json,
        "revise.final_sanity",
        timing_json,
        screen_json,
    )
    sanity = json.loads(sanity_json)
    extra_checks = [
        compare["comparison_check"],
        sanity["check"],
        caption_timing_warning(list(timing.get("caption_violations") or [])),
        *_reworded_warning_checks(list(narration_data.get("reworded") or [])),
    ]
    word_check = _revise_word_warning_check(preview_word_facts)
    if word_check is not None:
        extra_checks.append(word_check)
    checks_json = await step_checks(
        revision_id_str,
        _json(start["input"]),
        screen_json,
        narration_json,
        timing_json,
        final_json,
        _json(extra_checks),
        "revise.checks",
        _json((start.get("guidance") or {}).get("glossary") or {}),
    )
    checks_data = json.loads(checks_json)
    if checks_data.get("failed"):
        rows = [CheckRow(**row) for row in checks_data["checks"]]
        await asyncio.to_thread(
            save_failed_checks, database_url(), uuid.UUID(revision_id_str), rows
        )
        raise RuntimeError(plain_failure_reason(rows))
    script_data = json.loads(script_out_json)
    manifest_extra = {
        "source_revision_ids": [base_revision_id_str],
        "change_requests": compare["requests"],
        "outcomes": compare["outcomes"],
        "usages": list(script_data.get("usages") or [])
        + scene_usages
        + list(compare.get("usages") or []),
        "attempts": scene.get("attempts") or [],
        "scene_plan": scene.get("plan", ""),
        "revise": True,
    }
    if scene.get("remark_checks") is not None:
        manifest_extra["remark_checks"] = scene["remark_checks"]
    if scene.get("judge") is not None:
        manifest_extra["judge"] = scene["judge"]
    stored_json = await step_store_revision(
        revision_id_str,
        _json(start["input"]),
        screen_json,
        narration_json,
        timing_json,
        final_json,
        checks_json,
        str(scene["code"]),
        "[]",
        _json(manifest_extra),
        _json(sanity.get("frame_paths") or []),
        "revise.store",
    )
    await step_pick_first(project_id_str, revision_id_str, "revise.pick")
    return json.loads(stored_json)


@DBOS.workflow()
async def start_revise(
    project_id_str: str,
    revision_id_str: str,
    run_id_str: str | None = None,
    note: str | None = None,
    outbox_id_str: str | None = None,
) -> str:
    """Revise a ready revision from remarks/notes; the old revision is untouched."""
    hooks.record_marker("workflow.start_revise", {"revision_id": revision_id_str})
    new_revision_id = revise_revision_id(revision_id_str, run_id_str, note)
    try:
        result = await _drive_revise(
            project_id_str, revision_id_str, new_revision_id, run_id_str, note
        )
        await step_finish_run(outbox_id_str, run_id_str)
        return _json({"status": "ready", "revision_id": new_revision_id, **result})
    except Exception as exc:  # noqa: BLE001
        reason = _error_text(exc)
        await step_mark_failed(new_revision_id, reason, "Failed to finish the revised video")
        try:
            await step_pick_first(project_id_str, new_revision_id)
        except Exception:
            pass
        await step_abandon_run(outbox_id_str, run_id_str)
        return _json({"status": "failed", "revision_id": new_revision_id, "error": reason})


@DBOS.step(name="creative.retry.mode", preemptible=True)
async def step_retry_mode(revision_id_str: str) -> str:
    workdir = workdir_for(revision_id_str)
    mode = load_checkpoint(workdir, "mode")
    if mode is not None:
        return _json(mode)
    eng = get_sync_engine(database_url())
    with eng.connect() as conn:
        row = (
            conn.execute(
                text("SELECT * FROM revision WHERE id = :rid"),
                {"rid": uuid.UUID(revision_id_str)},
            )
            .mappings()
            .first()
        )
        parent = list(row["parent_ids"] or []) if row is not None else []
        has_requests = conn.execute(
            text(
                "SELECT count(*) FROM artifact WHERE revision_id = :rid "
                "AND kind IN ('change_requests', 'revision_compare')"
            ),
            {"rid": uuid.UUID(revision_id_str)},
        ).scalar_one()
    if row is None:
        return _json({"kind": "missing"})
    if parent and (has_requests or len(parent) == 1):
        return _json(
            {
                "kind": "revise",
                "base_revision_id": str(parent[0]),
                "project_id": str(row["project_id"]),
                "run_id": None,
                "note": row["cause_quote"],
            }
        )
    return _json(
        {
            "kind": "produce",
            "project_id": str(row["project_id"]),
            "candidate_id": str(row["candidate_id"]),
            "run_id": None,
        }
    )


@DBOS.workflow()
async def retry_revision(revision_id_str: str, outbox_id_str: str | None = None) -> str:
    """Continue a failed revision from its saved checkpoints/work."""
    hooks.record_marker("workflow.retry_revision", {"revision_id": revision_id_str})
    try:
        mode = json.loads(await step_retry_mode(revision_id_str))
        if mode.get("kind") == "missing":
            await step_abandon_run(outbox_id_str, None)
            return _json({"status": "failed", "error": "revision not found"})
        if mode.get("kind") == "revise":
            result = await _drive_revise(
                str(mode["project_id"]),
                str(mode["base_revision_id"]),
                revision_id_str,
                mode.get("run_id"),
                mode.get("note"),
            )
        else:
            from studio.production.creative.workflows_produce import _drive_produce

            result = await _drive_produce(
                str(mode["project_id"]),
                str(mode["candidate_id"]),
                revision_id_str,
                mode.get("run_id"),
            )
        await step_finish_run(outbox_id_str, mode.get("run_id"))
        return _json({"status": "ready", "revision_id": revision_id_str, **result})
    except Exception as exc:  # noqa: BLE001
        reason = _error_text(exc)
        await step_mark_failed(revision_id_str, reason, "Retry failed with a reason")
        await step_abandon_run(outbox_id_str, None)
        return _json({"status": "failed", "revision_id": revision_id_str, "error": reason})
