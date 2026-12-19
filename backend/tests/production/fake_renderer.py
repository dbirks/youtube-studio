"""Minimal stand-in for the renderer CLI's spool protocol (offline tests).

usage: fake_renderer.py --spool DIR [--delay-ms N] [--hold-file F]
                        [--fail-code CODE] [--log FILE] [--poll-ms N]
                        [--slow-frames K --slow-frame-ms N] [--stall] [--hold-activity]

Polls ``<spool>/in`` like the real watcher, honours ``<spool>/cancel/<id>``
before and during the (simulated) work, and writes ``result.json`` into
``<spool>/out/<id>/`` atomically (staging dir + rename). ``--hold-file``
pauses processing while the file exists (drives restart-adoption tests);
``--fail-code`` makes every job fail with that error code; ``--log``
appends one processed job id per line (the test asserts it once per job).

Progress-aware wait tests (docs/contracts/renderer.md): the real renderer
works inside ``<spool>/.work/<job>-*`` and stages output in
``<spool>/out/.tmp-<job>-*`` for the whole sandbox run. ``--slow-frames``
simulates that: the job is picked up (both directories created), K frames
and a heartbeat file are written every ``--slow-frame-ms`` (observable
progress), then the result is written. ``--stall`` picks the job up, writes
one frame, then removes both directories and goes silent forever (the
renderer vanished mid-job). ``--hold-activity`` keeps the directories and
writes nothing more (a job held but never finished; the hard cap fires).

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
    spool: Path,
    job_id: str,
    mode: str,
    state: str,
    error: dict | None,
    hashes: dict,
    staging: Path | None = None,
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
    if staging is None:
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


FAKE_FRAME = b"\x89PNG\r\n\x1a\n fake frame bytes"


def _activity_dirs(spool: Path, job_id: str) -> tuple[Path, Path]:
    """The (.work, staging) directories the real renderer holds mid-run."""
    work = spool / ".work" / f"{job_id}-fake"
    staging = spool / "out" / f".tmp-{job_id}-fake"
    return work, staging


def _begin_activity(spool: Path, job_id: str) -> tuple[Path, Path]:
    work, staging = _activity_dirs(spool, job_id)
    work.mkdir(parents=True, exist_ok=True)
    staging.mkdir(parents=True, exist_ok=True)
    (work / "scene.js").write_text("// compiled scene\n", encoding="utf-8")
    (staging / "frames").mkdir(exist_ok=True)
    return work, staging


def _write_heartbeat(work: Path, done: int, total: int) -> None:
    """Write the same progress.json shape as the real host heartbeat."""
    temporary = work / ".progress.json.tmp"
    temporary.write_text(
        json.dumps({"timestamp": time.time(), "frames_done": done, "frames_total": total}),
        encoding="utf-8",
    )
    os.replace(temporary, work / "progress.json")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--spool", required=True)
    parser.add_argument("--delay-ms", type=int, default=0)
    parser.add_argument("--hold-file", default=None)
    parser.add_argument("--fail-code", default=None)
    parser.add_argument("--log", default=None)
    parser.add_argument("--poll-ms", type=int, default=50)
    parser.add_argument("--slow-frames", type=int, default=0)
    parser.add_argument("--slow-frame-ms", type=int, default=0)
    parser.add_argument("--stall", action="store_true")
    parser.add_argument("--stall-after-ms", type=int, default=1000)
    parser.add_argument("--hold-activity", action="store_true")
    parser.add_argument("--heartbeat-stall", action="store_true")
    parser.add_argument("--heartbeat-steady", action="store_true")
    parser.add_argument("--heartbeat-ms", type=int, default=50)
    parser.add_argument("--heartbeat-rounds", type=int, default=8)
    args = parser.parse_args()
    spool = Path(args.spool)
    hold = Path(args.hold_file) if args.hold_file else None
    for sub in ("in", "out", "cancel"):
        (spool / sub).mkdir(parents=True, exist_ok=True)
    taken: set[str] = set()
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
                hashes = hashes_for(entry)
                if args.heartbeat_stall or args.heartbeat_steady:
                    if job_id in taken:
                        continue
                    taken.add(job_id)
                    work, staging = _begin_activity(spool, job_id)
                    (staging / "frames" / "frame-0000.png").write_bytes(FAKE_FRAME)
                    total = max(1, args.heartbeat_rounds)
                    if args.heartbeat_stall:
                        _write_heartbeat(work, 0, total)
                        # Simulate a dead renderer: its workspace remains, but
                        # no further heartbeat or result is ever written.
                        while True:
                            time.sleep(1)
                    for index in range(total):
                        _write_heartbeat(work, index + 1, total)
                        time.sleep(max(1, args.heartbeat_ms) / 1000)
                    shutil.rmtree(work, ignore_errors=True)
                    write_result(spool, job_id, mode or "", "done", None, hashes, staging=staging)
                    continue
                if args.stall or args.hold_activity:
                    if job_id in taken:
                        continue
                    taken.add(job_id)
                    work, staging = _begin_activity(spool, job_id)
                    (staging / "frames" / "frame-0000.png").write_bytes(FAKE_FRAME)
                    if args.stall:
                        # The renderer vanishes mid-job: it keeps the job held
                        # for a moment (the client observes the progress), then
                        # the held directories go away and no result is written.
                        time.sleep(args.stall_after_ms / 1000)
                        shutil.rmtree(work, ignore_errors=True)
                        shutil.rmtree(staging, ignore_errors=True)
                    continue
                if args.delay_ms:
                    time.sleep(args.delay_ms / 1000)
                cancel = spool / "cancel" / job_id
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
                elif args.slow_frames and args.slow_frame_ms:
                    # Picked up: hold the job like the real renderer and make
                    # observable progress (frames + heartbeat) every interval.
                    work, staging = _begin_activity(spool, job_id)
                    for index in range(args.slow_frames):
                        (staging / "frames" / f"frame-{index:04d}.png").write_bytes(FAKE_FRAME)
                        (work / "heartbeat").write_text(f"frame {index}\n", encoding="utf-8")
                        time.sleep(args.slow_frame_ms / 1000)
                    shutil.rmtree(work, ignore_errors=True)
                    write_result(spool, job_id, mode or "", "done", None, hashes, staging=staging)
                else:
                    write_result(spool, job_id, mode or "", "done", None, hashes)
                if args.log:
                    with open(args.log, "a", encoding="utf-8") as handle:
                        handle.write(job_id + "\n")
        time.sleep(args.poll_ms / 1000)


if __name__ == "__main__":
    main()
