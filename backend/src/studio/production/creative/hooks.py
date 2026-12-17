"""Deterministic crash-test hooks for the creative production workflows.

No-ops in production: only active when ``STUDIO_CREATIVE_HOOK_DIR`` is set.
A step can pause until a release file appears (or SIGKILL arrives), which lets
offline tests kill each durable step and restart the same DBOS workflow.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def _hook_dir() -> Path | None:
    raw = os.environ.get("STUDIO_CREATIVE_HOOK_DIR", "").strip()
    if not raw:
        return None
    path = Path(raw)
    path.mkdir(parents=True, exist_ok=True)
    return path


def record_marker(name: str, data: dict[str, Any] | None = None) -> None:
    hdir = _hook_dir()
    if hdir is None:
        return
    safe = name.replace("/", "_").replace(":", "_")
    payload = {"name": name, "pid": os.getpid(), "ts": time.time(), **(data or {})}
    tmp = hdir / f".{safe}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, hdir / f"{safe}.json")


def maybe_pause(step_name: str) -> None:
    target = os.environ.get("STUDIO_CREATIVE_PAUSE_STEP", "").strip()
    if not target or target != step_name:
        return
    hdir = _hook_dir()
    safe = step_name.replace(":", "_")
    record_marker(f"paused:{step_name}")
    release = hdir / f"release_{safe}" if hdir is not None else None
    deadline = time.time() + 90.0
    while time.time() < deadline:
        if release is not None and release.exists():
            return
        time.sleep(0.05)


def paused(step_name: str) -> bool:
    target = os.environ.get("STUDIO_CREATIVE_PAUSE_STEP", "").strip()
    return bool(target) and target == step_name
