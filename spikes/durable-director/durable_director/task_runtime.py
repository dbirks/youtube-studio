"""Shared task-side app writes: artifacts, idempotent event append, step observations."""

from __future__ import annotations

import asyncio
import hashlib
import os
from typing import Any

from . import db
from .config import SLOW_CHILD_DELAY_S
from .contracts import ChildArtifact, ChildTaskSpec, child_artifact


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def parse_prompt_spec(prompt: Any) -> ChildTaskSpec:
    """Child agents receive the task spec as a JSON UserPromptPart."""
    if isinstance(prompt, str):
        return ChildTaskSpec.model_validate_json(prompt)
    if isinstance(prompt, (list, tuple)):
        for item in prompt:
            if isinstance(item, str) and item.startswith("{"):
                try:
                    return ChildTaskSpec.model_validate_json(item)
                except Exception:
                    pass
    raise ValueError(f"cannot parse ChildTaskSpec from prompt: {prompt!r}")


def _idempotent() -> bool:
    return env("SPIKE_IDEMPOTENCY", "on") != "off"


def _artifact_id(run_id: str, task_id: str, attempt: int) -> str:
    key = f"{run_id}:{task_id}:artifact"
    return key if _idempotent() else f"{key}:attempt-{attempt}"


def _event_key(task_id: str, suffix: str, attempt: int) -> str:
    key = f"{task_id}:{suffix}"
    return key if _idempotent() else f"{key}:attempt-{attempt}"


async def next_attempt(
    run_id: str, workflow_id: str | None, task_id: str, step_name: str
) -> int:
    db.record_step_attempt(run_id, workflow_id, task_id, step_name)
    return db.step_attempt_count(run_id, task_id, step_name)


def _should_crash_after_effect(spec: ChildTaskSpec) -> bool:
    return (
        env("SPIKE_SCENARIO") == "crash"
        and env("SPIKE_CRASH_POINT") == "after_effect"
        and env("SPIKE_SLOW_STAGE", "model") == "artifact"
        and spec.kind == env("SPIKE_SLOW_KIND", "research")
    )


async def write_artifact_effect(
    *,
    run_id: str,
    workflow_id: str | None,
    spec: ChildTaskSpec,
    content: str | None = None,
    extra: str = "",
) -> dict[str, Any]:
    """Write artifact + event idempotently (or naively when SPIKE_IDEMPOTENCY=off)."""
    attempt = await next_attempt(run_id, workflow_id, spec.task_id, f"artifact.write.{spec.kind}")
    artifact = child_artifact(spec, extra)
    body = content or artifact.content
    digest = hashlib.sha256(body.encode()).hexdigest()
    op_key = f"{run_id}:{spec.task_id}:artifact"
    aid = _artifact_id(run_id, spec.task_id, attempt)
    ekey = _event_key(spec.task_id, "artifact", attempt)
    if _idempotent():
        db.create_effect_intent(op_key, run_id, spec.task_id, spec.expected_artifact)
        db.write_artifact_safe(aid, run_id, spec.task_id, spec.expected_artifact, digest, body)
        db.record_safe_effect(op_key, run_id, spec.task_id, spec.expected_artifact, {"content_hash": digest})
    else:
        db.write_artifact_naive(aid, run_id, spec.task_id, spec.expected_artifact, digest, body)
        db.record_naive_effect(run_id, spec.task_id, spec.expected_artifact, attempt)
    seq = db.append_event(
        run_id,
        ekey,
        "artifact.written",
        {
            "task_id": spec.task_id,
            "kind": spec.kind,
            "artifact_id": aid,
            "artifact_kind": spec.expected_artifact,
            "content_hash": digest,
            "attempt": attempt,
        },
    )
    burst = int(env("SPIKE_EVENT_BURST", "0") or "0")
    for i in range(burst):
        db.append_event(
            run_id,
            f"{spec.task_id}:progress:{i}",
            "progress",
            {"task_id": spec.task_id, "i": i},
        )
        if i % 3 == 0:
            await asyncio.sleep(0.01)
    if _should_crash_after_effect(spec) and attempt == 1:
        db.set_marker(run_id, "effect_written", {"task_id": spec.task_id, "attempt": attempt, "seq": seq})
        await asyncio.sleep(SLOW_CHILD_DELAY_S)
    if _idempotent():
        db.finish_effect_intent(op_key)
    return {
        "artifact_id": aid,
        "event_seq": seq,
        "attempt": attempt,
        "artifact": artifact.model_dump(mode="json"),
    }


def mark_started(run_id: str, task_id: str, spec: ChildTaskSpec) -> None:
    db.mark_task_started(task_id)
    db.append_event(
        run_id,
        f"task.started:{task_id}",
        "task.started",
        {"task_id": task_id, "kind": spec.kind, "capabilities": spec.capabilities},
    )
    db.set_marker(run_id, f"task_started:{spec.kind}", True)


def mark_completed(run_id: str, task_id: str, spec: ChildTaskSpec, result: dict[str, Any]) -> None:
    db.close_task_window(task_id, "completed", result)
    db.append_event(
        run_id,
        f"task.completed:{task_id}",
        "task.completed",
        {"task_id": task_id, "kind": spec.kind, "artifact_id": result.get("artifact_id")},
    )
    db.set_marker(run_id, f"task_done:{spec.kind}", True)


def mark_refused(run_id: str, task_id: str | None, reason: str, detail: str) -> None:
    db.append_event(
        run_id,
        f"grant.refused:{task_id or 'plan'}:{reason}",
        "grant.refused",
        {"task_id": task_id, "reason": reason, "detail": detail},
    )
    db.set_marker(run_id, "grant_refused", {"task_id": task_id, "reason": reason, "detail": detail})
    db.set_run_status(run_id, "refused", error=detail)


def finish_run(run_id: str, status: str = "completed", result: Any = None, error: str | None = None) -> None:
    db.append_event(
        run_id,
        "run.finished",
        "run.finished",
        {"status": status, "result": result, "error": error},
    )
    db.set_run_status(run_id, status, error=error)


def child_artifact_from_result(spec: ChildTaskSpec, result: Any) -> ChildArtifact:
    if isinstance(result, ChildArtifact):
        return result
    if isinstance(result, dict):
        return ChildArtifact.model_validate(result)
    if isinstance(result, str):
        return ChildArtifact.model_validate_json(result)
    raise TypeError(f"unexpected child result {type(result)!r}")
