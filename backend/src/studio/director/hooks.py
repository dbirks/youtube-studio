"""Optional test hooks for deterministic SIGKILL crash points in workflows."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def _hook_dir() -> Path | None:
    raw = os.environ.get("STUDIO_DIRECTOR_HOOK_DIR", "").strip()
    if not raw:
        return None
    p = Path(raw)
    p.mkdir(parents=True, exist_ok=True)
    return p


def record_marker(name: str, data: dict[str, Any] | None = None) -> None:
    """Write a marker file when STUDIO_DIRECTOR_HOOK_DIR is configured (no-op in prod)."""
    hdir = _hook_dir()
    if hdir is None:
        return
    safe = name.replace("/", "_").replace(":", "_")
    target = hdir / f"{safe}.json"
    tmp = hdir / f".{safe}.{os.getpid()}.tmp"
    payload = {"name": name, "pid": os.getpid(), "ts": time.time(), **(data or {})}
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, target)


def maybe_pause(step_name: str) -> None:
    """In crash tests, pause at *step_name* until killed or released."""
    pause_target = os.environ.get("STUDIO_DIRECTOR_PAUSE_STEP", "").strip()
    if not pause_target or pause_target != step_name:
        return
    hdir = _hook_dir()
    record_marker(f"paused:{step_name}")
    # If release file exists (set after restart), do not pause again.
    if hdir is not None and (hdir / f"release_{step_name.replace(':', '_')}").exists():
        return
    deadline = time.time() + 60.0
    while time.time() < deadline:
        if hdir is not None and (hdir / f"release_{step_name.replace(':', '_')}").exists():
            return
        time.sleep(0.05)
