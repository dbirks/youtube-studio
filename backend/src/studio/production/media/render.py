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
- ``deadline_s`` bounds the wait; when it passes, :class:`RenderDeadlineError`
  is raised and the job keeps running - a later call adopts it.
- Two workers at once: both compute the same job id, one directory wins the
  atomic rename, both wait for the same result.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import time as time_module
import uuid
from dataclasses import dataclass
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
    """The renderer did not answer within the deadline; the job keeps running."""

    def __init__(self, job_id: str, out_dir: Path, deadline_s: float) -> None:
        self.job_id = job_id
        self.out_dir = out_dir
        self.deadline_s = deadline_s
        super().__init__(
            f"job {job_id} did not finish within {deadline_s}s; it may still be running "
            "and can be adopted by calling render() again"
        )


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
) -> RenderOutcome:
    """Submit the job to the spool and wait for result.json (adopting reruns)."""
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

    cancel_path = spool / "cancel" / job_id
    cancel_written = False
    deadline = time_module.monotonic() + deadline_s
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
        if time_module.monotonic() >= deadline:
            raise RenderDeadlineError(job_id, out_dir, deadline_s)
        await asyncio.sleep(poll_interval_s)


def _resolve(path: str | Path | None) -> Path | None:
    return Path(path) if path is not None else None
