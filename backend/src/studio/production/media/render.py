"""render(): put a job in the renderer spool, wait for its result.

Follows the renderer contract (docs/contracts/renderer.md): the job directory
is written under a dot-prefixed temporary name and renamed into
``<spool>/in/<job_id>/`` so a reader never observes half a job; the result is
read from ``<spool>/out/<job_id>/result.json``.

- Job ids come from the input hash (job.json, scene.ts, narration.wav and
  assets), so the same input always maps to the same job and a restart
  adopts the running job instead of starting a second one. The input hash
  record is computed exactly like the renderer's ``computeInputSha``.
- ``cancel`` (an asyncio.Event) writes the ``<spool>/cancel/<job_id>``
  marker; the renderer SIGKILLs the sandbox and writes a ``cancelled``
  result, which render() returns.
- The wait is progress-aware (seen live 2026-12: a healthy renderer on a
  swapping host failed a running job with "did not finish within 180.0s"):
  while the renderer reports the job as accepted/running - it works inside
  ``<spool>/.work/<job_id>-*`` and stages output in
  ``<spool>/out/.tmp-<job_id>-*`` for the whole sandbox run - or while the
  spool shows progress (frames written, a heartbeat/progress file updated,
  any file change inside those directories), render() keeps waiting. The
  wait only ends in failure when the renderer really cannot be contacted:
  nothing picked the job up within the quiet budget
  (:class:`RenderDeadlineError`, "could not be reached"), the job made
  progress and then went silent, its heartbeat became older than
  ``heartbeat_s`` (default 60 s), or the absolute hard cap passed
  (:class:`RenderTooSlowError`, "The renderer was too slow").
- ``deadline_s`` bounds only the initial wait for the renderer to pick the
  job up (together with ``quiet_s``); once the job is accepted/running or
  shows progress it is never failed for slowness alone. A failed wait leaves
  the job in the spool - a later call adopts it.
- Two workers at once: both compute the same job id, one directory wins the
  atomic rename, both wait for the same result.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import shutil
import time as time_module
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
#: Job ids are "job-" + the 64-hex input hash (contract-compatible name).
JOB_ID_PREFIX = "job-"


class RenderJobError(Exception):
    """Plain-sentence problems with the render job itself."""

    def __init__(self, messages: list[str]) -> None:
        self.messages = list(messages)
        super().__init__(" ".join(messages) or "the render job is not valid")


class JobScene(BaseModel):
    id: str
    title: str
    start_ms: int
    end_ms: int


class JobCue(BaseModel):
    start_ms: int
    end_ms: int
    text: str


class RenderJob(BaseModel):
    """Everything job.json holds besides the mode."""

    model_config = ConfigDict(extra="forbid")

    duration_ms: int
    seed: float
    scenes: list[JobScene]
    cues: list[JobCue]
    markers: dict[str, float] = Field(default_factory=dict)
    palette: dict[str, str] | None = None
    frames_ms: list[int] | None = None
    poster_ms: int | None = None


class RenderResult(BaseModel):
    """result.json as written by the renderer (docs/contracts/renderer.md)."""

    model_config = ConfigDict(extra="ignore")

    contract: int = 1
    job_id: str = ""
    mode: str | None = None
    state: str = "failed"
    error: dict | None = None
    hashes: dict = Field(default_factory=dict)
    timings: dict = Field(default_factory=dict)
    layout_problems: list[dict] = Field(default_factory=list)
    layout_summary: dict | None = None
    ffprobe: dict | None = None
    report: str | None = None

    @property
    def video_sha256(self) -> str | None:
        """sha256 of the rendered video file (Revision.render_sha256 source)."""
        output = self.hashes.get("output") or {}
        value = output.get("video_sha256")
        return value if isinstance(value, str) else None

    outputs: dict = Field(default_factory=dict)


@dataclass(frozen=True)
class RenderOutcome:
    job_id: str
    input_sha256: str
    out_dir: Path
    result: RenderResult

    @property
    def state(self) -> str:
        return self.result.state

    @property
    def error_code(self) -> str | None:
        error = self.result.error
        return str(error.get("code")) if isinstance(error, dict) else None


class RenderDeadlineError(Exception):
    """The renderer could not be reached: it never picked the job up.

    Raised only when nothing in the spool shows renderer activity (no
    ``.work``/staging directory, no progress files) within the quiet budget.
    The job stays in the spool; a later call adopts it if a renderer shows
    up.
    """

    def __init__(self, job_id: str, out_dir: Path, deadline_s: float) -> None:
        self.job_id = job_id
        self.out_dir = out_dir
        self.deadline_s = deadline_s
        super().__init__(
            f"job {job_id} was not picked up from the spool within {deadline_s:g}s; "
            "nothing in the spool shows renderer activity, so the renderer is "
            "treated as unreachable; the job stays in the spool and a later "
            "render() call can adopt it"
        )


class RenderTooSlowError(Exception):
    """A renderer job that was accepted/running but stopped making progress.

    Never raised for a job that is still making progress: the spool shows
    frames written / heartbeat updated while the job is held, and the wait
    extends. Raised when the job went silent for the quiet budget, or when
    the absolute hard cap passed. The job may still be running; a later call
    adopts it. A stale ``progress.json`` heartbeat is also a silence signal,
    even when the renderer left its ``.work`` directory behind.
    """

    def __init__(
        self,
        job_id: str,
        out_dir: Path,
        quiet_s: float,
        cap_s: float | None = None,
        heartbeat_s: float | None = None,
    ) -> None:
        self.job_id = job_id
        self.out_dir = out_dir
        self.quiet_s = quiet_s
        self.cap_s = cap_s
        self.heartbeat_s = heartbeat_s
        if heartbeat_s is not None:
            label = f"heartbeat older than {heartbeat_s:g} s"
        else:
            label = f"no progress for {_quiet_label(quiet_s)}"
        if cap_s is not None:
            tail = f"; the {_quiet_label(cap_s)} cap was reached"
        else:
            tail = ""
        super().__init__(
            f"The renderer was too slow ({label}{tail}); job {job_id} "
            "may still be running and can be adopted by calling render() again"
        )


def _quiet_label(seconds: float) -> str:
    """A quiet stretch in owner words: whole minutes once it reaches 90 s."""
    if seconds >= 90:
        return f"{seconds / 60:.0f} min"
    return f"{seconds:.0f} s"


#: A renderer heartbeat must be refreshed at least this often. The renderer
#: writes every second; 60 s allows for a loaded host without waiting for the
#: absolute render cap (env ``STUDIO_RENDERER_HEARTBEAT_S``).
DEFAULT_HEARTBEAT_S = 60.0
#: No-progress budget before a job is called too slow / unreachable (env
#: ``STUDIO_RENDERER_QUIET_S``). The renderer's own wall timeout bounds a
#: held job; a job that is held keeps waiting regardless (see render()).
DEFAULT_QUIET_S = 180.0
#: Absolute cap for one wait: a final render may legitimately take many
#: minutes on a loaded host (env ``STUDIO_RENDERER_HARD_CAP_S``).
DEFAULT_HARD_CAP_S_FINAL = 2700.0  # 45 min
DEFAULT_HARD_CAP_S_PREVIEW = 900.0  # 15 min


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _dir_activity(dir_path: Path) -> list[tuple[str, int, int]]:
    """(rel path, size, mtime_ns) of every file under *dir_path*, sorted.

    Any change to this record (a frame written, a heartbeat file updated)
    means the renderer is making progress on the job.
    """
    out: list[tuple[str, int, int]] = []
    try:
        for path in sorted(dir_path.rglob("*")):
            try:
                if path.is_file():
                    stat = path.stat()
                    out.append(
                        (path.relative_to(dir_path).as_posix(), stat.st_size, stat.st_mtime_ns)
                    )
            except OSError:
                continue
    except OSError:
        pass
    return out


def _heartbeat_epoch(value: object) -> float | None:
    """Read an ISO timestamp or a Unix seconds/milliseconds timestamp."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        timestamp = float(value)
        if abs(timestamp) > 1e11:
            timestamp /= 1000
        return timestamp if math.isfinite(timestamp) else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        timestamp = float(text)
    except ValueError:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.timestamp()
    if abs(timestamp) > 1e11:
        timestamp /= 1000
    return timestamp if math.isfinite(timestamp) else None


