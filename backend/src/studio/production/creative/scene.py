"""Render job construction, preview/phone frames, MP4 frame extraction and sanity.

Marker names supplied to scene code include the creative script markers plus
synthetic line/scene markers so animation can key to every spoken line and
scene boundary. Preview review frames cover every creative marker and the
middle of every scene at full preview size and phone size (270x480).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

from studio.production.creative.schemas import ScreenScript
from studio.production.media.render import JobCue, JobScene, RenderJob

PHONE_SIZE: tuple[int, int] = (270, 480)
FINAL_FRAME_COUNT = 10


def _ffmpeg() -> str:
    return "ffmpeg"


def _run_ffmpeg_sync(args: list[str], *, stdout: Any = subprocess.DEVNULL) -> bytes:
    proc = subprocess.run(
        [_ffmpeg(), "-nostdin", "-y", "-v", "error", *args],
        stdin=subprocess.DEVNULL,
        stdout=stdout if stdout is not None else subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode("utf-8", "replace")[:600])
    return proc.stdout if proc.stdout is not None else b""


def build_markers(timing: dict[str, Any]) -> dict[str, float]:
    markers: dict[str, float] = {
        str(name): float(value) for name, value in (timing.get("markers") or {}).items()
    }
    duration = int(timing["duration_ms"])
    for scene in timing.get("scenes") or []:
        sid = str(scene["id"])
        markers.setdefault(f"scene_{sid}_start", float(scene["start_ms"]))
        markers.setdefault(f"scene_{sid}_end", float(scene["end_ms"]))
    line_bounds = timing.get("line_bounds") or {}
    for line_id, bounds in line_bounds.items():
        markers.setdefault(f"line_{line_id}_start", float(bounds["start_ms"]))
        markers.setdefault(f"line_{line_id}_end", float(bounds["end_ms"]))
    markers.setdefault("timeline_start", 0.0)
    markers.setdefault("timeline_end", float(duration))
    return {name: min(max(value, 0.0), float(duration)) for name, value in markers.items()}


def preview_times(timing: dict[str, Any]) -> list[int]:
    duration = int(timing["duration_ms"])
    times: set[int] = set()
    for value in (timing.get("markers") or {}).values():
        times.add(int(round(float(value))))
    for scene in timing.get("scenes") or []:
        times.add(int(round((int(scene["start_ms"]) + int(scene["end_ms"])) / 2)))
    if not times:
        times.add(duration // 2)
    return sorted(min(max(t, 1), duration - 1) for t in times)


def final_frame_times(duration_ms: int, timing: dict[str, Any]) -> list[int]:
    duration = int(duration_ms)
    times: set[int] = set()
    for index in range(FINAL_FRAME_COUNT):
        times.add(int(round(duration * (index + 0.5) / FINAL_FRAME_COUNT)))
    times.add(int(round(duration * 0.4)))
    for value in (timing.get("markers") or {}).values():
        if 0 <= int(round(float(value))) <= duration:
            times.add(int(round(float(value))))
    for scene in timing.get("scenes") or []:
        times.add(int(round((int(scene["start_ms"]) + int(scene["end_ms"])) / 2)))
    return sorted(min(max(t, 0), duration) for t in times)


def build_render_job(
    timing: dict[str, Any],
    screen: ScreenScript,
    *,
    mode: str,
) -> RenderJob:
    duration = int(timing["duration_ms"])
    markers = build_markers(timing)
    scenes = [
        JobScene(
            id=str(scene["id"]),
            title=str(scene["title"]),
            start_ms=int(scene["start_ms"]),
            end_ms=int(scene["end_ms"]),
        )
        for scene in timing["scenes"]
    ]
    cues = [
        JobCue(start_ms=int(cue["start_ms"]), end_ms=int(cue["end_ms"]), text=str(cue["text"]))
        for cue in timing["cues"]
    ]
    frames_ms = preview_times(timing) if mode == "preview" else final_frame_times(duration, timing)
    poster_ms = int(round(duration * 0.4))
    return RenderJob(
        duration_ms=duration,
        seed=20261217.0,
        scenes=scenes,
        cues=cues,
        markers=markers,
        poster_ms=poster_ms,
        frames_ms=frames_ms,
    )


def make_phone_frame(full_path: Path, phone_path: Path) -> None:
    phone_path.parent.mkdir(parents=True, exist_ok=True)
    width, height = PHONE_SIZE
    _run_ffmpeg_sync(
        ["-i", str(full_path), "-vf", f"scale={width}:{height}", "-frames:v", "1", str(phone_path)]
    )


def spoken_line_at(timing: dict[str, Any], screen: ScreenScript, at_ms: int) -> str:
    line_bounds = timing.get("line_bounds") or {}
    active = None
    for line in screen.lines:
        bounds = line_bounds.get(line.id)
        if bounds and int(bounds["start_ms"]) <= at_ms <= int(bounds["end_ms"]):
            active = line
            break
    if active is None:
        markers_sorted = sorted(
            (bounds["start_ms"], line.id)
            for line in screen.lines
            for bounds in [line_bounds.get(line.id)]
            if bounds
        )
        chosen = min(markers_sorted, key=lambda item: abs(int(item[0]) - at_ms), default=None)
        if chosen:
            active = next(line for line in screen.lines if line.id == chosen[1])
    return active.text if active else ""


def frame_contexts(
    preview_out_dir: Path,
    frame_rel_paths: list[str],
    timing: dict[str, Any],
    screen: ScreenScript,
) -> list[dict[str, Any]]:
    times = list(timing.get("preview_times") or [])
    entries: list[dict[str, Any]] = []
    for path_rel, at_ms in zip(frame_rel_paths, times, strict=True):
        full_path = preview_out_dir / path_rel
        filename = full_path.name
        scene_title = ""
        for scene in timing["scenes"]:
            if int(scene["start_ms"]) <= at_ms < int(scene["end_ms"]):
                scene_title = str(scene["title"])
                break
        entries.append(
            {
                "filename": filename,
                "at_ms": int(at_ms),
                "full_path": str(full_path),
                "phone_path": str(full_path.parent / "phone" / filename),
                "spoken_line": spoken_line_at(timing, screen, int(at_ms)),
                "scene_title": scene_title,
            }
        )
    return entries


def make_phone_copies(preview_out_dir: Path, frame_rel_paths: list[str], times: list[int]) -> None:
    frames = [preview_out_dir / rel for rel in frame_rel_paths]
    phone_dir = preview_out_dir / "frames" / "phone"
    for path in frames:
        make_phone_frame(path, phone_dir / path.name)


def extract_mp4_frames(
    video_path: str | Path,
    duration_ms: int,
    out_dir: str | Path,
    *,
    count: int = FINAL_FRAME_COUNT,
) -> list[Path]:
    """Extract evenly spaced full-size frames from the final MP4 (whole length)."""
    video = Path(video_path)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    duration_s = duration_ms / 1000.0
    paths: list[Path] = []
    for index in range(count):
        fraction = (index + 0.5) / count
        time_s = max(0.0, min(duration_s - 0.04, fraction * duration_s))
        target = out / f"mp4-frame-{index:02d}.png"
        _run_ffmpeg_sync(
            [
                "-ss",
                f"{time_s:.3f}",
                "-i",
                str(video),
                "-frames:v",
                "1",
                "-vf",
                "scale=1080:1920",
                str(target),
            ]
        )
        paths.append(target)
    return paths


def final_mp4_sanity(video_path: str | Path, duration_ms: int) -> dict[str, Any]:
    """Catch a final MP4 that is blank/black for more than 1.5 seconds.

    Samples at 2 fps in one ffmpeg call; a consecutive dark stretch >= 1.5 s is
    a hard failure. A frozen picture is reported as a warning, not a hard fail.
    """
    del duration_ms
    proc = subprocess.run(
        [
            _ffmpeg(),
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(video_path),
            "-an",
            "-vf",
            "fps=2,scale=32:32",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=120,
    )
    frame_bytes = 32 * 32 * 3
    if proc.returncode != 0 or len(proc.stdout) < frame_bytes:
        raise RuntimeError(
            "could not sample frames from the final MP4: "
            + proc.stderr.decode("utf-8", "replace")[:300]
        )
    count = len(proc.stdout) // frame_bytes
    lumas: list[float] = []
    hashes: list[str] = []
    for index in range(count):
        data = proc.stdout[index * frame_bytes : (index + 1) * frame_bytes]
        luma = sum(
            (0.2126 * data[i] + 0.7152 * data[i + 1] + 0.0722 * data[i + 2])
            for i in range(0, len(data), 3)
        ) / (32 * 32)
        lumas.append(luma)
        hashes.append(hashlib.sha256(data).hexdigest()[:12])
    dark = [luma < 3.0 for luma in lumas]
    longest_run = 0
    current = 0
    run_end_index = 0
    for index, flag in enumerate(dark):
        if flag:
            current += 1
            if current > longest_run:
                longest_run = current
                run_end_index = index
        else:
            current = 0
    black_ms = longest_run * 500
    black_end_ms = run_end_index * 500
    black_start_ms = max(0, black_end_ms - black_ms)
    static = count >= 4 and len(set(hashes)) <= max(2, count // 10)
    return {
        "samples": count,
        "min_luma": round(min(lumas), 2),
        "black_start_ms": black_start_ms,
        "black_duration_ms": black_ms,
        "black_hard_fail": longest_run >= 3,  # 3 samples at 2 fps = 1.5 s
        "distinct_frames": len(set(hashes)),
        "static": static,
        "warning": "the final video looks frozen (very few distinct frames)" if static else None,
    }


def extract_frame_at(video_path: str | Path, at_ms: int, out_path: str | Path) -> Path:
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    _run_ffmpeg_sync(
        ["-ss", f"{max(at_ms, 0) / 1000.0:.3f}", "-i", str(video_path), "-frames:v", "1", str(out)]
    )
    return out


def scene_context_prompt(
    *,
    timing: dict[str, Any],
    screen: ScreenScript,
    treatment: dict[str, Any],
    mental_object: dict[str, Any],
    title: str,
) -> str:
    """Timed script with marker names, treatment, and scene facts for scene code."""
    markers = build_markers(timing)
    lines = []
    for line in screen.lines:
        bounds = (timing.get("line_bounds") or {}).get(line.id) or {}
        start = bounds.get("start_ms", "?")
        end = bounds.get("end_ms", "?")
        lines.append(f"- {line.id} ({start}..{end} ms) [{line.scene_id}]: {line.text}")
    scenes = "\n".join(
        f"- {scene['id']} {scene['start_ms']}..{scene['end_ms']} ms: {scene['title']}"
        for scene in timing["scenes"]
    )
    marks = ", ".join(f"{name}={round(value)}ms" for name, value in sorted(markers.items()))
    return (
        f"Title: {title}\n\nTreatment:\n{json.dumps(treatment, indent=1)}\n\n"
        f"Mental object:\n{json.dumps(mental_object, indent=1)}\n\n"
        f"Timed script (line id, start..end, scene, spoken line):\n" + "\n".join(lines) + "\n\n"
        f"Scenes:\n{scenes}\n\n"
        f"Marker names and times (use k.marker(name)): {marks}"
    )


async def to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
    return await asyncio.to_thread(fn, *args, **kwargs)
