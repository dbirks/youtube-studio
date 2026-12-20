"""Offline stand-in for the renderer CLI spool used by creative workflow tests.

Writes valid (tiny solid-color) PNG frames at the job's chosen frames_ms,
a poster PNG and fake MP4 bytes for final jobs, with the same canonical input
hash as the real renderer so production ``render()`` adopts results. Scene
source containing ``BROKEN_SCENE`` fails like a scene compile error with a
``scene.ts:line`` diagnostic; ``--always-broken`` fails every job.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import time
import uuid
import zlib
from pathlib import Path


def solid_png(width: int, height: int, rgb: tuple[int, int, int] = (40, 120, 180)) -> bytes:
    raw = bytearray()
    row = b"\x00" + bytes(rgb) * width
    for _ in range(height):
        raw.extend(row)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(raw), 1))
        + chunk(b"IEND", b"")
    )


def box_png(
    width: int,
    height: int,
    bg: tuple[int, int, int],
    box: tuple[int, int, int, int],
    rgb: tuple[int, int, int],
) -> bytes:
    """Tiny background frame with one small solid rectangle (for size measurement tests)."""
    raw = bytearray()
    x, y, w, h = box
    zeros = bytes(bg) * width
    for row in range(height):
        line = bytearray(b"\x00")
        if y <= row < y + h:
            pixels = bytearray(zeros)
            pixels[x * 3 : (x + w) * 3] = bytes(rgb) * w
            line.extend(pixels)
        else:
            line.extend(zeros)
        raw.extend(line)
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    body = zlib.compress(bytes(raw), 1)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", body) + chunk(b"IEND", b"")
    )


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _static_mp4_bytes(duration_ms: int) -> bytes | None:
    """A real MP4 whose picture never changes, or None when ffmpeg is missing.

    Small and bright: the static-stretch check samples outside the caption
    band and the black-out check must not fire. Generated once per final job
    that carries the STATIC_FRAMES marker. The MP4 muxer needs a seekable
    output, so it is written to a temp file, not piped.
    """
    import os
    import subprocess
    import tempfile

    seconds = max(6.0, (duration_ms + 2000) / 1000.0)
    try:
        handle, name = tempfile.mkstemp(suffix=".mp4")
    except OSError:
        return None
    os.close(handle)
    try:
        proc = subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"color=c=0x2a78b8:s=270x480:d={seconds:.2f}:r=15",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-preset",
                "veryfast",
                name,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=180,
        )
        if proc.returncode != 0:
            return None
        with open(name, "rb") as video_file:
            return video_file.read()
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        try:
            os.unlink(name)
        except OSError:
            pass


def compute_input_sha(hashes: dict) -> str:
    record = {
        "job_json": hashes["job_json"],
        "scene_ts": hashes["scene_ts"],
        "narration_wav": hashes["narration_wav"],
        "assets": dict(sorted((hashes.get("assets") or {}).items())),
    }
    canonical = json.dumps(record, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def hashes_for(job_dir: Path) -> dict:
    assets: dict[str, str] = {}
    assets_dir = job_dir / "assets"
    if assets_dir.is_dir():
        for path in sorted(assets_dir.rglob("*")):
            if path.is_file() and not path.is_symlink():
                assets[path.relative_to(assets_dir).as_posix()] = _sha(path.read_bytes())
    return {
        "job_json": _sha((job_dir / "job.json").read_bytes()),
        "scene_ts": _sha((job_dir / "scene.ts").read_bytes()),
        "narration_wav": _sha((job_dir / "narration.wav").read_bytes()),
        "assets": assets,
    }


def layout_for(scene_text: str, frames_ms: list[int]) -> tuple[dict, list, dict]:
    """Good demo-like layout by default; scene markers trigger test problems."""
    first_index = int(round((frames_ms[0] if frames_ms else 300) * 30 / 1000))
    summary = {
        "frames": len(frames_ms),
        "safe_area_share_min": 0.27,
        "safe_area_share_mean": 0.32,
        "safe_area_share_max": 0.36,
        "safe_area_bbox_share_min": 0.82,
        "safe_area_bbox_share_max": 0.95,
        "motion_ok": True,
        "longest_static_ms": 1200,
    }
    problems: list[dict] = []
    if "SMALL_SUBJECT" in scene_text:
        summary["safe_area_share_min"] = 0.08
        summary["safe_area_share_mean"] = 0.12
        summary["safe_area_share_max"] = 0.15
    if "BAD_BBOX" in scene_text:
        summary["safe_area_bbox_share_min"] = 0.40
        summary["safe_area_bbox_share_max"] = 0.60
    if "STATIC_SCENE" in scene_text:
        summary["longest_static_ms"] = 4200
        summary["motion_ok"] = False
    if "LAYOUT_PROBLEMS" in scene_text:
        problems.append(
            {
                "frame": first_index,
                "code": "label_covered_by_geometry",
                "message": "label-1 label overlaps geometry box-2 by 120.0px^2",
                "item": "label-1",
            }
        )
    if "CUT_AT_EDGE" in scene_text:
        problems.append(
            {
                "frame": first_index,
                "code": "object_cut_at_edge",
                "message": "box-2 (box) is cut at the left edge: 21 % outside",
                "item": "box-2",
                "edge": "left",
            }
        )
    report_frames = []
    for index, at_ms in enumerate(frames_ms):
        frame_index = int(round(at_ms * 30 / 1000))
        share = summary["safe_area_share_min"] if index == 0 else summary["safe_area_share_mean"]
        items = (
            [{"kind": "card", "text": "wrong words", "alpha": 1}]
            if "SCREEN_WORDS_BAD" in scene_text
            else []
        )
        if "SCREEN_NUMBERS_BAD" in scene_text:
            # The round-2 v4 fault: a card whose number is in no script line
            # and no cited claim (the scripted narration states 24, 8, 264).
            items = [*items, {"kind": "card", "text": "18,165,452 rows", "alpha": 1}]
        report_frames.append(
            {
                "frame": frame_index,
                "t_ms": at_ms,
                "safe_area_share": share,
                "safe_area_bbox_share": summary["safe_area_bbox_share_min"],
                "problems": [problem for problem in problems if problem["frame"] == frame_index],
                "items": items,
            }
        )
    report = {
        "ok": True,
        "layout_summary": summary,
        "problem_frames": report_frames,
        "motion": {
            "longest_static_ms": summary["longest_static_ms"],
            "ok": summary["motion_ok"],
        },
    }
    return summary, problems, report


def write_result(
    spool: Path,
    job_id: str,
    job: dict,
    state: str,
    error: dict | None,
    hashes: dict,
    frames_ms: list[int],
    mode: str,
    scene_text: str = "",
) -> None:
    out_dir = spool / "out" / job_id
    staging = spool / "out" / f".tmp-{job_id}-{uuid.uuid4().hex}"
    staging.mkdir(parents=True, exist_ok=True)
    frames_rel: list[str] = []
    frame_hashes: dict[str, str] = {}
    if state == "done":
        (staging / "frames").mkdir()
        size = (64, 96)
        for at_ms in frames_ms:
            frame_index = int(round(at_ms * 30 / 1000))
            name = f"frame-{frame_index:04d}.png"
            if "EMPTY_FRAMES" in scene_text:
                data = solid_png(*size, (18, 10, 31))
            elif "SMALL_SUBJECT" in scene_text and "padding: 0.3" in scene_text:
                data = box_png(64, 96, (18, 10, 31), (26, 20, 12, 12), (40, 120, 180))
            elif "STATIC_FRAMES" in scene_text:
                data = solid_png(*size, (40, 120, 180))
            else:
                # Real previews move between sentence frames; identical fake frames would
                # (rightly) trip the static-stretch check in every scripted test.
                data = solid_png(*size, (40, 120, (180 + 53 * len(frames_rel)) % 256))
            (staging / "frames" / name).write_bytes(data)
            frames_rel.append(f"frames/{name}")
            frame_hashes[name] = _sha(data)
        (staging / "poster.png").write_bytes(solid_png(64, 96, (120, 60, 140)))
        if mode == "final":
            static_mp4 = None
            if "STATIC_FRAMES" in scene_text:
                # A real, frozen MP4 (the tests that exercise the real final
                # sanity path need something decodable); a bright solid picture
                # so the black-out check stays out of it.
                static_mp4 = _static_mp4_bytes(int(job.get("duration_ms") or 30000))
            if static_mp4 is None:
                (staging / "video.mp4").write_bytes(b"fake-mp4-" + job_id.encode())
            else:
                (staging / "video.mp4").write_bytes(static_mp4)
    outputs = {
        "video": "video.mp4" if state == "done" and mode == "final" else None,
        "poster": "poster.png" if state == "done" and mode == "final" else None,
        "frames": frames_rel,
    }
    layout_summary_out, layout_summary_dict, layout_report = layout_for(scene_text, frames_ms)
    if state == "done":
        (staging / "report.json").write_text(json.dumps(layout_report), encoding="utf-8")
    result = {
        "contract": 1,
        "job_id": job_id,
        "mode": mode,
        "state": state,
        "error": error,
        "hashes": {
            "input": hashes,
            "input_sha256": compute_input_sha(hashes),
            "output": {
                "video_sha256": _sha((staging / "video.mp4").read_bytes())
                if state == "done" and mode == "final"
                else None,
                "poster_sha256": None,
                "report_sha256": None,
                "frames": frame_hashes,
            },
        },
        "timings": {
            "total_ms": 1,
            "compile_ms": 1,
            "sandbox_wall_ms": 1,
            "page_load_ms": 1,
            "render_ms": 1,
            "frames_rendered": len(frames_ms),
            "ms_per_frame": 1.0,
            "worker_total_ms": 1,
            "peak_rss_mb": 1.0,
        },
        "layout_problems": layout_summary_dict,
        "layout_summary": layout_summary_out,
        "ffprobe": {"width": 1080, "height": 1920},
        "report": "report.json" if state == "done" else None,
        "outputs": outputs,
    }
    (staging / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    try:
        os.replace(staging, out_dir)
    except OSError:
        shutil.rmtree(staging, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--spool", required=True)
    parser.add_argument("--delay-ms", type=int, default=0)
    parser.add_argument("--always-broken", action="store_true")
    parser.add_argument("--log", default=None)
    parser.add_argument("--poll-ms", type=int, default=30)
    args = parser.parse_args()
    spool = Path(args.spool)
    for sub in ("in", "out", "cancel"):
        (spool / sub).mkdir(parents=True, exist_ok=True)
    while True:
        in_dir = spool / "in"
        if in_dir.is_dir():
            for entry in sorted(in_dir.iterdir()):
                if not entry.is_dir() or entry.name.startswith("."):
                    continue
                job_id = entry.name
                out_dir = spool / "out" / job_id
                if (out_dir / "result.json").exists():
                    continue
                if args.delay_ms:
                    time.sleep(args.delay_ms / 1000)
                cancel = spool / "cancel" / job_id
                try:
                    job = json.loads((entry / "job.json").read_text())
                except (OSError, ValueError):
                    job = {}
                hashes = hashes_for(entry)
                mode = str(job.get("mode") or "")
                frames_ms = list(job.get("frames_ms") or [])
                if not frames_ms:
                    frames_ms = [int(job.get("duration_ms", 1000) // 2)]
                scene_text = ""
                try:
                    scene_text = (entry / "scene.ts").read_text()
                except OSError:
                    pass
                if cancel.exists():
                    write_result(
                        spool,
                        job_id,
                        job,
                        "cancelled",
                        {"code": "cancelled", "message": "stopped"},
                        hashes,
                        frames_ms,
                        mode,
                        scene_text,
                    )
                    continue
                if args.always_broken or "BROKEN_SCENE" in scene_text:
                    write_result(
                        spool,
                        job_id,
                        job,
                        "failed",
                        {
                            "code": "scene_type_error",
                            "scene_line": "scene.ts:4:2",
                            "message": "scene.ts:4:2 - error TS2304: cannot find name "
                            "'BROKEN_SCENE'",
                        },
                        hashes,
                        frames_ms,
                        mode,
                        scene_text,
                    )
                    continue
                write_result(spool, job_id, job, "done", None, hashes, frames_ms, mode, scene_text)
                if args.log:
                    with open(args.log, "a", encoding="utf-8") as handle:
                        handle.write(job_id + "\n")
        time.sleep(args.poll_ms / 1000)


if __name__ == "__main__":
    main()
