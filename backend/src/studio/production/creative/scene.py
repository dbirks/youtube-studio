"""Sheet judge inputs, preview sheets, size measurement and camera padding.

The scene method writes three candidate scenes from one example, compiles and
renders them, builds one contact sheet per candidate with a frame at the
middle of every spoken sentence and the sentence printed under it, and lets a
vision model judge every sentence on the sheets. Measured layout and size facts
are passed to the writer as facts; they never stop a video (ADR 0007).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from studio.production.creative.schemas import ScreenScript
from studio.production.media.render import JobCue, JobScene, RenderJob

PHONE_SIZE: tuple[int, int] = (270, 480)
FINAL_FRAME_COUNT = 10

#: Compile errors are sent back to the writer at most this many times.
SCENE_COMPILE_FIX_ATTEMPTS = 2
#: The writer edits from the judge's five changes at most this many times.
SCENE_EDIT_ROUNDS = 1

SHEET_COLUMNS = 8
SHEET_TILE_WIDTH = 270
SHEET_TILE_HEIGHT = 370


class JudgeMiss(BaseModel):
    """One sentence of the winning scene that does not show what it says."""

    model_config = ConfigDict(extra="forbid")

    line_id: str = Field(min_length=1, max_length=32)
    why: str = Field(min_length=1, max_length=300)


class SceneKnowledge(BaseModel):
    """One scene's answer: sound off, ignoring name tags, would you know what happens?"""

    model_config = ConfigDict(extra="forbid")

    scene: str = Field(min_length=1, max_length=32)
    would_know: bool
    why: str = Field(min_length=1, max_length=300)


class SceneJudge(BaseModel):
    """Which scene lets a sound-off viewer understand what happens."""

    model_config = ConfigDict(extra="forbid")

    scene_answers: list[SceneKnowledge] = Field(min_length=1, max_length=8)
    best: str = Field(min_length=1, max_length=32)
    why: str = Field(min_length=1, max_length=600)
    misses: list[JudgeMiss] = Field(default_factory=list, max_length=3)


