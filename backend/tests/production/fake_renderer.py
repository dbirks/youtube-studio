"""Minimal stand-in for the renderer CLI's spool protocol (offline tests).

usage: fake_renderer.py --spool DIR [--delay-ms N] [--hold-file F]
                        [--fail-code CODE] [--log FILE] [--poll-ms N]

Polls ``<spool>/in`` like the real watcher, honours ``<spool>/cancel/<id>``
before and during the (simulated) work, and writes ``result.json`` into
``<spool>/out/<id>/`` atomically (staging dir + rename). ``--hold-file``
pauses processing while the file exists (drives restart-adoption tests);
``--fail-code`` makes every job fail with that error code; ``--log``
appends one processed job id per line (the test asserts it once per job).

The input hash record is computed exactly like the real renderer's
``computeInputSha`` so production's ``render()`` adopts results correctly.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import time
import uuid
from pathlib import Path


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
    spool: Path, job_id: str, mode: str, state: str, error: dict | None, hashes: dict
) -> None:
    out_dir = spool / "out" / job_id
    if (out_dir / "result.json").exists():
        return
    inputs = compute_input_sha(hashes)
    result = {
        "contract": 1,
        "job_id": job_id,
        "mode": mode,
        "state": state,
        "error": error,
        "hashes": {
            "input": hashes,
            "input_sha256": inputs,
            "output": None,
        },
        "timings": {
            "total_ms": 0,
            "compile_ms": 0,
            "sandbox_wall_ms": 0,
            "page_load_ms": None,
            "render_ms": 0,
            "frames_rendered": 0,
            "ms_per_frame": None,
            "worker_total_ms": 0,
            "peak_rss_mb": None,
        },
        "layout_problems": [],
        "layout_summary": None,
        "ffprobe": None,
        "report": None,
        "outputs": {"video": None, "poster": None, "frames": []},
    }
    staging = out_dir.parent / f".tmp-{job_id}-{uuid.uuid4().hex}"
    staging.mkdir(parents=True, exist_ok=True)
    if state == "done":
        (staging / "video.mp4").write_bytes(b"fake-video-bytes")
        result["outputs"] = {"video": "video.mp4", "poster": None, "frames": []}
    (staging / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    try:
        os.replace(staging, out_dir)
    except OSError:
        shutil.rmtree(staging, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--spool", required=True)
    parser.add_argument("--delay-ms", type=int, default=0)
    parser.add_argument("--hold-file", default=None)
    parser.add_argument("--fail-code", default=None)
    parser.add_argument("--log", default=None)
    parser.add_argument("--poll-ms", type=int, default=50)
    args = parser.parse_args()
    spool = Path(args.spool)
    hold = Path(args.hold_file) if args.hold_file else None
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
                if hold is not None and hold.exists():
                    continue
                try:
                    mode = json.loads((entry / "job.json").read_text()).get("mode")
                except (OSError, ValueError):
                    mode = None
                if args.delay_ms:
                    time.sleep(args.delay_ms / 1000)
                cancel = spool / "cancel" / job_id
                hashes = hashes_for(entry)
                if cancel.exists():
                    write_result(
                        spool,
                        job_id,
                        mode or "",
                        "cancelled",
                        {"code": "cancelled", "message": "cancel marker observed"},
                        hashes,
                    )
                elif args.fail_code:
                    write_result(
                        spool,
                        job_id,
                        mode or "",
                        "failed",
                        {"code": args.fail_code, "message": f"fake {args.fail_code}"},
                        hashes,
                    )
                else:
                    write_result(spool, job_id, mode or "", "done", None, hashes)
                if args.log:
                    with open(args.log, "a", encoding="utf-8") as handle:
                        handle.write(job_id + "\n")
        time.sleep(args.poll_ms / 1000)


if __name__ == "__main__":
    main()