def _heartbeat_file_age(path: Path, now: float) -> float | None:
    """Age of one heartbeat, falling back to its mtime for old/invalid JSON."""
    try:
        stat = path.stat()
    except OSError:
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = None
    timestamp = _heartbeat_epoch(raw.get("timestamp")) if isinstance(raw, dict) else None
    if timestamp is None:
        timestamp = stat.st_mtime
    return max(0.0, now - timestamp)


def _heartbeat_age(spool: Path, job_id: str, now: float) -> float | None:
    """Age of the freshest heartbeat for *job_id*, or None for legacy jobs."""
    work_dir = spool / ".work"
    try:
        entries = sorted(work_dir.iterdir()) if work_dir.is_dir() else []
    except OSError:
        return None
    ages: list[float] = []
    for entry in entries:
        if not entry.is_dir() or not entry.name.startswith(f"{job_id}-"):
            continue
        age = _heartbeat_file_age(entry / "progress.json", now)
        if age is not None:
            ages.append(age)
    # A fresh workspace keeps a job alive even if an older workspace remains.
    return min(ages) if ages else None


def _spool_activity(spool: Path, job_id: str) -> tuple[bool, tuple]:
    """(held, fingerprint) of renderer activity for one job in the spool.

    ``held`` is True while the renderer has the job: it works inside
    ``<spool>/.work/<job_id>-*`` and stages output in
    ``<spool>/out/.tmp-<job_id>-*`` for the whole sandbox run
    (docs/contracts/renderer.md), so either existing means the job was
    picked up and is accepted/running - however long that takes. The
    fingerprint changes whenever any of those files (or a
    ``progress.json`` heartbeat next to the job) is written or updated.
    """
    held = False
    parts: list[tuple[str, int, int]] = []
    try:
        out_dir = spool / "out"
        entries = sorted(out_dir.iterdir()) if out_dir.is_dir() else []
    except OSError:
        entries = []
    for entry in entries:
        if entry.is_dir() and entry.name.startswith(f".tmp-{job_id}-"):
            held = True
            parts.extend(_dir_activity(entry))
    try:
        work_dir = spool / ".work"
        entries = sorted(work_dir.iterdir()) if work_dir.is_dir() else []
    except OSError:
        entries = []
    for entry in entries:
        if entry.is_dir() and entry.name.startswith(f"{job_id}-"):
            held = True
            parts.extend(_dir_activity(entry))
    heartbeat = spool / "in" / job_id / "progress.json"
    try:
        stat = heartbeat.stat()
        parts.append(("progress.json", stat.st_size, stat.st_mtime_ns))
    except OSError:
        pass
    return held, tuple(parts)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compute_input_sha(hashes: dict) -> str:
    """Same record and encoding as the renderer's computeInputSha()."""
    record = {
        "job_json": hashes["job_json"],
        "scene_ts": hashes["scene_ts"],
        "narration_wav": hashes["narration_wav"],
        "assets": dict(sorted((hashes.get("assets") or {}).items())),
    }
    canonical = json.dumps(record, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def canonical_job_bytes(job: RenderJob, mode: str) -> bytes:
    payload = {"mode": mode, **job.model_dump(exclude_none=True)}
    canonical = json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
    return (canonical + "\n").encode("utf-8")


def validate_render_job(job: RenderJob, mode: str) -> None:
    errors: list[str] = []
    if mode not in ("preview", "final"):
        errors.append(f"mode must be 'preview' or 'final', got {mode!r}")
    if not 100 <= job.duration_ms <= 120000:
        errors.append(f"duration_ms must be an integer in [100, 120000], got {job.duration_ms}")
    if not job.scenes:
        errors.append("the job needs at least one scene")
    seen: set[str] = set()
    for index, scene in enumerate(job.scenes):
        if scene.id in seen:
            errors.append(f"duplicate scene id '{scene.id}'")
        seen.add(scene.id)
        if not 0 <= scene.start_ms < scene.end_ms <= job.duration_ms:
            errors.append(f"scenes[{index}] must satisfy 0 <= start_ms < end_ms <= duration_ms")
    for index, cue in enumerate(job.cues):
        if not 0 <= cue.start_ms < cue.end_ms <= job.duration_ms:
            errors.append(f"cues[{index}] must satisfy 0 <= start_ms < end_ms <= duration_ms")
    for name, value in job.markers.items():
        if not 0 <= value <= job.duration_ms:
            errors.append(f"markers['{name}'] must be a number in [0, duration_ms]")
    if job.poster_ms is not None and not 0 <= job.poster_ms <= job.duration_ms:
        errors.append("poster_ms must be in [0, duration_ms]")
    if job.frames_ms:
        for value in job.frames_ms:
            if not 0 <= value <= job.duration_ms:
                errors.append("frames_ms entries must be in [0, duration_ms]")
                break
    if errors:
        raise RenderJobError(errors)


def _list_asset_files(assets_dir: Path) -> list[Path]:
    return sorted(
        path for path in assets_dir.rglob("*") if path.is_file() and not path.is_symlink()
    )


def _hash_inputs(
    job_bytes: bytes, scene_code: str, narration_path: Path, assets_dir: Path | None
) -> dict:
    assets: dict[str, str] = {}
    if assets_dir is not None and assets_dir.is_dir():
        for path in _list_asset_files(assets_dir):
            rel = path.relative_to(assets_dir).as_posix()
            assets[rel] = sha256_bytes(path.read_bytes())
    return {
        "job_json": sha256_bytes(job_bytes),
        "scene_ts": sha256_bytes(scene_code.encode("utf-8")),
        "narration_wav": sha256_bytes(narration_path.read_bytes()),
        "assets": assets,
    }


def _write_job_dir(
    spool: Path,
    job_id: str,
    job_bytes: bytes,
    scene_code: str,
    narration_path: Path,
    assets_dir: Path | None,
) -> bool:
    """Atomically place the job; False when another worker placed it first."""
    in_dir = spool / "in" / job_id
    if in_dir.exists():
        return False
    tmp = spool / "in" / f".tmp-{uuid.uuid4().hex}"
    tmp.mkdir(parents=True)
    try:
        (tmp / "job.json").write_bytes(job_bytes)
        (tmp / "scene.ts").write_text(scene_code, encoding="utf-8")
        shutil.copyfile(narration_path, tmp / "narration.wav")
        if assets_dir is not None and assets_dir.is_dir():
            for path in _list_asset_files(assets_dir):
                target = tmp / "assets" / path.relative_to(assets_dir)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
        os.replace(tmp, in_dir)
    except OSError:
        # Another worker renamed its copy first; the job content is identical.
        shutil.rmtree(tmp, ignore_errors=True)
        return not in_dir.exists()
    return True


def _read_result(result_path: Path) -> RenderResult | None:
    try:
        return RenderResult.model_validate_json(result_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


async def render(
    job: RenderJob,
    mode: str,
    *,
    scene_code: str,
    narration_path: str | Path,
    spool: str | Path,
    assets_dir: str | Path | None = None,
    deadline_s: float = 600.0,
    cancel: asyncio.Event | None = None,
    poll_interval_s: float = 0.2,
    quiet_s: float | None = None,
    hard_cap_s: float | None = None,
    heartbeat_s: float | None = None,
) -> RenderOutcome:
    """Submit the job to the spool and wait for result.json (adopting reruns).

    The wait is progress-aware: while the renderer holds the job (accepted/
    running) or the spool shows progress for it, render() keeps waiting up
    to *hard_cap_s* (default 45 min for final, 15 min for preview). *quiet_s*
    (default 180 s, env ``STUDIO_RENDERER_QUIET_S``) is the no-progress budget
    used once the job was picked up and then went silent, and together with
    *deadline_s* it bounds the initial wait for the renderer to pick the job
    up at all - only that first case fails as "could not be reached"
    (:class:`RenderDeadlineError`). *hard_cap_s* (env
    ``STUDIO_RENDERER_HARD_CAP_S``) is the absolute cap; passing it fails the
    wait as :class:`RenderTooSlowError`. *heartbeat_s* (default 60 s, env
    ``STUDIO_RENDERER_HEARTBEAT_S``) independently bounds the age of the
    renderer's ``.work/<job>-*/progress.json`` heartbeat. A job that is making
    progress is never failed before then.
    """
    validate_render_job(job, mode)
    narration_path = Path(narration_path)
    spool = Path(spool)
    for sub in ("in", "out", "cancel"):
        (spool / sub).mkdir(parents=True, exist_ok=True)

    job_bytes = canonical_job_bytes(job, mode)
    hashes = _hash_inputs(job_bytes, scene_code, narration_path, _resolve(assets_dir))
    input_sha = compute_input_sha(hashes)
    job_id = JOB_ID_PREFIX + input_sha
    if not JOB_ID_RE.match(job_id):  # pragma: no cover - prefix + hex always matches
        raise RenderJobError([f"generated job id {job_id!r} is not a safe name"])

    _write_job_dir(spool, job_id, job_bytes, scene_code, narration_path, _resolve(assets_dir))

    out_dir = spool / "out" / job_id
    result_path = out_dir / "result.json"
    stored = _read_result(result_path)
    if stored is not None and stored.hashes.get("input_sha256") == input_sha:
        return RenderOutcome(job_id=job_id, input_sha256=input_sha, out_dir=out_dir, result=stored)

    quiet = (
        quiet_s if quiet_s is not None else _env_float("STUDIO_RENDERER_QUIET_S", DEFAULT_QUIET_S)
    )
    if hard_cap_s is None:
        hard_cap_s = _env_float(
            "STUDIO_RENDERER_HARD_CAP_S",
            DEFAULT_HARD_CAP_S_FINAL if mode == "final" else DEFAULT_HARD_CAP_S_PREVIEW,
        )
    cap = hard_cap_s
    heartbeat_timeout = (
        heartbeat_s
        if heartbeat_s is not None
        else _env_float("STUDIO_RENDERER_HEARTBEAT_S", DEFAULT_HEARTBEAT_S)
    )
    # The legacy deadline bounds only the wait for the renderer to pick the
    # job up; once it is accepted/running the progress-aware budget governs.
    unreachable_after = min(deadline_s, quiet)
    start = time_module.monotonic()
    last_progress: float | None = None
    last_fingerprint: tuple = ()
    pickup_seen = False
    cancel_path = spool / "cancel" / job_id
    cancel_written = False
    while True:
        result = _read_result(result_path)
        if result is not None and result.hashes.get("input_sha256") == input_sha:
            return RenderOutcome(
                job_id=job_id, input_sha256=input_sha, out_dir=out_dir, result=result
            )
        if cancel is not None and cancel.is_set() and not cancel_written:
            if not cancel_path.exists():
                await asyncio.to_thread(cancel_path.write_bytes, b"")
            cancel_written = True
        now = time_module.monotonic()
        wall_now = time_module.time()
        held, fingerprint = await asyncio.to_thread(_spool_activity, spool, job_id)
        heartbeat_age = await asyncio.to_thread(_heartbeat_age, spool, job_id, wall_now)
        if fingerprint and fingerprint != last_fingerprint:
            last_fingerprint = fingerprint
            last_progress = now
        if heartbeat_age is not None:
            if heartbeat_age > heartbeat_timeout:
                raise RenderTooSlowError(
                    job_id,
                    out_dir,
                    heartbeat_age,
                    heartbeat_s=heartbeat_timeout,
                )
            # A fresh heartbeat is liveness even if its frame counts are unchanged.
            last_progress = now
        if held:
            pickup_seen = True
        elapsed = now - start
        if elapsed > cap:
            raise RenderTooSlowError(
                job_id, out_dir, now - (last_progress if last_progress is not None else start), cap
            )
        quiet_elapsed = elapsed if last_progress is None else now - last_progress
        if not held:
            if last_progress is None and not pickup_seen:
                # Nothing in the spool shows the renderer ever saw the job:
                # the renderer really cannot be contacted.
                if elapsed > unreachable_after:
                    raise RenderDeadlineError(job_id, out_dir, unreachable_after)
            elif quiet_elapsed > quiet:
                # The job was picked up (or showed progress) and then went
                # silent: a slow renderer, not an unreachable one.
                raise RenderTooSlowError(job_id, out_dir, quiet_elapsed)
        await asyncio.sleep(poll_interval_s)


def _resolve(path: str | Path | None) -> Path | None:
    return Path(path) if path is not None else None
