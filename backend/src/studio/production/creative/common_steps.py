"""Shared helpers and durable render/check/store steps for both workflows."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from pathlib import Path
from typing import Any

from dbos import DBOS

from studio.db import make_engine, make_session_factory
from studio.director.config import RuntimeModels, load_runtime_config
from studio.director.db_ops import mark_outbox_state
from studio.director.db_work import update_run_state
from studio.production.creative import hooks
from studio.production.creative.config import (
    creative_settings,
    final_deadline_s,
    override,
    preview_deadline_s,
    render_poll_interval_s,
    renderer_spool,
    work_root,
)
from studio.production.creative.db import (
    VISUAL_REVIEW_KIND,
    save_creative_artifact,
    save_manifest_artifact,
    save_scene_source_artifact,
    save_segment_artifacts,
)
from studio.production.creative.scene import (
    blown_out_frames,
    extract_mp4_frames,
    final_mp4_sanity,
    make_phone_copies,
)
from studio.production.creative.schemas import ScreenScript
from studio.production.creative.select import maybe_pick_watch_first
from studio.production.creative.state import (
    check_dicts,
    check_rows_from_items,
    cited_claim_ids,
    cue_rows,
    scene_rows,
    script_from_screen,
    script_rows,
    voice_from_script,
)
from studio.production.creative.static_stretch import static_stretch_detail, static_stretch_runs
from studio.production.media import FinalInput, check, render, store
from studio.production.media.render import RenderOutcome
from studio.production.media.script import CheckRow, ClaimInfo
from studio.voice.captions import Cue, export_srt, export_vtt
from studio.voice.client import InferenceClient
from studio.voice.glossary import Glossary, glossary_with_overrides, load_default_glossary

logger = logging.getLogger(__name__)


def models_config() -> RuntimeModels:
    cfg = creative_settings()
    models_cfg, _limits = load_runtime_config(cfg)
    return models_cfg


def database_url() -> str:
    return str(creative_settings().database_url)


def run_glossary(start: dict[str, Any] | None) -> Glossary:
    """The default glossary with the run's guidance snapshot merged on top.

    The owner's accepted pronunciation entries win over the shipped ones.
    The snapshot was read once at the run's start step and stored in its
    output, so a restart speaks the same way as the run before it.
    """
    snapshot = (start or {}).get("guidance") or {}
    overrides = snapshot.get("glossary") or {}
    base = load_default_glossary()
    if not overrides:
        return base
    return glossary_with_overrides(base, overrides)


def media_dir() -> Path:
    return Path(creative_settings().media_dir)


def workdir_for(revision_id: str) -> Path:
    return work_root() / revision_id


def make_client(models_cfg: RuntimeModels) -> Any:
    factory = override("client_factory")
    if factory is not None:
        return factory(models_cfg)
    if not models_cfg.base_url:
        raise RuntimeError("Inference base URL is not configured for production")
    return InferenceClient(
        models_cfg.base_url,
        api_key=models_cfg.api_key,
        timeout_s=300.0,
        connect_timeout_s=15.0,
        max_retries=2,
    )


async def close_client(client: Any) -> None:
    aclose = getattr(client, "aclose", None)
    if aclose is not None:
        await aclose()


def outcome_json(outcome: RenderOutcome) -> dict[str, Any]:
    data = outcome.result.model_dump(mode="json")
    data["out_dir"] = str(outcome.out_dir)
    data["input_sha256"] = outcome.input_sha256
    data["video_sha256"] = outcome.result.video_sha256
    return data


def _preview_payload(data: dict[str, Any], times: list[int]) -> list[dict[str, Any]]:
    out_dir = Path(data["out_dir"])
    frames = list((data.get("outputs") or {}).get("frames") or [])
    return [
        {"rel": str(rel), "at_ms": int(at_ms), "full_path": str(out_dir / str(rel))}
        for rel, at_ms in zip(frames, times, strict=False)
    ]


def finish_run(outbox_id: str | None, run_id: str | None) -> None:
    mark_outbox_state(database_url(), outbox_id, "done")
    if run_id:
        update_run_state(database_url(), run_id=uuid.UUID(run_id), state="done")


def abandon_run(outbox_id: str | None, run_id: str | None) -> None:
    mark_outbox_state(database_url(), outbox_id, "failed")
    if run_id:
        update_run_state(database_url(), run_id=uuid.UUID(run_id), state="failed")


@DBOS.step(name="creative.render.preview", preemptible=True)
async def step_render_preview(
    revision_id_str: str,
    timing_json: str,
    screen_json: str,
    scene_code: str,
    marker: str = "creative.preview",
) -> str:
    hooks.record_marker(marker, {"revision_id": revision_id_str})
    hooks.maybe_pause(marker)
    timing = json.loads(timing_json)
    screen = ScreenScript.model_validate(json.loads(screen_json))
    job = build_job_here(timing, screen, mode="preview")
    outcome = await render(
        job,
        "preview",
        scene_code=scene_code,
        narration_path=timing["narration_path"],
        spool=renderer_spool(),
        deadline_s=preview_deadline_s(),
        poll_interval_s=render_poll_interval_s(),
    )
    data = outcome_json(outcome)
    times = list(job.frames_ms or [])
    if data["state"] == "done":
        await asyncio.to_thread(
            make_phone_copies,
            Path(data["out_dir"]),
            list((data.get("outputs") or {}).get("frames") or []),
            times,
        )
    data["preview_frames"] = _preview_payload(data, times)
    return json.dumps(data, ensure_ascii=False)


def build_job_here(timing: dict[str, Any], screen: ScreenScript, *, mode: str):
    from studio.production.creative.scene import build_render_job

    return build_render_job(timing, screen, mode=mode)


@DBOS.step(name="creative.render.final", preemptible=True)
async def step_render_final(
    revision_id_str: str,
    timing_json: str,
    screen_json: str,
    scene_code: str,
    checkpoint_name: str,
    marker: str = "creative.final_render",
) -> str:
    from studio.production.creative.state import load_checkpoint, save_checkpoint

    workdir = workdir_for(revision_id_str)
    cached = load_checkpoint(workdir, checkpoint_name)
    if cached is not None and cached.get("state") == "done":
        return json.dumps(cached, ensure_ascii=False)
    hooks.record_marker(marker, {"revision_id": revision_id_str})
    hooks.maybe_pause(marker)
    timing = json.loads(timing_json)
    screen = ScreenScript.model_validate(json.loads(screen_json))
    job = build_job_here(timing, screen, mode="final")
    outcome = await render(
        job,
        "final",
        scene_code=scene_code,
        narration_path=timing["narration_path"],
        spool=renderer_spool(),
        deadline_s=final_deadline_s(int(timing["duration_ms"])),
        poll_interval_s=render_poll_interval_s(),
    )
    data = outcome_json(outcome)
    if data["state"] == "done":
        save_checkpoint(workdir, checkpoint_name, data)
    return json.dumps(data, ensure_ascii=False)


@DBOS.step(name="creative.final_sanity", preemptible=True)
async def step_final_sanity(
    revision_id_str: str,
    duration_ms: int,
    final_json: str,
    marker: str = "creative.final_sanity",
    timing_json: str = "{}",
    screen_json: str = "{}",
) -> str:
    hooks.record_marker(marker, {"revision_id": revision_id_str})
    hooks.maybe_pause(marker)
    final_data = json.loads(final_json)
    out_dir = Path(final_data["out_dir"])
    video_path = out_dir / "video.mp4"
    workdir = workdir_for(revision_id_str)
    fn = override("final_sanity")
    if fn is not None:
        result = fn(video_path, duration_ms, workdir, final_data)
        if hasattr(result, "__await__"):
            result = await result
        payload = dict(result)
        return json.dumps(payload, ensure_ascii=False)
    frames_dir = workdir / "final_frames"
    frames = await asyncio.to_thread(extract_mp4_frames, video_path, duration_ms, frames_dir)
    sanity = await asyncio.to_thread(final_mp4_sanity, video_path, duration_ms)
    blown_out = await asyncio.to_thread(
        blown_out_frames, [str(path) for path in frames], duration_ms
    )
    sanity["blown_out_regions"] = blown_out
    # The picture must not sit unchanged while the narration moves on: sample the
    # real MP4 outside the caption band and name the sentences a static stretch
    # covers (the renderer's own motion fingerprint cannot see it: the changing
    # caption keeps the composited fingerprint changing). A static picture warns,
    # never fails (ADR 0007); a check failure never breaks the step.
    static_runs: list[dict[str, Any]] = []
    static_detail = ""
    try:
        timing_for_sanity = json.loads(timing_json or "{}")
        if timing_for_sanity:
            try:
                screen_for_sanity: ScreenScript | None = ScreenScript.model_validate(
                    json.loads(screen_json or "{}")
                )
            except ValueError:
                screen_for_sanity = None
            static_runs = await asyncio.to_thread(
                static_stretch_runs,
                video_path,
                duration_ms,
                timing_for_sanity,
                screen_for_sanity,
            )
    except Exception as exc:  # noqa: BLE001 - the static check never breaks the step
        logger.warning("static stretch check failed (%s)", str(exc)[:200])
        static_runs = []
    if static_runs:
        static_detail = static_stretch_detail(static_runs)
    sanity["static_stretches"] = static_runs
    if sanity.get("black_hard_fail"):
        status = "fail"
        start_s = int(sanity.get("black_start_ms", 0))
        detail = (
            f"the picture is blank/black for {sanity.get('black_duration_ms', 0) / 1000:.1f} s "
            f"starting at {start_s // 60000}:{(start_s // 1000) % 60:02d} "
            "(hard limit is 1.5 s)"
        )
    elif blown_out:
        # A large flat near-white region is a blown-out material or highlight, not a black-out;
        # it warns instead of failing (ADR 0007: integrity checks name the defect, the owner
        # decides). Text and labels stay small and below the near-white threshold.
        status = "warn"
        parts = [
            f"{region['fraction'] * 100:.1f}% of the frame near-pure white at "
            f"{_clock(int(region['time_ms']))}"
            for region in blown_out
        ]
        detail = "large blown-out (near-pure white) region — " + "; ".join(parts)
        if static_detail:
            detail += "; " + static_detail
    elif static_detail:
        # A picture that never changes while the narration moves on is a warning,
        # never a rejection (ADR 0007): the check names the stretch and the
        # sentences it covers; the owner decides.
        status = "warn"
        detail = static_detail
    elif sanity.get("warning"):
        status = "warn"
        detail = str(sanity["warning"])
    else:
        status = "pass"
        detail = (
            f"{len(frames)} frames sampled across the whole MP4; "
            f"minimum luma {sanity['min_luma']} over {sanity['distinct_frames']} "
            "distinct images"
        )
    check_dict = {
        "code": "final_frames",
        "label": "Final MP4 frames",
        "status": status,
        "detail": detail,
    }
    return json.dumps(
        {
            "check": check_dict,
            "frame_paths": [str(path) for path in frames],
            "sanity": sanity,
        },
        ensure_ascii=False,
    )


@DBOS.step(name="creative.pick_first", preemptible=True)
async def step_pick_first(
    project_id_str: str, revision_id_str: str, marker: str = "creative.pick"
) -> str:
    hooks.record_marker(marker, {"revision_id": revision_id_str})
    hooks.maybe_pause(marker)
    try:
        result = await maybe_pick_watch_first(
            database_url(),
            uuid.UUID(project_id_str),
            media_dir(),
            models_config(),
        )
        return json.dumps(result, ensure_ascii=False, default=str)
    except Exception as exc:  # selection must never break a ready candidate
        return json.dumps({"picked": False, "error": str(exc)[:400]}, ensure_ascii=False)


_LAYOUT_PHRASES = {
    "text_too_small": "text is smaller than 34 px",
    "text_outside_safe_area": "text is outside the safe area",
    "text_overlaps_text": "two texts overlap",
    "text_overlaps_caption": "text overlaps a caption",
    "label_covered_by_geometry": "a label covers a box",
    "label_crossed_by_arrow": "an arrow crosses a label",
    "label_nearer_other_object": "a label sits nearer another object",
    "contrast_below_4_5": "text contrast is below 4.5",
    "no_motion_over_6s": "nothing changes for more than 6 seconds",
}


def _clock(ms: int) -> str:
    return f"{ms // 60000}:{(ms // 1000) % 60:02d}"


def _layout_warning_detail(problems: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    seen: set[tuple[str, str]] = set()
    for problem in problems:
        code = str(problem.get("code", "layout_problem"))
        item = str(problem.get("item", ""))
        key = (code, item)
        if key in seen:
            continue
        seen.add(key)
        phrase = _LAYOUT_PHRASES.get(code, str(problem.get("message", code)))
        frame = int(problem.get("frame", 0))
        if frame < 0:
            parts.append(
                f"At no single time: {phrase}" if False else phrase[0:1].upper() + phrase[1:]
            )
        else:
            at_ms = int(round(frame * 1000 / 30))
            parts.append(f"At {_clock(at_ms)} {phrase}")
    if len(parts) > 8:
        parts = parts[:8] + [f"and {len(parts) - 8} more"]
    return "; ".join(parts) or "layout warnings were reported"


@DBOS.step(name="creative.checks", preemptible=True)
async def step_checks(
    revision_id_str: str,
    input_json: str,
    screen_json: str,
    narration_json: str,
    timing_json: str,
    final_json: str,
    extra_checks_json: str,
    marker: str = "creative.checks",
    guidance_glossary_json: str = "{}",
) -> str:
    from studio.production.media.render import RenderResult

    hooks.record_marker(marker, {"revision_id": revision_id_str})
    hooks.maybe_pause(marker)
    from studio.production.creative.db import transition_revision

    await asyncio.to_thread(
        transition_revision,
        database_url(),
        uuid.UUID(revision_id_str),
        "checking",
        detail="Running final checks",
        progress=0.85,
    )
    input_data = json.loads(input_json)
    screen = json.loads(screen_json)
    timing = json.loads(timing_json)
    final_data = json.loads(final_json)
    voice = voice_from_script({"voice": input_data.get("revision", {}).get("voice", {})})
    script = script_from_screen(screen, voice)
    cues = cue_rows(timing)
    cited = cited_claim_ids(screen)
    ledger = input_data.get("claims", {})
    claims = [
        ClaimInfo(
            id=cid,
            status=str(ledger[cid].get("status", "assumed")),
            text=str(ledger[cid].get("text", "")),
        )
        for cid in cited
        if cid in ledger
    ]
    final_input = FinalInput(
        video_path=Path(final_data["out_dir"]) / "video.mp4",
        narration_path=Path(timing["narration_path"]),
        render_result=RenderResult.model_validate(final_data),
        script=script,
        cues=cues,
        claims=claims,
        voice=voice,
    )
    fn = override("checks")
    if fn is not None:
        items = fn(final_input, input_data)
        if hasattr(items, "__await__"):
            items = await items
    else:
        client = make_client(models_config())
        try:
            items = await check(
                final_input,
                client=client,
                # The narration was spoken with the owner's entries: check it against the same list.
                glossary=run_glossary(
                    {"guidance": {"glossary": json.loads(guidance_glossary_json)}}
                ),
            )
        finally:
            await close_client(client)
    rows = check_rows_from_items(list(items))
    hard_codes = {"format", "duration", "words", "captions", "caption_text", "final_frames"}
    normalised: list[CheckRow] = []
    for row in rows:
        if row.code == "layout":
            layout_problems = list(final_data.get("layout_problems") or [])
            if layout_problems:
                normalised.append(
                    CheckRow(
                        code="layout",
                        label="Layout warnings",
                        status="warn",
                        detail=_layout_warning_detail(layout_problems),
                    )
                )
            else:
                normalised.append(row)
        elif row.status == "fail" and row.code not in hard_codes:
            normalised.append(row.model_copy(update={"status": "warn"}))
        else:
            normalised.append(row)
    rows = normalised
    for extra in json.loads(extra_checks_json or "[]"):
        rows.append(CheckRow(**extra))
    failed = [row for row in rows if row.status == "fail"]
    return json.dumps(
        {
            "checks": check_dicts(rows),
            "failed": bool(failed),
            "failure_codes": [row.code for row in failed],
        },
        ensure_ascii=False,
    )


def _select_frames(out_dir: Path, final_frames: list[str], outputs: dict[str, Any]) -> list[Path]:
    if final_frames and all(Path(path).is_file() for path in final_frames):
        return [Path(path) for path in final_frames]
    return [out_dir / rel for rel in outputs.get("frames", [])]


def _check_plain_failure(rows: list[CheckRow]) -> str:
    parts = [f"{row.label} failed: {row.detail}" for row in rows if row.status == "fail"][:3]
    return "; ".join(parts) or "checks failed"


#: Text of a render failure that says the renderer itself was unreachable (no
#: answer, refused connection, unwritable spool) - nothing about the video.
_RENDERER_UNREACHABLE_MARKERS = (
    "was not picked up",  # RenderDeadlineError: no renderer activity in the spool
    "did not finish within",  # legacy RenderDeadlineError wording
    "connection refused",
    "connection reset",
    "network error",
    "network is unreachable",
    "permission denied",
    "operation not permitted",
    "read-only file system",
    "no renderer",
)

#: Text of a render failure that says the renderer took the job and then went
#: slow/silent (RenderTooSlowError) - the renderer was reachable, the job was
#: just slower than the wait allowed.
_RENDERER_SLOW_MARKERS = ("was too slow",)


def renderer_slow_summary(errors: list[str | None]) -> str | None:
    """The plain reason when every render failure is a too-slow renderer.

    A job the renderer picked up and then stopped making progress says the
    renderer was reachable but slow: the owner should read "The renderer was
    too slow (no progress for N min)", not "could not be reached" and not a
    scene problem. Returns None when any failure looks like a real scene
    problem (compile errors, layout, ...) or an unreachable renderer, so the
    caller keeps its other reasons.
    """
    real = [str(error).strip() for error in errors if error and str(error).strip()]
    if not real:
        return None
    for error in real:
        lowered = error.lower()
        if not any(marker in lowered for marker in _RENDERER_SLOW_MARKERS):
            return None
    return real[0][:300]


def renderer_unreachable_summary(errors: list[str | None]) -> str | None:
    """The plain reason when every render failure is an unreachable renderer.

    Lines that failed because the renderer did not answer, refused the
    connection or could not write the spool say nothing about the video: the
    whole failure is the renderer. Returns None when any failure looks like a
    real scene problem (compile errors, layout, ...), so the caller keeps its
    detailed reason.
    """
    real = [str(error).strip() for error in errors if error and str(error).strip()]
    if not real:
        return None
    for error in real:
        lowered = error.lower()
        if not any(marker in lowered for marker in _RENDERER_UNREACHABLE_MARKERS):
            return None
    return f"The renderer could not be reached: {real[0][:300]}"


@DBOS.step(name="creative.store", preemptible=True)
async def step_store_revision(
    revision_id_str: str,
    input_json: str,
    screen_json: str,
    narration_json: str,
    timing_json: str,
    final_json: str,
    checks_json: str,
    scene_code: str,
    findings_json: str,
    manifest_extra_json: str,
    frame_paths_json: str,
    marker: str = "creative.store",
) -> str:
    hooks.record_marker(marker, {"revision_id": revision_id_str})
    hooks.maybe_pause(marker)
    input_data = json.loads(input_json)
    screen = json.loads(screen_json)
    narration = json.loads(narration_json)
    timing = json.loads(timing_json)
    final_data = json.loads(final_json)
    findings = json.loads(findings_json or "[]")
    ring = json.loads(checks_json)
    check_rows = [CheckRow(**row) for row in ring["checks"]]
    failed_rows = [row for row in check_rows if row.status == "fail"]
    if failed_rows:
        raise RuntimeError(_check_plain_failure(failed_rows))
    voice = voice_from_script({"voice": input_data.get("revision", {}).get("voice", {})})
    out_dir = Path(final_data["out_dir"])
    final_frames = json.loads(frame_paths_json or "[]")
    frames = await asyncio.to_thread(
        _select_frames, out_dir, final_frames, (final_data.get("outputs") or {})
    )
    cues_obj = [
        Cue(
            index=int(cue["index"]),
            start_s=int(cue["start_ms"]) / 1000.0,
            end_s=int(cue["end_ms"]) / 1000.0,
            lines=tuple(cue["lines"]),
        )
        for cue in timing["cues"]
    ]
    from studio.production.media.store import ArtifactBundle, RevisionContent

    content = RevisionContent(
        # The video's own title (the candidate), not the project's: the screen
        # script's title is the topic the writer was given (seen 2026-12-18: four
        # videos all stored as "Lookup tables in DeepSeek and Qwen models").
        title=str(input_data.get("candidate_title") or screen["title"]),
        mental_object=dict(input_data.get("mental_object") or {}),
        script_rows=script_rows(screen, narration, timing),
        scene_rows=scene_rows(screen, timing),
        cue_rows=cue_rows(timing),
        claim_ids=cited_claim_ids(screen),
        voice=voice,
        checks=check_rows,
        duration_ms=int(timing["duration_ms"]),
        render_sha256=str(final_data.get("video_sha256") or ""),
        script_text=" ".join(line["text"] for line in screen["lines"]),
    )
    bundle = ArtifactBundle(
        video_path=out_dir / "video.mp4",
        poster_path=out_dir / "poster.png",
        narration_path=Path(timing["narration_path"]),
        srt=export_srt(cues_obj),
        vtt=export_vtt(cues_obj),
        frame_paths=frames,
    )
    settings = creative_settings()
    mdir = Path(settings.media_dir)
    engine = make_engine(settings.database_url)
    factory = make_session_factory(engine)
    try:
        async with factory() as session:
            summary = await store(
                session,
                uuid.UUID(revision_id_str),
                content,
                bundle,
                media_dir=mdir,
            )
            await session.commit()
    finally:
        await engine.dispose()
    from studio.production.creative.db import refresh_project_status_line

    # The project's status line must not keep saying "Producing the videos
    # from the research treatments" once this finished video settles it.
    await asyncio.to_thread(
        refresh_project_status_line,
        database_url(),
        uuid.UUID(str(input_data["project_id"])),
    )
    await asyncio.to_thread(
        _save_revision_extras,
        revision_id_str,
        input_data,
        screen,
        narration,
        timing,
        scene_code,
        findings,
        json.loads(manifest_extra_json or "{}"),
        mdir,
    )
    return json.dumps(summary, ensure_ascii=False, default=str)


def _save_revision_extras(
    revision_id_str: str,
    input_data: dict[str, Any],
    screen: dict[str, Any],
    narration: dict[str, Any],
    timing: dict[str, Any],
    scene_code: str,
    findings: list[dict[str, Any]],
    extra: dict[str, Any],
    mdir: Path,
) -> None:
    url = database_url()
    revision_id = uuid.UUID(revision_id_str)
    project_id = uuid.UUID(str(input_data["project_id"]))
    segments = []
    for segment in narration["segments"]:
        segments.append(
            {
                "id": segment["id"],
                "written": segment["written"],
                "spoken": segment["spoken"],
                "wav_path": segment["wav_path"],
                "pause_after_ms": segment["pause_after_ms"],
                "check_status": segment["check"]["status"],
                "check_ok": segment["check"]["ok"],
                "heard": segment["check"]["heard"],
            }
        )
    saved_segments = save_segment_artifacts(
        url,
        revision_id=revision_id,
        project_id=project_id,
        media_dir=mdir,
        segments=segments,
    )
    manifest = {
        "version": 1,
        "screen_script": screen,
        "scene_ts": scene_code,
        "duration_ms": int(timing["duration_ms"]),
        "markers": timing.get("markers") or {},
        "line_bounds": timing.get("line_bounds") or {},
        "segments": saved_segments,
        "findings": findings,
        **extra,
    }
    save_scene_source_artifact(
        url,
        revision_id=revision_id,
        project_id=project_id,
        scene_ts=scene_code,
        extra={"findings": findings, **extra},
    )
    save_manifest_artifact(url, revision_id=revision_id, project_id=project_id, manifest=manifest)
    if findings:
        save_creative_artifact(
            url,
            revision_id=revision_id,
            project_id=project_id,
            kind=VISUAL_REVIEW_KIND,
            title="Remaining visual review warnings",
            content={"findings": findings},
        )


@DBOS.step(name="creative.finish_run", preemptible=True)
async def step_finish_run(outbox_id_str: str | None, run_id_str: str | None) -> str:
    await asyncio.to_thread(finish_run, outbox_id_str, run_id_str)
    return "done"


@DBOS.step(name="creative.abandon_run", preemptible=True)
async def step_abandon_run(outbox_id_str: str | None, run_id_str: str | None) -> str:
    await asyncio.to_thread(abandon_run, outbox_id_str, run_id_str)
    return "failed"


@DBOS.step(name="creative.mark_failed", preemptible=True)
async def step_mark_failed(
    revision_id_str: str, reason: str, detail: str = "Failed to finish the video"
) -> str:
    from studio.production.creative.db import fail_revision

    await asyncio.to_thread(
        fail_revision,
        database_url(),
        uuid.UUID(revision_id_str),
        error=reason,
        detail=detail,
    )
    return reason
