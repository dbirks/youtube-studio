"""Live end-to-end run of the production pipeline (marker: live).

Real Kokoro narration, real recognisers for the word check and timing, the
real renderer CLI in --watch mode, and the core ready transition. The script
is 5 segments (~31 s) about why one lookup reads 24 rows from a ~203 GB
table; every fact comes from
docs/research/2026-12-16-topic-ngram-ple-factcheck.md (rows: V1, V4, V7, V8,
A7). Number formats stay ASR-stable: no scale words (billion), no % symbol,
no thousands separators - the endpoint's recognisers normalise those
inconsistently. The scene is renderer/demos/huge-table/scene.ts adapted to
use the job's marker times.

Required measurements (written to out/production/live/measurements.json and
printed): caption-start vs sound per cue, marker time vs its word's sound,
wrong words in the final MP4, and seconds per stage.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.models import Candidate, Project, Revision
from studio.production.media.checks import FinalInput, check
from studio.production.media.ffmedia import run_ffmpeg
from studio.production.media.narration import narrate
from studio.production.media.render import (
    JobCue,
    JobScene,
    RenderJob,
    render,
)
from studio.production.media.script import (
    ClaimInfo,
    SceneRow,
    Script,
    ScriptRow,
    parse_script,
    phrase_positions,
    words_of,
)
from studio.production.media.store import ArtifactBundle, RevisionContent, store
from studio.production.media.timing import cue_rows_for
from studio.production.media.timing import time as time_stage
from studio.voice import audio
from studio.voice.captions import export_srt, export_vtt
from studio.voice.client import InferenceClient
from studio.voice.glossary import load_default_glossary
from studio.voice.verify import verify

pytestmark = pytest.mark.live

BACKEND = Path(__file__).resolve().parent.parent.parent
RENDERER_DIR = BACKEND.parent / "renderer"
RENDERER_CLI = RENDERER_DIR / "build" / "cli.js"
OUT = BACKEND / "out" / "production" / "live"

#: 5 segments, ~81 words (~31 s with pauses and padding). Facts and numbers
#: only from docs/research/2026-12-16-topic-ngram-ple-factcheck.md.
LIVE_SCRIPT = {
    "language": "en",
    "voice": {"model": "kokoro-82m", "voice": "af_heart"},
    "segments": [
        {
            "id": "s1",
            "written": (
                "Why does one lookup in DeepSeek's Engram read 24 rows from a 203 GB table?"
            ),
            "scene_id": "a",
        },
        {
            "id": "s2",
            "written": (
                "Engram is conditional memory: a learned table stored apart "
                "from the model and looked up by token."
            ),
            "scene_id": "a",
        },
        {
            "id": "s3",
            "written": (
                "Each token hashes into 24 columns: three n-gram orders, times eight hash heads."
            ),
            "scene_id": "b",
        },
        {
            "id": "s4",
            "written": (
                "Each row is 256 FP8 values plus 8 scale bytes, 264 bytes, 24 rows per layer."
            ),
            "scene_id": "b",
        },
        {
            "id": "s5",
            "written": (
                "The cost was measured: host memory with background "
                "prefetch, almost nothing at peak throughput."
            ),
            "scene_id": "c",
        },
    ],
    "scenes": [
        {
            "id": "a",
            "title": "The question",
            "showing": "one lookup, 24 rows, a 203 GB table",
            "simplifies": "a lookup touches few rows",
        },
        {
            "id": "b",
            "title": "How the lookup reads",
            "showing": "24 hashed columns x 8 heads; rows of 264 bytes",
            "simplifies": "hashing spreads tokens over rows",
        },
        {
            "id": "c",
            "title": "The measured cost",
            "showing": "host memory, prefetch, 2.8 percent of peak",
            "simplifies": "offloading can be nearly free",
        },
    ],
    "markers": [
        {"name": "table", "segment_id": "s1", "phrase": "203 GB"},
        {"name": "read", "segment_id": "s1", "phrase": "24 rows"},
        {"name": "scale", "segment_id": "s4", "phrase": "8 scale bytes"},
        {"name": "host", "segment_id": "s5", "phrase": "host memory"},
    ],
}

#: renderer/demos/huge-table/scene.ts adapted: the row-read animation is
#: driven by the job's marker times ("read" .. "scale") and the labels carry
#: the fact-checked numbers.
LIVE_SCENE = """// Adapted from renderer/demos/huge-table/scene.ts for the live produce test.
import { defineScene } from "@studio/kit";

