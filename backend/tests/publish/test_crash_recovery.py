"""SIGKILL crash recovery: kill a child process by PID, restart, still one video.

The child worker runs the real PublishOperation over real HTTP against the
fake server and persists its state in a JSON store directory, so a fresh
process can resume exactly where the killed one left off.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from conftest import TOKEN_MARKER

WORKER = Path(__file__).with_name("_worker.py")
BACKEND_DIR = Path(__file__).resolve().parents[2]


def write_spec(tmp_path, fake, token, files, intent, store_dir, chunk_size=256 * 1024):
    spec = {
        "base_url": fake.base_url,
        "token": token,
        "operation_id": "op1",
        "store_dir": str(store_dir),
        "render_path": str(files.render),
        "captions_path": str(files.captions) if files.captions else None,
        "chunk_size": chunk_size,
        "intent": {
            "revision_id": intent.revision_id,
            "render_sha256": intent.render_sha256,
            "captions_sha256": intent.captions_sha256,
            "title": intent.title,
            "description": intent.description,
            "tags": list(intent.tags),
            "category_id": intent.category_id,
            "language": intent.language,
            "channel_id": intent.channel_id,
            "privacy": intent.privacy,
            "publish_at": intent.publish_at.isoformat() if intent.publish_at else None,
            "playlist_ids": list(intent.playlist_ids),
            "contains_synthetic_media": intent.contains_synthetic_media,
        },
        "approval": {
            "intent_digest": intent.digest(),
            "approved_at": datetime.now(UTC).isoformat(),
        },
    }
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def start_worker(spec_path: Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, str(WORKER), str(spec_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(BACKEND_DIR),
    )


def wait_for(predicate, timeout_s: float = 30.0, interval: float = 0.01):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def kill_and_reap(proc: subprocess.Popen[bytes]) -> None:
    os.kill(proc.pid, signal.SIGKILL)
    proc.wait(timeout=10)


def test_sigkill_mid_upload_then_restart_yields_one_video(
    fake, http, tmp_path, token, file_factory, intent_factory, state
):
    http.post(f"{fake.base_url}/__test/seed", json={"playlists": ["pl1"]})
    files = file_factory(render_size=1024 * 1024)  # 4 chunks of 256 KiB
    intent = intent_factory(files)
    store_dir = tmp_path / "ops"
    spec = write_spec(tmp_path, fake, token, files, intent, store_dir)
    # Throttle makes the upload deterministic: the server pauses per chunk,
    # so the worker is reliably mid-upload when we kill it.
    http.post(f"{fake.base_url}/__test/faults", json={"set": {"throttle_chunks": {"seconds": 2.0}}})
    proc = start_worker(spec)
    try:
        saw_second_chunk = wait_for(
            lambda: any(
                r["method"] == "PUT" and (r["content_range"] or "").startswith("bytes 262144-")
                for r in http.get(f"{fake.base_url}/__test/requests").json()["requests"]
            )
        )
        assert saw_second_chunk, "worker never reached the second chunk"
        kill_and_reap(proc)
    finally:
        if proc.poll() is None:
            kill_and_reap(proc)
    # Clear the throttle and restart the same operation.
    http.post(f"{fake.base_url}/__test/faults", json={"clear": ["throttle_chunks"]})
    restarted = start_worker(spec)
    stdout, stderr = restarted.communicate(timeout=60)
    assert restarted.returncode == 0, stderr.decode()
    result = json.loads(stdout.decode())
    assert result["state"] == "complete"
    assert result["video_id"] == "fakevid0001"
    snapshot = state()
    assert snapshot["video_count"] == 1  # exactly one video after the crash
    assert TOKEN_MARKER not in stdout.decode() + stderr.decode()


def test_sigkill_after_last_byte_before_state_save_then_restart(
    fake, http, tmp_path, token, file_factory, intent_factory, state
):
    http.post(f"{fake.base_url}/__test/seed", json={"playlists": ["pl1"]})
    files = file_factory(render_size=512 * 1024)  # 2 chunks of 256 KiB
    intent = intent_factory(files)
    store_dir = tmp_path / "ops"
    spec = write_spec(tmp_path, fake, token, files, intent, store_dir)
    # The server stores the last chunk, then holds the 201: the worker is
    # killed after all bytes were sent but before it could save or receive.
    http.post(
        f"{fake.base_url}/__test/faults",
        json={"set": {"hold_final_response": {"seconds": 3.0}}},
    )
    proc = start_worker(spec)
    try:
        saw_final_chunk = wait_for(
            lambda: any(
                r["method"] == "PUT" and (r["content_range"] or "") == "bytes 262144-524287/524288"
                for r in http.get(f"{fake.base_url}/__test/requests").json()["requests"]
            )
        )
        assert saw_final_chunk, "worker never sent the final chunk"
        kill_and_reap(proc)
    finally:
        if proc.poll() is None:
            kill_and_reap(proc)
    http.post(f"{fake.base_url}/__test/faults", json={"clear": ["hold_final_response"]})
    restarted = start_worker(spec)
    stdout, stderr = restarted.communicate(timeout=60)
    assert restarted.returncode == 0, stderr.decode()
    result = json.loads(stdout.decode())
    # The status query replayed the original 201: same video, no re-upload.
    assert result["state"] == "complete"
    assert result["video_id"] == "fakevid0001"
    snapshot = state()
    assert snapshot["video_count"] == 1
    assert len(snapshot["sessions"]) == 1
    assert sum(1 for _ in snapshot["videos"]) == 1
    assert TOKEN_MARKER not in stdout.decode() + stderr.decode()


def test_sigkill_during_the_caption_step_then_restart_yields_one_video_and_one_track(
    fake, http, tmp_path, token, file_factory, intent_factory, state
):
    # Kill the worker while the caption insert is in flight; the restart
    # redoes the step idempotently: exactly one video, one caption track.
    http.post(f"{fake.base_url}/__test/seed", json={"playlists": ["pl1"]})
    files = file_factory(render_size=512 * 1024)
    intent = intent_factory(files)
    store_dir = tmp_path / "ops"
    spec = write_spec(tmp_path, fake, token, files, intent, store_dir)
    http.post(
        f"{fake.base_url}/__test/faults",
        json={"set": {"hold_captions": {"seconds": 3.0}}},
    )
    proc = start_worker(spec)
    try:
        saw_caption_insert = wait_for(
            lambda: any(
                r["path"] == "/upload/youtube/v3/captions"
                for r in http.get(f"{fake.base_url}/__test/requests").json()["requests"]
            )
        )
        assert saw_caption_insert, "worker never reached the caption step"
        kill_and_reap(proc)
    finally:
        if proc.poll() is None:
            kill_and_reap(proc)
    http.post(f"{fake.base_url}/__test/faults", json={"clear": ["hold_captions"]})
    restarted = start_worker(spec)
    stdout, stderr = restarted.communicate(timeout=60)
    assert restarted.returncode == 0, stderr.decode()
    result = json.loads(stdout.decode())
    assert result["state"] == "complete"
    snapshot = state()
    assert snapshot["video_count"] == 1
    assert len(snapshot["captions"]) == 1
    assert TOKEN_MARKER not in stdout.decode() + stderr.decode()


def test_sigkill_before_any_request_leaves_clean_state(
    fake, http, tmp_path, token, file_factory, intent_factory, state
):
    # Kill immediately: no session may exist, and a restart still completes.
    http.post(f"{fake.base_url}/__test/seed", json={"playlists": ["pl1"]})
    files = file_factory(render_size=512 * 1024)
    intent = intent_factory(files)
    store_dir = tmp_path / "ops"
    spec = write_spec(tmp_path, fake, token, files, intent, store_dir)
    http.post(f"{fake.base_url}/__test/faults", json={"set": {"throttle_chunks": {"seconds": 2.0}}})
    proc = start_worker(spec)
    try:
        wait_for(
            lambda: http.get(f"{fake.base_url}/__test/requests").json()["requests"],
            timeout_s=10.0,
        )
        kill_and_reap(proc)
    finally:
        if proc.poll() is None:
            kill_and_reap(proc)
    http.post(f"{fake.base_url}/__test/faults", json={"clear": ["throttle_chunks"]})
    restarted = start_worker(spec)
    stdout, _stderr = restarted.communicate(timeout=60)
    result = json.loads(stdout.decode())
    assert result["state"] == "complete"
    assert state()["video_count"] == 1
