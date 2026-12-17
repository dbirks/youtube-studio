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


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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


def write_result(
    spool: Path,
    job_id: str,
    job: dict,
    state: str,
    error: dict | None,
    hashes: dict,
    frames_ms: list[int],
    mode: str,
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
            data = solid_png(*size, (40, 120, 180))
            (staging / "frames" / name).write_bytes(data)
            frames_rel.append(f"frames/{name}")
            frame_hashes[name] = _sha(data)
        (staging / "poster.png").write_bytes(solid_png(64, 96, (120, 60, 140)))
        if mode == "final":
            (staging / "video.mp4").write_bytes(b"fake-mp4-" + job_id.encode())
            (staging / "report.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
    outputs = {
        "video": "video.mp4" if state == "done" and mode == "final" else None,
        "poster": "poster.png" if state == "done" and mode == "final" else None,
        "frames": frames_rel,
    }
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
        "layout_problems": [],
        "layout_summary": {
            "frames": len(frames_ms),
            "safe_area_share_min": 0.1,
            "safe_area_share_mean": 0.2,
            "safe_area_share_max": 0.3,
            "safe_area_bbox_share_min": 0.5,
            "safe_area_bbox_share_max": 0.8,
            "motion_ok": True,
            "longest_static_ms": 1000,
        },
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
                    )
                    continue
                write_result(spool, job_id, job, "done", None, hashes, frames_ms, mode)
                if args.log:
                    with open(args.log, "a", encoding="utf-8") as handle:
                        handle.write(job_id + "\n")
        time.sleep(args.poll_ms / 1000)


if __name__ == "__main__":
    main()