export default defineScene((k) => {
  k.text({
    at: [90, 120],
    text: "one lookup reads 24 rows of a 203 GB table",
    size: 36,
    font: "sans",
    weight: 600,
    color: "text",
  });
  k.text({
    at: [90, 172],
    text: "768,022,850 rows | 264 B | 24 rows/layer",
    size: 34,
    font: "mono",
    color: "muted",
  });
  k.dottedGround({ center: [14, 36], radius: 20, near: 8, far: 26, size: 6, opacity: 0.6 });

  const ROWS = 72;
  const COLS = 28;
  const READ_ROW = 59;
  const BASE_A = "#4d4167";
  const BASE_B = "#594d75";
  const ROW_BASE = "#7b6ca4";
  const cells = k.cells({
    at: [0, 0, 0],
    rows: ROWS,
    cols: COLS,
    cellWidth: 1,
    cellDepth: 1,
    height: 0.22,
    gap: 0.06,
    color: BASE_B,
    rowColors: (row: number) => {
      if (row === READ_ROW) return ROW_BASE;
      return row % 2 === 0 ? BASE_A : BASE_B;
    },
  });

  k.label({
    at: () => cells.cellTop(0, 0),
    text: "72 rows x 28 cols",
    size: 36,
    color: "text",
  });

  const rowLabel = k.label({
    at: () => cells.cellTop(READ_ROW, 14),
    text: "row 59",
    size: 36,
    color: "text",
    offset: [-216, 170],
  });

  k.fitCamera([cells], { azimuth: 10, elevation: 35.264, padding: 0.17, dynamic: false });

  return () => {
    const readStart = k.marker("read");
    const readEnd = k.marker("scale");
    const progress = k.ease(k.between(readStart, readEnd));
    const scanned = Math.min(COLS, Math.floor(progress * COLS));
    for (let col = 0; col < COLS; col++) {
      cells.setCellColor(READ_ROW, col, col < scanned ? "accent" : ROW_BASE);
    }
    rowLabel.setText(`row 59 - ${scanned} of 28 cells read`);
  };
});
"""


def _marker_word_index(script: Script, name: str) -> tuple[int, str]:
    """(global written index, phrase) of a marker's first word."""
    marker = next(m for m in script.markers if m.name == name)
    segment = next(s for s in script.segments if s.id == marker.segment_id)
    positions = phrase_positions(segment.written, marker.phrase)
    occurrence = marker.occurrence or 1
    offset = 0
    for earlier in script.segments:
        if earlier.id == segment.id:
            break
        offset += len(words_of(earlier.written))
    return offset + positions[occurrence - 1], marker.phrase


def _nearest_onset(onsets: list[float], target_s: float, window_s: float = 0.6) -> float | None:
    inside = [onset for onset in onsets if abs(onset - target_s) <= window_s]
    if not inside:
        return None
    return min(inside, key=lambda onset: abs(onset - target_s))


