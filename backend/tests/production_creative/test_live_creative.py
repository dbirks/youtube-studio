"""Live creative production round: one full candidate and one spoken-remark
revision with real models, real Kokoro/ASR/word-times, and the real renderer.

Writes MP4s, final-MP4 frames and a summary under
backend/out/production_creative/live/round-<STUDIO_LIVE_ROUND>/ so frames can be
opened and weaknesses inspected between rounds.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
import uuid
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import text

from studio.director.db import get_sync_engine
from studio.production.creative.workflows_revise import revise_revision_id
from studio.voice.client import InferenceClient
from studio.voice.tts import VoiceProfile, synthesize_text

from .helpers import add_outbox, add_remark, make_run, revision_row
from .live_seed import (
    BACKEND,
    revision_frames,
    seed_live_project,
    spawn_live_renderer,
    spawn_live_worker,
    stop_live_proc,
)

pytestmark = pytest.mark.live

LIVE_ROOT = BACKEND / "out" / "production_creative" / "live"
REMARK_SPOKEN = (
    "Make the 24 rows label bigger and easier to read on a phone, "
    "and keep it beside the row while the reveal slows down a little."
)


async def _wait_revision_async(
    database_url: str, revision_id: str, timeout_s: float, *, guard_id: str | None = None
) -> dict:
    deadline = time.monotonic() + timeout_s
    guard = guard_id or revision_id
    started = time.monotonic()
    last = None
    while time.monotonic() < deadline:
        row = await asyncio.to_thread(revision_row, database_url, revision_id)
        guard_row = await asyncio.to_thread(revision_row, database_url, guard)
        if guard_row is None:
            raise AssertionError(
                f"revision {guard} disappeared from {database_url} after "
                f"{time.monotonic() - started:.0f}s; another run truncated the live database"
            )
        if row is not None:
            marker = (row["state"], row["detail"])
            if marker != last:
                last = marker
                print(
                    f"[live progress] {row['state']} {row['detail']} "
                    f"(+{time.monotonic() - started:.0f}s)",
                    flush=True,
                )
        if row is not None and row["state"] in ("ready", "failed"):
            return row
        await asyncio.sleep(1.0)
    row = await asyncio.to_thread(revision_row, database_url, revision_id)
    raise TimeoutError(f"revision {revision_id} timed out; last state={row and row['state']}")


def _log_tail(path: Path, limit: int = 3000) -> str:
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")[-limit:]


def _artifact_content(database_url: str, revision_id: str, kind: str) -> dict:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT content FROM artifact WHERE revision_id = :rid AND kind = :kind "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"rid": uuid.UUID(revision_id), "kind": kind},
            )
            .mappings()
            .first()
        )
    return dict(row["content"]) if row and isinstance(row["content"], dict) else {}


async def _speak_remark(client: InferenceClient, out_dir: Path) -> tuple[str, Path]:
    profile = VoiceProfile(model="kokoro-82m", voice="af_heart", sample_rate=24000, speed=1.0)
    pcm, _elapsed = await synthesize_text(client, REMARK_SPOKEN, profile)
    wav_path = out_dir / "spoken-remark.wav"
    import wave

    with wave.open(str(wav_path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(profile.sample_rate)
        handle.writeframes(np.asarray(pcm, dtype="<i2").tobytes())
    raw = await client.transcriptions(
        model="qwen3-asr-1-7b", file_path=str(wav_path), response_format="json"
    )
    heard = str(raw.get("text", "")) if isinstance(raw, dict) else ""
    return heard.strip() or REMARK_SPOKEN, wav_path


def _copy_frames(frames: list[Path], dest: Path) -> list[str]:
    dest.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for index, path in enumerate(frames):
        target = dest / f"frame-{index:02d}-{path.name}"
        shutil.copyfile(path, target)
        copied.append(str(target))
    return copied


@pytest.mark.live
async def test_live_produce_candidate_and_spoken_revision(
    database_url: str,
    live_base_url: str,
    dbos_schema: str,
):
    api_key = os.environ["LLMC_API_KEY"]
    round_name = os.environ.get("STUDIO_LIVE_ROUND", "final")
    round_dir = LIVE_ROOT / f"round-{round_name}"
    if round_dir.exists():
        shutil.rmtree(round_dir)
    round_dir.mkdir(parents=True, exist_ok=True)
    media_dir = LIVE_ROOT / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    work_dir = round_dir / "work"
    spool = LIVE_ROOT / "spool"
    log_dir = round_dir / "logs"
    log_dir.mkdir()
    ids = seed_live_project(database_url, round_dir)
    revision_id = ids["revision_id"]
    reused = bool(ids.get("reused"))
    run_id = None
    if not reused:
        run_id = make_run(database_url, ids["project_id"])
        add_outbox(
            database_url,
            job_type="start_produce",
            target_id=revision_id,
            run_id=run_id,
            payload={
                "project_id": ids["project_id"],
                "candidate_id": ids["candidate_id"],
                "revision_id": revision_id,
            },
        )
    renderer = spawn_live_renderer(spool, log_dir / "renderer.log")
    worker = spawn_live_worker(
        database_url=database_url,
        media_dir=media_dir,
        work_dir=work_dir,
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id=f"live-creative-{uuid.uuid4().hex[:8]}",
        log_path=log_dir / "worker.log",
        base_url=live_base_url,
        api_key=api_key,
    )
    started = time.monotonic()
    try:
        if reused:
            produced = revision_row(database_url, revision_id)
            produce_s = 0.0
            print(
                f"[live round {round_name}] reusing ready revision {revision_id} "
                "as source; revising...",
                flush=True,
            )
        else:
            print(f"[live round {round_name}] waiting for candidate revision...", flush=True)
            produced = await _wait_revision_async(database_url, revision_id, timeout_s=2100.0)
            produce_s = round(time.monotonic() - started, 1)
            if produced["state"] != "ready":
                raise AssertionError(
                    f"produce failed: {produced['error']}\n"
                    + _log_tail(log_dir / "worker.log")
                    + "\nrenderer:\n"
                    + _log_tail(log_dir / "renderer.log")
                )
            print(
                f"[live round {round_name}] candidate ready in {produce_s}s; revising...",
                flush=True,
            )
        assert produced["state"] == "ready", produced
        produce_frames, produce_videos = await asyncio.to_thread(
            revision_frames, database_url, revision_id, media_dir
        )
        frames_copied = _copy_frames(
            produce_frames if len(produce_frames) >= 10 else produce_frames,
            round_dir / "frames_produce",
        )
        assert len(frames_copied) >= 10, (
            f"need at least 10 final MP4 frames, got {len(frames_copied)}"
        )
        if produce_videos:
            shutil.copyfile(produce_videos[0], round_dir / "produce-video.mp4")
        scenes = produced["scenes"] or [{"start_ms": 0, "end_ms": produced["duration_ms"]}]
        last_scene = scenes[-1]
        at_ms = int(last_scene["start_ms"] + 0.45 * (last_scene["end_ms"] - last_scene["start_ms"]))
        client = InferenceClient(
            live_base_url, api_key=api_key, timeout_s=300.0, connect_timeout_s=15.0, max_retries=2
        )
        try:
            heard, remark_wav = await _speak_remark(client, log_dir)
        finally:
            await client.aclose()
        remark_id = add_remark(
            database_url,
            revision_id,
            at_ms=at_ms,
            body=heard,
            short="Bigger row label",
            panel="review",
        )
        revise_run = make_run(database_url, ids["project_id"], "revise", note=heard)
        add_outbox(
            database_url,
            job_type="start_revise",
            target_id=revision_id,
            run_id=revise_run,
            payload={
                "project_id": ids["project_id"],
                "revision_id": revision_id,
                "note": heard,
            },
        )
        new_revision_id = revise_revision_id(revision_id, revise_run, heard)
        started_revise = time.monotonic()
        revised = await _wait_revision_async(
            database_url, new_revision_id, timeout_s=1500.0, guard_id=revision_id
        )
        revise_s = round(time.monotonic() - started_revise, 1)
        if revised["state"] != "ready":
            raise AssertionError(
                f"revise failed: {revised['error']}\n"
                + _log_tail(log_dir / "worker.log")
                + "\nrenderer:\n"
                + _log_tail(log_dir / "renderer.log")
            )
        revise_frames, revise_videos = await asyncio.to_thread(
            revision_frames, database_url, new_revision_id, media_dir
        )
        revise_copied = _copy_frames(revise_frames, round_dir / "frames_revise")
        assert len(revise_copied) >= 10, (
            f"need at least 10 revised final MP4 frames, got {len(revise_copied)}"
        )
        if revise_videos:
            shutil.copyfile(revise_videos[0], round_dir / "revise-video.mp4")
        base_after = revision_row(database_url, revision_id)
        base_frames_after, base_videos_after = await asyncio.to_thread(
            revision_frames, database_url, revision_id, media_dir
        )
        revision1_plays = bool(
            base_after["state"] == "ready"
            and base_videos_after
            and base_videos_after[0].is_file()
            and base_videos_after[0].stat().st_size > 10_000
        )
        assert revision1_plays, "revision 1 no longer plays after the revision"
        script_artifact = _artifact_content(database_url, revision_id, "script_draft")
        manifest = _artifact_content(database_url, revision_id, "creative_manifest")
        revise_manifest = _artifact_content(database_url, new_revision_id, "creative_manifest")
        compare = _artifact_content(database_url, new_revision_id, "revision_compare")
        request_artifact = _artifact_content(database_url, new_revision_id, "change_requests")
        summary = {
            "round": round_name,
            "produce_seconds": produce_s,
            "revise_seconds": revise_s,
            "duration_ms": produced["duration_ms"],
            "revised_duration_ms": revised["duration_ms"],
            "produce_frames": frames_copied,
            "revise_frames": revise_copied,
            "reused_source_revision": reused,
            "revision1_still_plays": revision1_plays,
            "produce_video": str(round_dir / "produce-video.mp4"),
            "revise_video": str(round_dir / "revise-video.mp4"),
            "script_text": produced["script"],
            "script_usages": script_artifact.get("usages") or [],
            "scene_usages": manifest.get("usages") or [],
            "scene_attempts": manifest.get("attempts") or [],
            "findings": manifest.get("findings") or [],
            "revise_script_usages": revise_manifest.get("usages") or [],
            "spoken_remark": {
                "heard": heard,
                "at_ms": at_ms,
                "wav": str(remark_wav),
                "id": remark_id,
            },
            "change_requests": request_artifact.get("requests") or [],
            "compare_outcomes": compare.get("outcomes") or [],
            "change_summary": revised["change_summary"],
            "checks": produced["checks"],
            "revise_checks": revised["checks"],
            "title": produced["title"],
            "revised_title": revised["title"],
            "model_choice": {
                "script": os.environ.get("STUDIO_CREATIVE_SCRIPT_MODEL", "(config default)"),
                "scene": os.environ.get("STUDIO_CREATIVE_SCENE_MODEL", "(config default)"),
            },
        }
        (round_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(json.dumps(summary, indent=2), flush=True)
        # sanity checks on the live artifacts
        assert produced["duration_ms"] >= 45000
        assert produce_frames
        assert revised["change_summary"] and heard in revised["change_summary"]
        assert compare.get("outcomes"), "vision comparison produced no outcomes"
        assert (round_dir / "produce-video.mp4").stat().st_size > 10_000
        assert (round_dir / "revise-video.mp4").stat().st_size > 10_000
    finally:
        stop_live_proc(worker)
        stop_live_proc(renderer)
