# ruff: noqa: E501, ASYNC240 (live test writes files synchronously)
"""Live scene-method proof: four plan/code lines at once, judge, one correction.

Reads the two texts supplied by the orchestrator, narrates each with the real
Kokoro voice and ASR timing, runs four independent plan -> critic -> rewrite ->
code -> preview lines all at once, lets DeepSeek pick one sheet, makes at most
one correction of the sentences it named plus any empty spoken moment the code
check finds, compares old and new sheets, renders the final 1080x1920 MP4 and
writes a sheet with three moments per spoken sentence. Prints wall time per step."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

import pytest

from studio.director.config import RuntimeModels
from studio.production.creative.config import script_model_name
from studio.production.creative.scene import (
    SCENE_COMPILE_FIX_ATTEMPTS,
    SceneJudge,
    build_render_job,
    compose_sheet,
    during_problems,
    empty_speech_moments,
    extract_frame_at,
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
from studio.production.creative.schemas import ScreenScript
from studio.production.creative.screen_words import (
    run_language_check,
    run_screen_words_check,
    spoken_words_not_shown,
)
from studio.production.creative.state import script_from_screen, voice_from_script
from studio.production.creative.vision_agents import run_scene_judge
from studio.production.media.narration import narrate
from studio.production.media.render import (
    JOB_ID_PREFIX,
    _hash_inputs,
    _resolve,
    canonical_job_bytes,
    compute_input_sha,
    render,
)
from studio.production.media.timing import time as time_stage
from studio.voice.client import InferenceClient
from studio.voice.glossary import load_default_glossary

from .live_seed import spawn_live_renderer, stop_live_proc

pytestmark = pytest.mark.live

BACKEND = Path(__file__).resolve().parents[2]
OUT = Path(
    os.environ.get(
        "STUDIO_SCENE_METHOD_OUT",
        str(BACKEND / "out" / "production_creative" / "scenes" / "method-2"),
    )
).resolve()
QWEN = "qwen4-35b-a3b"

TEST_TEXTS = (
    (
        "video-1",
        "The model sees 'Diana, Princess of Wales' arrive as several separate tokens. | "
        "The early layers have to rebuild that name from scratch, spending several layers of "
        "computation just to glue fixed pieces back together. | "
        "That is wasteful, because the same name appears the same way every time. | "
        "So these new designs add an actual lookup table. | "
        "You take the last two, three or four tokens, hash them into an address, and pull "
        "back a row that already represents the whole phrase. | "
        "The lookup gives the name at once, and the layers are free to spend their work on "
        "reasoning about what the phrase means in context. | "
        "Now in 'I live in New York City' and 'I walked through New York City yesterday', "
        "the same ending appears. | "
        "Same tokens, same address, same row. | "
        "What does that tell you about what the lookup can and cannot do?",
    ),
    (
        "gate",
        "The token group 'running a' appears in one sentence. | "
        "The table hands back a row. | "
        "The same group shows up in a completely different sentence, about a dog park. | "
        "The rest of the text is not part of the key. Only the token group itself is. | "
        "Worse, two different groups can hash to the same row. | "
        "That is why the model puts a gate right where the row enters. | "
        "The gate looks at the row and at the full surrounding context, and decides how "
        "much to believe it. | "
        "If the row fits, it lets it through strong. | "
        "If it does not fit, the gate can push it down to nearly nothing. | "
        "Now here is a question for you: a rare group keeps landing on the same row as a "
        "common one, and the gate keeps zeroing it out. What is the model left with for "
        "that token?",
    ),
)


def _models_cfg() -> RuntimeModels:
    data = json.loads((Path.home() / ".pi" / "agent" / "models.json").read_text())
    base_url = data["providers"]["collective"]["baseUrl"].rstrip("/")
    return RuntimeModels(
        director_model=QWEN,
        image_model=QWEN,
        task_model=QWEN,
        asr_model=QWEN,
        asr_word_model=QWEN,
        base_url=base_url,
        api_key=os.environ["LLMC_API_KEY"],
    )


def _screen(label: str, text: str) -> tuple[ScreenScript, dict[str, Any]]:
    lines = []
    for index, sentence in enumerate(part.strip() for part in text.split("|") if part.strip()):
        sentence = sentence.replace("cannot", "can not")
        lines.append(
            {
                "id": f"l{index + 1}",
                "scene_id": "s1",
                "text": sentence,
                "claim_ids": ["c1"],
                "pause_after_ms": 250,
            }
        )
    screen = ScreenScript.model_validate(
        {
            "language": "en",
            "title": label,
            "scenes": [
                {
                    "id": "s1",
                    "title": label,
                    "showing": "the mechanism in one object",
                    "simplifies": "implementation detail",
                }
            ],
            "lines": lines,
            "markers": [],
        }
    )
    treatment = {
        "title": label,
        "mental_model": lines[0]["text"],
        "spatial_representation": lines[1]["text"],
        "what_moves_and_why": lines[2]["text"],
        "where_it_breaks": lines[-1]["text"],
    }
    return screen, treatment


async def _preview_job(
    key: str,
    code: str,
    timing: dict[str, Any],
    screen: ScreenScript,
    spool: Path,
    render_lock: asyncio.Semaphore,
) -> dict[str, Any]:
    job = build_render_job(timing, screen, mode="preview")
    job_bytes = canonical_job_bytes(job, "preview")
    hashes = _hash_inputs(job_bytes, code, Path(timing["narration_path"]), _resolve(None))
    job_id = JOB_ID_PREFIX + compute_input_sha(hashes)
    async with render_lock:
        try:
            outcome = await render(
                job,
                "preview",
                scene_code=code,
                narration_path=timing["narration_path"],
                spool=spool,
                deadline_s=600.0,
                poll_interval_s=0.5,
            )
        except asyncio.CancelledError:
            cancel_dir = spool / "cancel"
            cancel_dir.mkdir(parents=True, exist_ok=True)
            (cancel_dir / job_id).write_bytes(b"")
            raise
    result = outcome.result
    frames_out = result.outputs.get("frames") or [] if isinstance(result.outputs, dict) else []
    by_at: dict[int, str] = {}
    for rel, at_ms in zip(frames_out, job.frames_ms or [], strict=False):
        by_at[int(at_ms)] = str(outcome.out_dir / str(rel))
    return {
        "state": result.state,
        "error": result.error,
        "layout_problems": result.layout_problems,
        "layout_summary": result.layout_summary,
        "out_dir": str(outcome.out_dir),
        "by_at": by_at,
    }


def _sheet_from_preview(
    preview: dict[str, Any],
    timing: dict[str, Any],
    screen: ScreenScript,
    workdir: Path,
    key: str,
) -> dict[str, Any]:
    entries = []
    for item in sheet_frames(timing, screen):
        path = preview["by_at"].get(int(item["at_ms"]))
        if path is None and preview["by_at"]:
            path = preview["by_at"][
                min(preview["by_at"], key=lambda value: abs(value - int(item["at_ms"])))
            ]
        if path is not None:
            entries.append({**item, "path": path})
    sheet_path = workdir / "sheets" / f"{key}.png"
    compose_sheet(entries, sheet_path)
    measured = measure_width_fill(entries)
    return {
        "valid": True,
        "preview": preview,
        "sheet_path": str(sheet_path),
        "sentences": sentence_frames(timing, screen),
        "sheet_entries": entries,
        "measured": measured,
        "silence_facts": empty_speech_moments(entries, measured, timing),
        "layout_facts": layout_fact_lines(preview),
        "size_facts": measured_size_lines(measured),
    }


async def _compile_preview(
    *,
    workdir: Path,
    key: str,
    code: str,
    plan: str,
    timing: dict[str, Any],
    screen: ScreenScript,
    spool: Path,
    render_lock: asyncio.Semaphore,
    models_cfg: RuntimeModels,
    usages: list[dict[str, Any]],
    timings: dict[str, float],
) -> dict[str, Any]:
    speech = speech_prompt(timing, screen)
    during_report = during_problems(code, plan)
    during_fixes = 0
    while during_report and during_fixes < 2:
        during_fixes += 1
        started = time.monotonic()
        code, usage = await run_scene_during_fix(
            scene_ts=code, missing=during_report, plan=plan, speech=speech, models_cfg=models_cfg
        )
        timings[f"{key}_during_fix"] = (
            timings.get(f"{key}_during_fix", 0.0) + time.monotonic() - started
        )
        usages.append(usage.model_dump())
        during_report = during_problems(code, plan)
    compile_errors: list[str] = []
    fixes = 0
    while True:
        started = time.monotonic()
        preview = await _preview_job(key, code, timing, screen, spool, render_lock)
        timings[f"{key}_preview"] = timings.get(f"{key}_preview", 0.0) + time.monotonic() - started
        if preview["state"] == "done":
            started_sheet = time.monotonic()
            sheet = _sheet_from_preview(preview, timing, screen, workdir, f"{key}_{fixes}")
            timings[f"{key}_sheet"] = (
                timings.get(f"{key}_sheet", 0.0) + time.monotonic() - started_sheet
            )
            report_path = Path(preview["out_dir"]) / "report.json"
            report = json.loads(report_path.read_text()) if report_path.is_file() else {}
            screen_lines: list[str] = []
            try:
                screen_lines, screen_usages = await run_screen_words_check(
                    report,
                    sentence_frames(timing, screen),
                    models_cfg=models_cfg,
                    model=script_model_name(models_cfg),
                )
                usages.extend(usage.model_dump() for usage in screen_usages)
                broken, language_usages = await run_language_check(
                    report, models_cfg=models_cfg, model=script_model_name(models_cfg)
                )
                screen_lines = list(screen_lines) + broken
                usages.extend(usage.model_dump() for usage in language_usages)
            except Exception as exc:  # noqa: BLE001
                print(f"[screen words] check failed for {key}: {str(exc)[:200]}", flush=True)
            word_facts = spoken_words_not_shown(report, sentence_frames(timing, screen)) + list(
                screen_lines
            )
            return {
                **sheet,
                "code": code,
                "compile_fix_count": fixes,
                "during_problems": during_report,
                "word_facts": word_facts,
                "compile_errors": compile_errors,
            }
        error = preview.get("error") or {"code": "render_failed", "message": preview["state"]}
        error_text = f"{error.get('code')} ({error.get('scene_line', '')}): {error.get('message')}"
        compile_errors.append(error_text[:800])
        if fixes >= SCENE_COMPILE_FIX_ATTEMPTS:
            return {
                "valid": False,
                "error": f"still fails after {SCENE_COMPILE_FIX_ATTEMPTS} compile fixes: {error_text}",
                "compile_fix_count": fixes,
                "during_problems": during_report,
                "word_facts": [],
                "compile_errors": compile_errors,
            }
        fixes += 1
        started = time.monotonic()
        code, usage = await run_scene_compile_fix(
            scene_ts=code, error_text=error_text, speech=speech, models_cfg=models_cfg
        )
        timings[f"{key}_compile_fix"] = (
            timings.get(f"{key}_compile_fix", 0.0) + time.monotonic() - started
        )
        usages.append(usage.model_dump())


async def _scene_line(
    *,
    workdir: Path,
    line_key: str,
    index: int,
    angle: str,
    speech: str,
    timing: dict[str, Any],
    screen: ScreenScript,
    spool: Path,
    render_lock: asyncio.Semaphore,
    models_cfg: RuntimeModels,
    usages: list[dict[str, Any]],
    timings: dict[str, float],
) -> dict[str, Any]:
    """One independent line: plan, critic, rewrite, code, preview; fails drop out."""
    try:
        started = time.monotonic()
        plan, usage = await run_plan_initial(speech=speech, angle=angle, models_cfg=models_cfg)
        timings[f"{line_key}_plan"] = time.monotonic() - started
        usages.append(usage.model_dump())
        started = time.monotonic()
        critic, usage = await run_plan_critic(plan=plan, models_cfg=models_cfg)
        timings[f"{line_key}_critic"] = time.monotonic() - started
        usages.append(usage.model_dump())
        started = time.monotonic()
        plan, usage = await run_plan_rewrite(
            speech=speech, angle=angle, initial_plan=plan, critic=critic, models_cfg=models_cfg
        )
        timings[f"{line_key}_rewrite"] = time.monotonic() - started
        usages.append(usage.model_dump())
        started = time.monotonic()
        code, usage = await run_scene_code_from_plan(
            speech=speech, angle=angle, plan=plan, models_cfg=models_cfg
        )
        timings[f"{line_key}_code"] = time.monotonic() - started
        usages.append(usage.model_dump())
    except Exception as exc:  # noqa: BLE001
        return {"line": line_key, "candidate": index, "valid": False, "error": str(exc)[:400]}
    compiled = await _compile_preview(
        workdir=workdir,
        key=line_key,
        code=str(code),
        plan=str(plan),
        timing=timing,
        screen=screen,
        spool=spool,
        render_lock=render_lock,
        models_cfg=models_cfg,
        usages=usages,
        timings=timings,
    )
    if not compiled.get("valid"):
        return {
            "line": line_key,
            "candidate": index,
            "valid": False,
            "error": compiled.get("error"),
            "compile_errors": compiled.get("compile_errors"),
        }
    return {
        "id": str(index),
        "candidate": index,
        "line": line_key,
        "angle": angle,
        "plan": plan,
        "code": code,
        "valid": True,
        **compiled,
    }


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


async def _judge(
    records: list[dict[str, Any]],
    models_cfg: RuntimeModels,
    usages: list[dict[str, Any]],
    timings: dict[str, float],
    key: str,
) -> SceneJudge:
    started = time.monotonic()
    judgement, usage = await run_scene_judge(_judge_sheets(records), models_cfg)
    timings[key] = time.monotonic() - started
    usages.append(usage.model_dump())
    return judgement


RATE_LIMITS_COUNTS: dict[str, int] = {}


def _install_rate_limit_counter() -> None:
    import studio.production.creative.scene_agents as scene_agents_mod
    import studio.production.creative.vision_agents as vision_mod

    def wrap(original):
        async def counted(make_call, *, label):
            async def inner():
                try:
                    return await make_call()
                except Exception as exc:  # noqa: BLE001
                    seen: BaseException | None = exc
                    while seen is not None:
                        if getattr(seen, "status_code", None) == 429:
                            RATE_LIMITS_COUNTS[label] = RATE_LIMITS_COUNTS.get(label, 0) + 1
                        seen = getattr(seen, "__cause__", None) or getattr(
                            seen, "__context__", None
                        )
                    raise

            return await original(inner, label=label)

        return counted

    if not getattr(scene_agents_mod.retry_call, "_counted", False):
        wrapped = wrap(scene_agents_mod.retry_call)
        wrapped._counted = True  # type: ignore[attr-defined]
        scene_agents_mod.retry_call = wrapped
    if not getattr(vision_mod.retry_call, "_counted", False):
        wrapped = wrap(vision_mod.retry_call)
        wrapped._counted = True  # type: ignore[attr-defined]
        vision_mod.retry_call = wrapped


def _findings(judgement: SceneJudge, record: dict[str, Any]) -> list[dict[str, Any]]:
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


async def _one_video(
    label: str,
    text: str,
    base_url: str,
    spool: Path,
    render_lock: asyncio.Semaphore,
) -> dict[str, Any]:
    started = time.monotonic()
    started_total = started
    OUT.mkdir(parents=True, exist_ok=True)
    workdir = OUT / "work" / label
    workdir.mkdir(parents=True, exist_ok=True)
    screen, treatment = _screen(label, text)
    voice = voice_from_script({"voice": {}})
    script = script_from_screen(screen.model_dump(mode="json"), voice)
    client = InferenceClient(
        base_url,
        api_key=os.environ["LLMC_API_KEY"],
        timeout_s=600.0,
        connect_timeout_s=15.0,
        max_retries=2,
    )
    models_cfg = _models_cfg()
    timings: dict[str, float] = {}
    usages: list[dict[str, Any]] = []
    try:
        started_narr = time.monotonic()
        narration = await narrate(
            script, client, glossary=load_default_glossary(), out_dir=workdir / "narration"
        )
        timings["narrate"] = time.monotonic() - started_narr
        narration_failed = list(narration.failed_segment_ids)
        narration_warnings = [
            failure
            for segment in narration.segments
            if segment.check.status == "fail"
            for failure in segment.check.failures
        ]
        started_time = time.monotonic()
        timing = await time_stage(
            script, narration, client=client, out_path=workdir / "narration-timed.wav"
        )
        timings["time"] = time.monotonic() - started_time
        caption_violations = list(timing.caption_violations)
        duration_ms = int(timing.duration_ms)
        bounds: dict[str, dict[str, int]] = {}
        for word in timing.words:
            current = bounds.setdefault(
                word.segment_id, {"start_ms": word.start_ms, "end_ms": word.end_ms}
            )
            current["start_ms"] = min(current["start_ms"], word.start_ms)
            current["end_ms"] = max(current["end_ms"], word.end_ms)
        timing_data = {
            "duration_ms": duration_ms,
            "narration_path": str(timing.narration_path),
            "sample_rate": timing.sample_rate,
            "line_bounds": bounds,
            "markers": {name: int(value) for name, value in timing.markers.items()},
            "scenes": [
                {
                    "id": scene.id,
                    "title": scene.title,
                    "start_ms": scene.start_ms,
                    "end_ms": scene.end_ms,
                }
                for scene in timing.scenes
            ],
            "cues": [
                {
                    "index": cue.index,
                    "start_ms": round(cue.start_s * 1000),
                    "end_ms": round(cue.end_s * 1000),
                    "text": cue.text,
                    "lines": list(cue.lines),
                }
                for cue in timing.cues
            ],
        }
        (workdir / "timing.json").write_text(json.dumps(timing_data, indent=1), encoding="utf-8")
        speech = speech_prompt(timing_data, screen)
        angles = scene_candidate_angles(treatment, 4)
        started_lines = time.monotonic()
        stopped_lines: list[str] = []
        items = [
            (
                f"line{index}",
                _scene_line(
                    workdir=workdir,
                    line_key=f"line{index}",
                    index=index,
                    angle=angles[index - 1],
                    speech=speech,
                    timing=timing_data,
                    screen=screen,
                    spool=spool,
                    render_lock=render_lock,
                    models_cfg=models_cfg,
                    usages=usages,
                    timings=timings,
                ),
            )
            for index in range(1, 5)
        ]
        results = await first_good_lines(
            items,
            needed=2,
            grace_s=float(os.environ.get("STUDIO_CREATIVE_LINE_GRACE_S", "90")),
            on_stop=lambda remaining: stopped_lines.extend(remaining),
        )
        timings["four_lines_wall"] = time.monotonic() - started_lines
        records = [result for result in results if result.get("valid")]
        if not records:
            raise RuntimeError(f"No scene line compiled: {[r.get('error') for r in results]}")
        judgement = await _judge(records, models_cfg, usages, timings, "judge_initial")
        chosen = next(item for item in records if item["id"] == judgement.best)
        chosen = pick_preferred_scene(chosen, records)
        best = dict(chosen)
        best["judge"] = judgement.model_dump()
        best["findings"] = _findings(judgement, chosen)
        best["silence_facts"] = list(chosen.get("silence_facts") or [])
        best["during_problems"] = list(chosen.get("during_problems") or [])
        best["word_facts"] = list(chosen.get("word_facts") or [])
        rounds: list[dict[str, Any]] = []
        misses = [item.model_dump() for item in judgement.misses]
        word_facts = word_facts_of(best)
        silence = list(best["silence_facts"])
        during = list(best["during_problems"])
        if misses or word_facts or silence or during:
            started = time.monotonic()
            edited, usage = await run_scene_edit(
                scene_ts=best["code"],
                plan=best["plan"],
                misses=misses,
                word_facts=word_facts,
                silence_facts=silence,
                during_problems=during,
                sentences=sentence_frames(timing_data, screen),
                layout_facts=best["layout_facts"],
                size_facts=best["size_facts"],
                speech=speech,
                models_cfg=models_cfg,
            )
            timings["correction_code"] = time.monotonic() - started
            usages.append(usage.model_dump())
            compiled = await _compile_preview(
                workdir=workdir,
                key="correction",
                code=edited,
                plan=best["plan"],
                timing=timing_data,
                screen=screen,
                spool=spool,
                render_lock=render_lock,
                models_cfg=models_cfg,
                usages=usages,
                timings=timings,
            )
            if not compiled.get("valid"):
                rounds.append({"round": 1, "kept": "old", "reason": compiled.get("error")})
            else:
                old_record = {
                    "id": "old",
                    "candidate": best["candidate"],
                    "sheet_path": best["sheet_path"],
                    "sentences": sentence_frames(timing_data, screen),
                    "word_facts": list(best.get("word_facts") or []),
                }
                new_record = {
                    "id": "new",
                    "candidate": best["candidate"],
                    "plan": best["plan"],
                    "angle": best["angle"],
                    "sheet_path": compiled["sheet_path"],
                    "sentences": sentence_frames(timing_data, screen),
                    "code": edited,
                    **compiled,
                }
                compare = await _judge(
                    [old_record, new_record], models_cfg, usages, timings, "judge_compare"
                )
                picked_new = pick_corrected(compare.best == "new", old_record, new_record)
                if picked_new:
                    best = dict(new_record)
                    best["judge"] = compare.model_dump()
                    best["findings"] = _findings(compare, new_record)
                    best["silence_facts"] = list(compiled.get("silence_facts") or [])
                    best["during_problems"] = list(compiled.get("during_problems") or [])
                    kept = "new"
                else:
                    kept = "old"
                rounds.append({"round": 1, "kept": kept, "misses": len(compare.misses)})
        (workdir / "best.json").write_text(
            json.dumps({**best, "rounds": rounds}, indent=2, default=str), encoding="utf-8"
        )
        started_final = time.monotonic()
        final_job = build_render_job(timing_data, screen, mode="final")
        async with render_lock:
            outcome = await render(
                final_job,
                "final",
                scene_code=best["code"],
                narration_path=timing_data["narration_path"],
                spool=spool,
                deadline_s=900.0,
                poll_interval_s=0.5,
            )
        result = outcome.result
        timings["final_render"] = time.monotonic() - started_final
        if result.state != "done":
            raise RuntimeError(f"final render failed: {result.error}")
        video = outcome.out_dir / "video.mp4"
        started_sheet = time.monotonic()
        final_frames = workdir / "final_frames"
        final_frames.mkdir(parents=True, exist_ok=True)
        entries = []
        for index, item in enumerate(sheet_frames(timing_data, screen)):
            target = final_frames / f"line-{index:02d}-{item['line_id']}-{item['at_ms']}ms.png"
            extract_frame_at(video, int(item["at_ms"]), target)
            entries.append({**item, "path": str(target)})
        final_sheet = OUT / f"{label}-sheet.png"
        compose_sheet(entries, final_sheet)
        timings["final_sheet"] = time.monotonic() - started_sheet
    finally:
        await client.aclose()
    timings["total"] = time.monotonic() - started_total
    shutil.copyfile(video, OUT / f"{label}.mp4")
    shutil.copyfile(best["sheet_path"], OUT / f"{label}-judge-sheet.png")
    (OUT / f"{label}-plan.md").write_text(best["plan"], encoding="utf-8")
    (workdir / "timings.json").write_text(json.dumps(timings, indent=1), encoding="utf-8")
    return {
        "label": label,
        "duration_s": round(timing.duration_ms / 1000.0, 1),
        "timings": {
            key: round(value, 1)
            for key, value in timings.items()
            if isinstance(value, (int, float))
        },
        "stopped_lines": stopped_lines,
        "code": best["code"],
        "word_facts": list(best.get("word_facts") or []),
        "rate_limits": dict(RATE_LIMITS_COUNTS),
        "video": str(OUT / f"{label}.mp4"),
        "sheet": str(final_sheet),
        "judge_sheet": str(OUT / f"{label}-judge-sheet.png"),
        "plan": best["plan"],
        "judge": best["judge"],
        "findings": best["findings"],
        "rounds": rounds,
        "lines_valid": sum(1 for item in results if item.get("valid")),
        "attempts": results,
        "narration_failed_segments": narration_failed,
        "narration_warnings": narration_warnings,
        "caption_violations": caption_violations,
        "final_layout_summary": result.layout_summary,
        "final_layout_problems": result.layout_problems,
    }


@pytest.mark.live
async def test_scene_method_live_two_videos():
    if not os.environ.get("LLMC_API_KEY"):
        pytest.skip("LLMC_API_KEY not set")
    base_url = json.loads((Path.home() / ".pi" / "agent" / "models.json").read_text())["providers"][
        "collective"
    ]["baseUrl"].rstrip("/")
    global OUT
    run_name = os.environ.get("STUDIO_SCENE_METHOD_RUN") or time.strftime("%H%M")
    OUT = BACKEND / "out" / "production_creative" / "scenes" / "method-2" / f"run-{run_name}"
    OUT.mkdir(parents=True, exist_ok=True)
    spool = OUT / "spool"
    renderer = spawn_live_renderer(spool, OUT / "renderer.log")
    render_lock = asyncio.Semaphore(1)
    _install_rate_limit_counter()
    results = []
    try:
        for label, text in TEST_TEXTS:
            print(f"[scene live] START {label}", flush=True)
            result = await _one_video(label, text, base_url, spool, render_lock)
            results.append(result)
            print(f"[scene live] DONE {label} times={json.dumps(result['timings'])}", flush=True)
            print(f"[scene live] 429s={RATE_LIMITS_COUNTS}", flush=True)
    finally:
        stop_live_proc(renderer)
    (OUT / "times.json").write_text(
        json.dumps({result["label"]: result["timings"] for result in results}, indent=2)
    )
    (OUT / "best.json").write_text(
        json.dumps(
            {
                result["label"]: {
                    "plan": result["plan"],
                    "code": result["code"],
                    "judge": result["judge"],
                    "rounds": result["rounds"],
                    "word_facts": result["word_facts"],
                }
                for result in results
            },
            indent=2,
            default=str,
        )
    )
    (OUT / "summary.json").write_text(json.dumps({"results": results}, indent=2, default=str))
    for result in results:
        assert Path(result["video"]).is_file()
        assert Path(result["sheet"]).is_file()
    print(json.dumps([r["timings"] for r in results], indent=2), flush=True)
    print(json.dumps({"429": RATE_LIMITS_COUNTS}, indent=1), flush=True)