async def first_good_lines(
    items: list[tuple[str, Any]],
    *,
    needed: int = 2,
    grace_s: float = 90.0,
    valid: Any = None,
    on_stop: Any = None,
) -> list[Any]:
    """Wait for the first needed valid lines, then at most grace_s more; stop the rest."""
    check = valid or (lambda result: bool(result.get("valid")))
    tasks = {key: asyncio.create_task(coro) for key, coro in items}
    pending = set(tasks.values())
    results: list[Any] = []
    valid_count = 0
    deadline: float | None = None
    while pending:
        timeout: float | None = None
        if deadline is not None:
            timeout = max(0.0, deadline - time.monotonic())
            if timeout <= 0.0:
                break
        done, pending = await asyncio.wait(
            pending, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
        for task in done:
            key = next(name for name, item in tasks.items() if item is task)
            try:
                result = task.result()
            except Exception as exc:  # noqa: BLE001
                result = {"valid": False, "error": str(exc)[:400], "line": key}
            results.append(result)
            if check(result):
                valid_count += 1
        if valid_count >= needed and deadline is None:
            deadline = time.monotonic() + grace_s
            if grace_s <= 0:
                break
    if pending:
        remaining = sorted(
            next(name for name, item in tasks.items() if item is task) for task in pending
        )
        if on_stop is not None:
            on_stop(remaining)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    return results


def _third_times(done: dict[str, Any], duration: int) -> list[int]:
    """Three frame times per spoken line: shortly after start, middle, shortly before end."""
    start_ms, end_ms = int(done["start_ms"]), int(done["end_ms"])
    span = max(end_ms - start_ms, 1)
    return [
        max(0, min(duration, int(round(start_ms + span * 0.15)))),
        max(0, min(duration, int(round(start_ms + span * 0.5)))),
        max(0, min(duration, int(round(start_ms + span * 0.85)))),
    ]


def sentence_frames(timing: dict[str, Any], screen: ScreenScript) -> list[dict[str, Any]]:
    """One spoken sentence entry per script line (printed under its three pictures)."""
    duration = int(timing["duration_ms"])
    bounds = timing.get("line_bounds") or {}
    frames: list[dict[str, Any]] = []
    for line in screen.lines:
        done = bounds.get(line.id)
        if isinstance(done, dict):
            at_ms = int(round((int(done["start_ms"]) + int(done["end_ms"])) / 2))
        else:
            at_ms = duration // 2
        frames.append(
            {
                "line_id": line.id,
                "text": line.text,
                "at_ms": max(0, min(duration, at_ms)),
            }
        )
    return frames


def sheet_frames(timing: dict[str, Any], screen: ScreenScript) -> list[dict[str, Any]]:
    """Three frames per spoken sentence (after start, middle, before end)."""
    duration = int(timing["duration_ms"])
    bounds = timing.get("line_bounds") or {}
    frames: list[dict[str, Any]] = []
    for line in screen.lines:
        done = bounds.get(line.id)
        if isinstance(done, dict):
            times = _third_times(done, duration)
        else:
            times = [duration // 3, duration // 2, (duration * 2) // 3]
        for part, at_ms in enumerate(times):
            frames.append(
                {
                    "line_id": line.id,
                    "text": line.text,
                    "at_ms": at_ms,
                    "part": part,
                }
            )
    return frames


def sentence_times(timing: dict[str, Any]) -> list[int]:
    """Sorted unique three times per spoken line for preview frames_ms."""
    duration = int(timing["duration_ms"])
    times: set[int] = set()
    bounds = timing.get("line_bounds") or {}
    for done in bounds.values():
        if isinstance(done, dict):
            times.update(_third_times(done, duration))
    if not times:
        for value in (timing.get("markers") or {}).values():
            times.add(int(round(float(value))))
    return sorted(times) or [duration // 2]


def layout_fact_lines(preview: dict[str, Any], limit: int = 14) -> list[str]:
    """Measured layout problems as plain facts (never a stop condition)."""
    seen: set[tuple[str, str]] = set()
    lines: list[str] = []
    for problem in preview.get("layout_problems") or []:
        frame = int(problem.get("frame", -1))
        code = str(problem.get("code", "layout_problem"))
        message = str(problem.get("message", ""))
        head = message.split("{")[0].strip()
        key = (code, head)
        if key in seen:
            continue
        seen.add(key)
        where = f"frame-{frame:04d}.png" if frame >= 0 else "global"
        at = int(round(frame * 1000 / 30)) if frame >= 0 else -1
        when = f"{at} ms" if at >= 0 else "whole scene"
        lines.append(f"- {where} ({when}) {code}: {message}")
        if len(lines) >= limit:
            break
    return lines or ["- the renderer measured no layout problems"]


def measured_size_lines(measured: dict[str, Any]) -> list[str]:
    """Plain facts about how much width the visible objects fill."""
    mean = float(measured.get("mean", 0.0))
    low = float(measured.get("min", mean))
    high = float(measured.get("max", mean))
    return [
        f"- visible objects cover {mean * 100:.0f}% of the usable width "
        f"(range {low * 100:.0f}%..{high * 100:.0f}%)"
    ]


def parse_object_table(plan: str) -> list[dict[str, str]]:
    """Rows of the plan's final object | from | until table."""
    lines = plan.splitlines()
    best: list[dict[str, str]] = []
    for start, line in enumerate(lines):
        if not line.strip().startswith("|"):
            continue
        cells = [cell.strip().strip("`* ") for cell in line.strip().strip("|").split("|")]
        if len(cells) < 3 or cells[0].lower() != "object":
            continue
        rows: list[dict[str, str]] = []
        for row in lines[start + 1 :]:
            if not row.strip().startswith("|"):
                break
            parts = [cell.strip().strip("`* ") for cell in row.strip().strip("|").split("|")]
            if len(parts) < 3 or all(set(part) <= {"-", ":", " "} for part in parts):
                continue
            rows.append({"object": parts[0], "from": parts[1], "until": parts[2]})
        if rows:
            best = rows
    return best


def object_table_text(plan: str) -> str:
    """The plan's object table rendered plainly for the code prompt."""
    rows = parse_object_table(plan)
    if not rows:
        return "(no object table in the plan)"
    lines = ["| object | from | until |", "| --- | --- | --- |"]
    for row in rows:
        lines.append(f"| {row['object']} | {row['from']} | {row['until']} |")
    return "\n".join(lines)


def _plain_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.casefold())


def _named_in(name: str, code_parts: list[str]) -> bool:
    """Is the plan's object among the names in these pieces of code?

    ``lookup_grid`` in the plan is ``lookupGrid`` in the code, and one ``gate`` may be built from
    ``gateTop`` and ``gateBottom``.
    """
    wanted = _plain_name(name)
    return not wanted or any(
        _plain_name(found).startswith(wanted)
        for part in code_parts
        for found in re.findall(r"[A-Za-z_$][\w$]*", part)
    )


def missing_during(scene_ts: str, plan: str) -> list[str]:
    """Objects in the plan's table that have no k.during(...) in the code."""
    calls = re.findall(r"k\.during\s*\(([^;]*)", scene_ts)
    return [
        row["object"] for row in parse_object_table(plan) if not _named_in(row["object"], calls)
    ]


def shot_absent(scene_ts: str, plan: str) -> list[str]:
    """Plan objects that never appear in any k.shots show list."""
    if "k.shots(" not in scene_ts:
        return []
    shows = re.findall(r"show\s*:\s*(\[[^\]]*\]|[A-Za-z_$][\w$]*)", scene_ts)
    return [
        row["object"] for row in parse_object_table(plan) if not _named_in(row["object"], shows)
    ]


def during_problems(scene_ts: str, plan: str) -> list[str]:
    """Report objects missing k.during or missing from every k.shots picture, by name."""
    problems = [f"{name}: no k.during call yet" for name in missing_during(scene_ts, plan)]
    problems += [f"{name}: not shown in any k.shots shot" for name in shot_absent(scene_ts, plan)]
    return problems


def word_facts_of(record: dict[str, Any]) -> list[str]:
    return [str(item) for item in record.get("word_facts") or []]


def pick_preferred_scene(chosen: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
    """Prefer a scene without word-fact lines over one with them (never drops a scene)."""
    if word_facts_of(chosen):
        clean = [record for record in records if not word_facts_of(record)]
        if clean:
            return clean[0]
        fewer = min(records, key=lambda record: len(word_facts_of(record)))
        if len(word_facts_of(fewer)) < len(word_facts_of(chosen)):
            return fewer
    return chosen


def pick_corrected(
    prefer_new: bool, old_record: dict[str, Any], new_record: dict[str, Any]
) -> bool:
    """Keep a correction only if it does not have more word-fact lines than the old scene."""
    old_lines = len(word_facts_of(old_record))
    new_lines = len(word_facts_of(new_record))
    if new_lines > old_lines:
        return False
    if new_lines < old_lines:
        return True
    return prefer_new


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
    """Middle of every spoken sentence: one frame per sentence for the sheet judge."""
    return sentence_times(timing)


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


#: A pixel counts as near-pure-white when every channel is at least this value. The palette's
#: brightest text (#ede7fb) has its lowest channel at 231, so caption text and labels fall
#: below the threshold; only blown-out highlights (flat white materials, over-bright colour)
#: reach it.
BLOWN_OUT_CHANNEL_MIN = 240
#: Warn when one connected near-white region covers more than this fraction of the frame.
BLOWN_OUT_MAX_FRACTION = 0.02
#: Downscale factor for the region scan: 8x8 blocks become one cell.
BLOWN_OUT_BLOCK = 8


def _png_size(path: Path) -> tuple[int, int]:
    with path.open("rb") as handle:
        header = handle.read(24)
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n":
        raise RuntimeError(f"{path} is not a PNG")
    return int.from_bytes(header[16:20], "big"), int.from_bytes(header[20:24], "big")


def _decode_png_rgb(path: Path) -> tuple[int, int, bytes]:
    """Decode a PNG to raw rgb24 bytes through ffmpeg (no image library dependency)."""
    width, height = _png_size(path)
    proc = subprocess.run(
        [
            _ffmpeg(),
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(path),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
    )
    expected = width * height * 3
    if proc.returncode != 0 or len(proc.stdout) != expected:
        raise RuntimeError(
            f"could not decode {path}: " + proc.stderr.decode("utf-8", "replace")[:200]
        )
    return width, height, proc.stdout


def _largest_white_region(fraction_mask: list[list[bool]], rows: int, cols: int) -> int:
    """Size (in cells) of the largest 4-connected True region; iterative flood fill."""
    seen = [[False] * cols for _ in range(rows)]
    largest = 0
    for start_row in range(rows):
        row = fraction_mask[start_row]
        for start_col in range(cols):
            if not row[start_col] or seen[start_row][start_col]:
                continue
            seen[start_row][start_col] = True
            stack = [(start_row, start_col)]
            size = 0
            while stack:
                current_row, current_col = stack.pop()
                size += 1
                for next_row, next_col in (
                    (current_row - 1, current_col),
                    (current_row + 1, current_col),
                    (current_row, current_col - 1),
                    (current_row, current_col + 1),
                ):
                    if (
                        0 <= next_row < rows
                        and 0 <= next_col < cols
                        and not seen[next_row][next_col]
                        and fraction_mask[next_row][next_col]
                    ):
                        seen[next_row][next_col] = True
                        stack.append((next_row, next_col))
            largest = max(largest, size)
    return largest


def blown_out_region(path: str | Path) -> dict[str, Any] | None:
    """One frame: the largest connected near-white region, when it is blown out.

    Returns {"fraction": region area / frame area} or None. Text and labels are small and
    below the near-white threshold, so only a large flat white blob (a blown-out material)
    comes back.
    """
    import numpy as np

    frame_path = Path(path)
    width, height, raw = _decode_png_rgb(frame_path)
    pixels = np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 3)
    mask = np.all(pixels >= BLOWN_OUT_CHANNEL_MIN, axis=2)
    block = BLOWN_OUT_BLOCK
    usable_rows = (height // block) * block
    usable_cols = (width // block) * block
    cells = mask[:usable_rows, :usable_cols].reshape(
        usable_rows // block, block, usable_cols // block, block
    )
    # A cell is white when most of its block is: thin bright edges do not count, solid blobs do.
    white = cells.mean(axis=(1, 3)) > 0.5
    region_cells = _largest_white_region(white.tolist(), white.shape[0], white.shape[1])
    frame_cells = (height // block) * (width // block)
    fraction = region_cells / max(frame_cells, 1)
    if fraction <= BLOWN_OUT_MAX_FRACTION:
        return None
    return {"fraction": round(fraction, 4)}


def blown_out_frames(frames: list[str | Path], duration_ms: int) -> list[dict[str, Any]]:
    """Scan sampled final frames; report each with a blown-out region, naming its time.

    Frames are evenly spaced over the video, like extract_mp4_frames: frame i covers
    (i + 0.5) / count of the duration.
    """
    count = max(len(frames), 1)
    out: list[dict[str, Any]] = []
    for index, frame in enumerate(frames):
        try:
            region = blown_out_region(frame)
        except (RuntimeError, OSError, ValueError):
            continue  # an undecodable frame is reported by other checks, not here
        if region is not None:
            time_ms = int(duration_ms * (index + 0.5) / count)
            out.append({"frame": index, "time_ms": time_ms, **region})
    return out


def extract_frame_at(video_path: str | Path, at_ms: int, out_path: str | Path) -> Path:
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    _run_ffmpeg_sync(
        ["-ss", f"{max(at_ms, 0) / 1000.0:.3f}", "-i", str(video_path), "-frames:v", "1", str(out)]
    )
    return out


SHEET_FONT_CANDIDATES = (
    "/opt/studio/reference/ibm-plex-sans-600-normal.woff2",
    "/opt/studio/reference/ibm-plex-sans.woff2",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
)


def _sheet_font_path() -> str:
    """Use the renderer's IBM Plex Sans (or a configured real font) for sheet text."""
    import os

    override = os.environ.get("STUDIO_SHEET_FONT", "").strip()
    candidates: list[Path] = [Path(override)] if override else []
    from studio.production.creative.config import repo_root

    candidates.append(
        repo_root()
        / "renderer"
        / "node_modules"
        / ".pnpm"
        / "@fontsource+ibm-plex-sans@5.3.1"
        / "node_modules"
        / "@fontsource"
        / "ibm-plex-sans"
        / "files"
        / "ibm-plex-sans-latin-600-normal.woff2"
    )
    candidates.extend(Path(item) for item in SHEET_FONT_CANDIDATES)
    for path in candidates:
        if path.is_file():
            return str(path)
    raise RuntimeError("no sheet font found; set STUDIO_SHEET_FONT to IBM Plex Sans")


def _wrap_label(text: str, width: int = 55) -> list[str]:
    import textwrap

    cleaned = " ".join(text.split())
    return textwrap.wrap(cleaned, width=width, break_long_words=False) or [cleaned]


def _decode_png(path: str | Path, width: int, height: int) -> Any:
    import numpy as np

    proc = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(path),
            "-vf",
            f"scale={width}:{height}",
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
    )
    if proc.returncode != 0 or len(proc.stdout) < width * height * 3:
        raise RuntimeError(f"could not read frame {path}: {proc.stderr.decode()[:200]}")
    return np.frombuffer(proc.stdout, dtype=np.uint8).reshape((height, width, 3))


def _write_png(path: str | Path, pixels: Any) -> None:
    import struct
    import zlib

    height, width = pixels.shape[0], pixels.shape[1]
    raw = b"".join(b"\x00" + pixels[row, :, :3].astype("uint8").tobytes() for row in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 1))
        + chunk(b"IEND", b"")
    )
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Write beside the target and rename: a Stop can leave one compose thread
    # finishing in the background while a retry writes the same sheet, and an
    # in-place write could be seen half-written.
    staging = target.with_name(f".{target.name}.staging-{os.getpid()}-{uuid.uuid4().hex}")
    staging.write_bytes(png)
    os.replace(staging, target)


def _block_tile(paths: list[str], text: str, tile_path: Path, font: str, work: Path) -> int:
    """One ffmpeg pass: three pictures side by side, the sentence once above them (14 px)."""
    lines = _wrap_label(text)
    header_h = len(lines) * 17 + 8
    text_file = work / f".{tile_path.stem}.txt"
    text_file.write_text("\n".join(lines), encoding="utf-8")
    picture = "crop=iw:ih*0.80:0:0,scale=270:384:flags=lanczos"
    count = min(3, len(paths))
    inputs: list[str] = []
    for path in paths[:count]:
        inputs.extend(["-i", str(path)])
    parts = [f"[{index}:v]{picture}[p{index}]" for index in range(count)]
    if count == 3:
        parts.append("[p0][p1][p2]hstack=inputs=3[ab]")
    else:
        if count == 2:
            parts.append("[p0][p1]hstack=inputs=2[ab]")
        else:
            parts.append("[p0]copy[ab]")
    filters = (
        ";".join(parts) + f";[ab]pad=810:384+{header_h}:0:{header_h}:color=0x120a1f[pad];"
        f"[pad]drawtext=fontfile={font}:textfile={text_file}:fontcolor=0xede7fb:"
        f"fontsize=14:line_spacing=2:x=6:y=4[out]"
    )
    target = work / f".{tile_path.name}.tmp.png"
    proc = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-y",
            "-v",
            "error",
            *inputs,
            "-filter_complex",
            filters,
            "-map",
            "[out]",
            "-frames:v",
            "1",
            "-update",
            "1",
            str(target),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
    )
    text_file.unlink(missing_ok=True)
    if proc.returncode != 0:
        raise RuntimeError(f"could not compose sheet tile: {proc.stderr.decode()[:300]}")
    tile_path.write_bytes(target.read_bytes())
    target.unlink(missing_ok=True)
    return 384 + header_h


def compose_sheet(frames: list[dict[str, Any]], out_path: str | Path) -> Path:
    """One PNG sheet: three pictures per spoken sentence, its sentence once above them."""
    import math

    import numpy as np

    if not frames:
        raise ValueError("a scene sheet needs at least one sentence frame")
    font = _sheet_font_path()
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    work = target.parent
    # A unique token per call: a Stop can leave this compose thread finishing
    # in the background while a retry composes the same sheet, and two runs
    # sharing tile names would unlink each other's files mid-read.
    token = f"{os.getpid()}-{time.monotonic_ns()}"
    groups: list[list[dict[str, Any]]] = []
    for item in frames:
        if groups and groups[-1][0]["line_id"] == item["line_id"]:
            groups[-1].append(item)
        else:
            groups.append([item])
    blocks: list[tuple[Path, int]] = []
    for index, group in enumerate(groups):
        tile_path = work / f".{target.name}.block-{index:02d}.{token}.png"
        height = _block_tile(
            [str(item["path"]) for item in group], str(group[0]["text"]), tile_path, font, work
        )
        blocks.append((tile_path, height))
    per_row = 3  # three blocks of three pictures each per row
    rows = math.ceil(len(blocks) / per_row)
    row_heights = [
        max(
            blocks[row * per_row : (row + 1) * per_row][index][1]
            for index in range(len(blocks[row * per_row : (row + 1) * per_row]))
        )
        for row in range(rows)
    ]
    width = per_row * 810 + (per_row + 1) * 4
    height = sum(row_heights) + (rows + 1) * 4
    canvas = np.zeros((height, width, 3), dtype=np.uint8)
    canvas[:, :] = (18, 10, 31)
    y = 4
    for row in range(rows):
        row_h = row_heights[row]
        for col, block in enumerate(blocks[row * per_row : (row + 1) * per_row]):
            path, block_h = block
            pixels = _decode_png(path, 810, block_h)
            x = 4 + col * (810 + 4)
            canvas[y : y + block_h, x : x + 810] = pixels
            path.unlink(missing_ok=True)
        y += row_h + 4
    _write_png(target, canvas)
    return target


def measure_width_fill(frames: list[dict[str, Any]]) -> dict[str, Any]:
    """Fraction of the usable width covered by visible objects (dense columns only)."""
    import numpy as np

    shares: list[float] = []
    for item in frames:
        pixels = _decode_png(item["path"], 540, 960).astype(np.int16)
        region = pixels[60:665, 45:495, :]
        diff = np.abs(region - np.array([18, 10, 31], dtype=np.int16)).sum(axis=2)
        mask = diff > 45
        column_pixels = mask.sum(axis=0)
        dense = column_pixels >= 5
        columns = np.flatnonzero(dense)
        if columns.size == 0:
            shares.append(0.0)
            continue
        shares.append(float(columns[-1] - columns[0] + 1) / 450.0)
    values = shares or [0.0]
    return {
        "mean": round(sum(values) / len(values), 3),
        "min": round(min(values), 3),
        "max": round(max(values), 3),
        "shares": [round(item, 3) for item in shares],
    }


def empty_speech_moments(
    entries: list[dict[str, Any]], measured: dict[str, Any], timing: dict[str, Any]
) -> list[str]:
    """Name spoken stretches longer than 1.5 s with no object in the picture."""
    shares = list(measured.get("shares") or [])
    by_line: dict[str, list[float]] = {}
    for item, share in zip(entries, shares, strict=False):
        by_line.setdefault(str(item["line_id"]), []).append(float(share))
    bounds = timing.get("line_bounds") or {}
    facts: list[str] = []
    for line_id, values in by_line.items():
        done = bounds.get(line_id) or {}
        start, end = int(done.get("start_ms", 0)), int(done.get("end_ms", 0))
        if end - start > 1500 and values and max(values) < 0.02:
            facts.append(
                f"- line {line_id} from {start // 1000}.{start % 1000:03d} s to "
                f"{end // 1000}.{end % 1000:03d} s: no object in the picture while the "
                "sentence is spoken"
            )
    return facts


def speech_prompt(timing: dict[str, Any], screen: ScreenScript) -> str:
    """The speech, one line per spoken sentence, with exact marker names and times."""
    bounds = timing.get("line_bounds") or {}
    duration = int(timing["duration_ms"])
    rows: list[str] = []
    for line in screen.lines:
        done = bounds.get(line.id) or {}
        start = int(done.get("start_ms", 0))
        end = int(done.get("end_ms", duration))
        rows.append(
            f'- line {line.id} (markers "line_{line.id}_start" at {start} ms and '
            f'"line_{line.id}_end" at {end} ms): "{line.text}"'
        )
    markers = build_markers(timing)
    named = ", ".join(f"{name}={round(value)}ms" for name, value in sorted(markers.items()))
    return (
        f"The speech, one sentence per spoken line, scene length {duration} ms:\n"
        + "\n".join(rows)
        + "\nMarker names and times (use k.marker(name)): "
        + named
    )


def candidate_user_prompt(timing: dict[str, Any], screen: ScreenScript, angle: str) -> str:
    """One candidate's user message: the speech and one way to look at it from the treatment."""
    body = speech_prompt(timing, screen)
    return body + "\n\nOne way to look at it (from the treatment): " + angle


def scene_context_prompt(
    *,
    timing: dict[str, Any],
    screen: ScreenScript,
    treatment: dict[str, Any] | None = None,
    mental_object: dict[str, Any] | None = None,
    title: str = "",
    **ignored: Any,
) -> str:
    """Speech, marker names and treatment facts for fixes and remark edits."""
    del ignored
    parts = [f"Title: {title}" if title else "", speech_prompt(timing, screen)]
    if treatment:
        parts.append("Treatment:\n" + json.dumps(treatment, indent=1))
    if mental_object:
        parts.append("Mental object:\n" + json.dumps(mental_object, indent=1))
    return "\n\n".join(part for part in parts if part)


async def to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
    return await asyncio.to_thread(fn, *args, **kwargs)