async def test_live_pipeline(db_session: AsyncSession, inference_client: InferenceClient):
    if OUT.exists():  # a fresh run: previous results must never be adopted
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True, exist_ok=True)
    spool = OUT / "spool"
    assert RENDERER_CLI.exists(), "renderer is not built (run pnpm build in renderer/)"

    script = parse_script(LIVE_SCRIPT)
    glossary = load_default_glossary()
    stages: dict[str, float] = {}

    # -- stage 1: narrate (real Kokoro + real recognisers) --------------------
    started = time.monotonic()
    narration = await narrate(
        script, inference_client, glossary=glossary, out_dir=OUT / "narration"
    )
    stages["narrate_s"] = round(time.monotonic() - started, 2)
    assert narration.status == "pass", [
        (segment.id, segment.check.heard, segment.check.failures)
        for segment in narration.segments
        if segment.check.status != "pass"
    ]

    # -- stage 2: time (real word-times recogniser) ---------------------------
    started = time.monotonic()
    timing = await time_stage(
        script, narration, client=inference_client, out_path=OUT / "narration-timed.wav"
    )
    stages["time_s"] = round(time.monotonic() - started, 2)
    duration_s = timing.duration_ms / 1000
    assert 25.0 <= duration_s <= 35.0, f"live script must be 25-35 s, got {duration_s:.1f}"
    assert timing.caption_violations == []

    # -- stage 3: render (real renderer CLI, --watch) --------------------------
    job = RenderJob(
        duration_ms=timing.duration_ms,
        seed=1.0,
        scenes=[
            JobScene(id=scene.id, title=scene.title, start_ms=scene.start_ms, end_ms=scene.end_ms)
            for scene in timing.scenes
        ],
        cues=[
            JobCue(
                start_ms=round(cue.start_s * 1000),
                end_ms=round(cue.end_s * 1000),
                text=cue.text,
            )
            for cue in timing.cues
        ],
        markers=dict(timing.markers),
        poster_ms=timing.duration_ms // 2,
        frames_ms=[
            timing.duration_ms // 2,
            timing.markers.get("read"),
            timing.markers.get("scale"),
        ],
    )
    frames_ms = [value for value in job.frames_ms if value is not None]
    job.frames_ms = sorted(set(frames_ms))
    renderer = await asyncio.create_subprocess_exec(
        "node",
        "build/cli.js",
        "--spool",
        str(spool),
        "--watch",
        cwd=RENDERER_DIR,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    started = time.monotonic()
    try:
        outcome = await render(
            job,
            "final",
            scene_code=LIVE_SCENE,
            narration_path=timing.narration_path,
            spool=spool,
            deadline_s=600.0,
            poll_interval_s=1.0,
        )
    finally:
        renderer.terminate()
        try:
            await asyncio.wait_for(renderer.wait(), timeout=10)
        except TimeoutError:
            renderer.kill()
    stages["render_s"] = round(time.monotonic() - started, 2)
    assert outcome.state == "done", (outcome.state, outcome.error_code)
    video_path = outcome.out_dir / "video.mp4"
    poster_path = outcome.out_dir / "poster.png"
    assert video_path.is_file() and poster_path.is_file()

    # -- stage 4: check (real recognisers on the final MP4) --------------------
    started = time.monotonic()
    items = await check(
        FinalInput(
            video_path=video_path,
            narration_path=timing.narration_path,
            render_result=outcome.result,
            script=script,
            cues=cue_rows_for(timing.cues),
            claims=[
                ClaimInfo(id="engram-conditional-memory", status="sourced"),
                ClaimInfo(id="rows-264b", status="sourced"),
                ClaimInfo(id="cols-24", status="sourced"),
                ClaimInfo(id="offload-prefetch", status="sourced"),
            ],
            voice=script.voice,
        ),
        client=inference_client,
        glossary=glossary,
    )
    stages["check_s"] = round(time.monotonic() - started, 2)
    by_code = {item.code: item for item in items}
    assert all(item.status != "fail" for item in items), [
        (item.code, item.status, item.detail) for item in items if item.status == "fail"
    ]

    # -- measurements -----------------------------------------------------------
    # Wrong words in the final MP4: transcribe the MP4's audio and verify.
    extracted = OUT / "final-audio-16k.wav"
    await run_ffmpeg(
        [
            "-y",
            "-i",
            str(video_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(extracted),
        ]
    )
    pcm = await asyncio.to_thread(audio.decode_pcm, extracted, 16000)
    heard_raw = await inference_client.transcriptions(
        model="qwen3-asr-1-7b", file_path=str(extracted), response_format="json"
    )
    heard = str(heard_raw.get("text", "")) if isinstance(heard_raw, dict) else ""
    expected_spoken = " ".join(
        glossary.expand(segment.written).spoken_text for segment in script.segments
    )
    report = verify(expected_spoken, heard)
    differences = [diff.describe() for diff in report.omitted + report.added + report.substituted]

    # Caption-start vs sound, per cue: the first word of each cue against the
    # nearest energy onset in the final MP4's audio.
    onsets = audio.energy_onsets(pcm, 16000)
    word_starts = [word.start_ms / 1000 for word in timing.words]
    cue_deltas: list[dict] = []
    for cue in timing.cues:
        first_word = min(
            (start for start in word_starts if cue.start_s - 0.05 <= start <= cue.end_s + 0.05),
            default=None,
        )
        if first_word is None:
            continue
        onset = _nearest_onset(onsets, first_word)
        if onset is not None:
            cue_deltas.append(
                {
                    "cue_start_ms": round(cue.start_s * 1000),
                    "word_start_ms": round(first_word * 1000),
                    "onset_ms": round(onset * 1000),
                    "delta_ms": round((onset - first_word) * 1000),
                }
            )

    # Marker time vs its word's sound.
    marker_deltas: list[dict] = []
    for name in ("table", "read", "scale", "host"):
        word_index, phrase = _marker_word_index(script, name)
        word = timing.words[word_index]
        onset = _nearest_onset(onsets, word.start_ms / 1000)
        entry = {
            "marker": name,
            "phrase": phrase,
            "marker_ms": timing.markers[name],
            "word_start_ms": word.start_ms,
        }
        if onset is not None:
            entry["onset_ms"] = round(onset * 1000)
            entry["delta_ms"] = round(onset * 1000 - word.start_ms)
        marker_deltas.append(entry)

    # -- stage 5: store (content-addressed + core ready transition) -------------
    project = Project(slug=f"live-produce-{uuid.uuid4().hex[:8]}", title="Live produce test")
    db_session.add(project)
    await db_session.flush()
    candidate = Candidate(project_id=project.id, title="Live candidate")
    db_session.add(candidate)
    await db_session.flush()
    revision = Revision(
        candidate_id=candidate.id, project_id=project.id, number=1, state="checking"
    )
    db_session.add(revision)
    await db_session.commit()

    frame_paths = [
        outcome.out_dir / relative for relative in outcome.result.outputs.get("frames", [])
    ]
    started = time.monotonic()
    summary = await store(
        db_session,
        revision.id,
        RevisionContent(
            title="Why one lookup reads 24 rows from a 203 GB table",
            mental_object={
                "name": "a lookup that touches few rows",
                "one_line": "24 hashed rows of a 203 GB table, read per token",
            },
            script_rows=[
                ScriptRow(
                    id=segment.id,
                    written=segment.written,
                    spoken=record.spoken,
                    start_ms=round(record.start_s * 1000),
                    end_ms=round(record.end_s * 1000),
                    scene_id=next(s.scene_id for s in script.segments if s.id == segment.id),
                )
                for segment, record in zip(script.segments, narration.segments, strict=True)
            ],
            scene_rows=[
                SceneRow(
                    id=scene.id,
                    title=scene.title,
                    showing=scene.showing,
                    simplifies=scene.simplifies,
                    start_ms=scene.start_ms,
                    end_ms=scene.end_ms,
                )
                for scene in timing.scenes
            ],
            cue_rows=cue_rows_for(timing.cues),
            claim_ids=["engram-conditional-memory", "rows-264b", "cols-24", "offload-prefetch"],
            voice=script.voice,
            checks=[item.to_row() for item in items],
            duration_ms=timing.duration_ms,
            render_sha256=outcome.result.video_sha256 or "",
        ),
        ArtifactBundle(
            video_path=video_path,
            poster_path=poster_path,
            narration_path=timing.narration_path,
            srt=export_srt(timing.cues),
            vtt=export_vtt(timing.cues),
            frame_paths=frame_paths,
        ),
        media_dir=OUT / "media",
    )
    stages["store_s"] = round(time.monotonic() - started, 2)
    assert summary["state"] == "ready"
    await db_session.commit()

    stored = (
        await db_session.execute(select(Revision).where(Revision.id == revision.id))
    ).scalar_one()
    assert stored.state == "ready"
    assert stored.duration_ms == timing.duration_ms

    measurements = {
        "duration_s": round(duration_s, 2),
        "stages_s": stages,
        "checks": {item.code: item.status for item in items},
        "final_mp4_words": {
            "heard": heard,
            "differences": differences,
            "match_ratio": round(report.match_ratio, 4),
            "words_check_status": by_code["words"].status,
        },
        "caption_start_vs_sound": {
            "cues": cue_deltas,
            "max_abs_delta_ms": max((abs(row["delta_ms"]) for row in cue_deltas), default=None),
        },
        "marker_time_vs_sound": marker_deltas,
        "artifacts": {
            "video": str(video_path),
            "poster": str(poster_path),
            "narration": str(timing.narration_path),
            "frames": [str(path) for path in frame_paths],
        },
    }
    (OUT / "measurements.json").write_text(json.dumps(measurements, indent=2), encoding="utf-8")
    print(json.dumps(measurements, indent=2))
