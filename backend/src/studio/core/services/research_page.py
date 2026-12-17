"""Research page assembly: what the director found during a research run.

Contract: docs/contracts/app.md (ResearchPage, ``GET /api/projects/{id}/research``).

Everything here is a plain read of rows the director already persisted: the
``claim``, ``source`` and ``task`` tables plus artifact kinds ``mental_object``,
``claim_ledger``, ``treatments``, ``task_note``, ``triage`` and ``calculation``.
A part the director never wrote is ``null`` (or absent); nothing is invented.

Task results mirror what actually happened: ``done`` tasks report what they
found from their ``task_note`` artifact; a ``failed`` or ``cancelled`` task that
left a note is ``partial`` (the contract keeps partial results with a plain
words reason); a task with no note and a failure is ``failed`` with the error
as the reason.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.models import Artifact, Claim, Message, Project, Run, Source, Task
from studio.core.services.serializers import opt_rfc3339
from studio.errors import ApiError

_CLAIM_FIELDS = ("id", "text", "status", "quote", "quote_verified", "locator")


async def _load_project(session: AsyncSession, project_id: uuid.UUID) -> Project:
    proj = (
        await session.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if proj is None:
        raise ApiError(404, "not_found", "project not found", project_id=str(project_id))
    return proj


def _latest_by_kind(artifacts: list[Artifact]) -> dict[str, Artifact]:
    """Newest artifact per kind (input must be ordered by created_at ascending)."""
    newest: dict[str, Artifact] = {}
    for art in artifacts:
        newest[art.kind] = art  # last one wins: newest created_at
    return newest


def _task_notes(artifacts: list[Artifact]) -> dict[uuid.UUID, dict]:
    """Latest task_note content per task id."""
    notes: dict[uuid.UUID, dict] = {}
    for art in artifacts:
        if art.kind == "task_note" and art.task_id is not None and isinstance(art.content, dict):
            notes[art.task_id] = art.content
    return notes


def _task_summary(note: dict | None) -> str | None:
    if not isinstance(note, dict):
        return None
    summary = note.get("summary")
    if isinstance(summary, str) and summary.strip():
        return summary.strip()
    findings = note.get("findings")
    if isinstance(findings, list):
        for item in findings:
            if isinstance(item, str) and item.strip():
                return item.strip()
    return None


def _task_result(task: Task, note: dict | None) -> tuple[str, str | None]:
    """(result, reason) for one task, in plain words.

    ``done`` tasks are done. A failed or cancelled task that kept a task_note
    is ``partial``: the work stopped but some results survived. Everything else
    reports its state; ``reason`` explains a failure or cancellation.
    """
    state = task.state
    if state == "done":
        return "done", None
    if state in ("failed", "cancelled"):
        has_note = isinstance(note, dict) and bool(
            _task_summary(note) or note.get("findings") or note.get("notes")
        )
        if has_note:
            return "partial", task.error or f"The task was {state}."
        if state == "failed":
            return "failed", task.error or "The task failed without leaving a reason."
        return "cancelled", task.error or "The task was cancelled."
    return state, None  # queued / running, reported as they are


def _open_points(triage: Artifact | None) -> list[dict] | None:
    """Unanswered questions from the triage artifact; None when there is none."""
    if triage is None or not isinstance(triage.content, dict):
        return None
    items = triage.content.get("items")
    if not isinstance(items, list):
        return None
    points: list[dict] = []
    for item in items:
        if not isinstance(item, dict) or item.get("choice_id") is not None:
            continue  # answered
        if not (item.get("unclear") or isinstance(item.get("question"), dict)):
            continue
        question = item.get("question") if isinstance(item.get("question"), dict) else {}
        choices = question.get("choices")
        points.append(
            {
                "prompt": question.get("prompt") or item.get("goal"),
                "choices": [
                    {"id": choice.get("id"), "label": choice.get("label")}
                    for choice in choices
                    if isinstance(choice, dict)
                ]
                if isinstance(choices, list)
                else [],
                "assumption": question.get("assumption_so_far") or item.get("assumption"),
            }
        )
    return points


async def _note_and_answer(
    session: AsyncSession, project_id: uuid.UUID, triage: Artifact | None, run_note: str | None
) -> tuple[dict | None, str | None]:
    """The owner's note (what was asked) and the director's answer/summary."""
    note: dict | None = None
    if triage is not None and isinstance(triage.content, dict):
        items = triage.content.get("items")
        if isinstance(items, list) and items and isinstance(items[0], dict):
            quote = items[0].get("quote")
            if isinstance(quote, str) and quote.strip():
                note = {"text": quote.strip(), "at": opt_rfc3339(triage.created_at)}
    if note is None and run_note is not None and run_note.strip():
        note = {"text": run_note.strip(), "at": None}
    owner_msg = (
        (
            await session.execute(
                select(Message)
                .where(Message.project_id == project_id, Message.role == "owner")
                .order_by(Message.created_at.asc(), Message.id.asc())
            )
        )
        .scalars()
        .first()
    )
    if owner_msg is not None and owner_msg.text.strip():
        note = {"text": owner_msg.text.strip(), "at": opt_rfc3339(owner_msg.created_at)}
    director_msg = (
        (
            await session.execute(
                select(Message)
                .where(Message.project_id == project_id, Message.role == "director")
                .order_by(Message.created_at.desc(), Message.id.desc())
            )
        )
        .scalars()
        .first()
    )
    answer = director_msg.text.strip() if director_msg is not None else None
    return note, answer or None


def _claim_calculation(claim: Claim, calculations: dict[uuid.UUID, dict]) -> dict | None:
    """The worked-out calculation behind a claim, via its ``calculation:`` locator."""
    locator = claim.locator or ""
    if not locator.startswith("calculation:"):
        return None
    try:
        artifact_id = uuid.UUID(locator.removeprefix("calculation:").strip())
    except ValueError:
        return None
    content = calculations.get(artifact_id)
    if not isinstance(content, dict):
        return None
    return {
        "unit": content.get("unit"),
        "claim": content.get("claim"),
        "inputs": content.get("inputs"),
        "result": content.get("result"),
        "expression": content.get("expression"),
    }


def _claims_from_ledger(ledger: Artifact | None, sources: dict[uuid.UUID, Source]) -> list[dict]:
    """Fallback when claim rows were never persisted but the ledger artifact exists."""
    if ledger is None or not isinstance(ledger.content, dict):
        return []
    items = ledger.content.get("claims")
    if not isinstance(items, list):
        return []
    claims: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        source_id = item.get("source_id")
        if isinstance(source_id, str):
            try:
                source_id = uuid.UUID(source_id)
            except ValueError:
                source_id = None
        source = sources.get(source_id) if isinstance(source_id, uuid.UUID) else None
        claims.append(
            {
                "id": str(item.get("id", "")),
                "text": item.get("text"),
                "status": item.get("status") or "assumed",
                "quote": item.get("quote"),
                "quote_verified": bool(item.get("quote_verified", False)),
                "locator": item.get("locator"),
                "source": (
                    {"id": str(source.id), "title": source.title, "url": source.url}
                    if source is not None
                    else None
                ),
                "calculation": None,
            }
        )
    return claims


async def get_research_page(session: AsyncSession, project_id: uuid.UUID) -> dict[str, Any]:
    proj = await _load_project(session, project_id)

    artifacts = (
        (
            await session.execute(
                select(Artifact)
                .where(Artifact.project_id == proj.id)
                .order_by(Artifact.created_at.asc(), Artifact.id.asc())
            )
        )
        .scalars()
        .all()
    )
    newest = _latest_by_kind(list(artifacts))
    notes_by_task = _task_notes(list(artifacts))
    calculations: dict[uuid.UUID, dict] = {
        art.id: art.content
        for art in artifacts
        if art.kind == "calculation" and isinstance(art.content, dict)
    }

    triage = newest.get("triage")
    run = (
        (
            await session.execute(
                select(Run).where(Run.project_id == proj.id).order_by(Run.created_at.desc())
            )
        )
        .scalars()
        .first()
    )
    note, answer = await _note_and_answer(session, proj.id, triage, run.note if run else None)

    sources = (
        (
            await session.execute(
                select(Source).where(Source.project_id == proj.id).order_by(Source.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    source_by_id = {source.id: source for source in sources}

    claim_rows = (
        (
            await session.execute(
                select(Claim).where(Claim.project_id == proj.id).order_by(Claim.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    if claim_rows:
        claims = [
            {
                "id": str(claim.id),
                "text": claim.text,
                "status": claim.status,
                "quote": claim.quote,
                "quote_verified": claim.quote_verified,
                "locator": claim.locator,
                "source": (
                    {"id": str(source.id), "title": source.title, "url": source.url}
                    if (source := source_by_id.get(claim.source_id)) is not None
                    else None
                ),
                "calculation": _claim_calculation(claim, calculations),
            }
            for claim in claim_rows
        ]
    else:
        claims = _claims_from_ledger(newest.get("claim_ledger"), source_by_id)

    tasks = (
        (
            await session.execute(
                select(Task).where(Task.project_id == proj.id).order_by(Task.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    task_dicts = []
    for task in tasks:
        note_content = notes_by_task.get(task.id)
        result, reason = _task_result(task, note_content)
        task_dicts.append(
            {
                "id": str(task.id),
                "title": task.title,
                "goal": task.goal,
                "state": task.state,
                "progress": task.progress,
                "result": result,
                "reason": reason,
                "summary": _task_summary(note_content),
                "started_at": opt_rfc3339(task.started_at),
                "finished_at": opt_rfc3339(task.finished_at),
            }
        )

    treatments_art = newest.get("treatments")
    treatments = None
    if treatments_art is not None and isinstance(treatments_art.content, dict):
        raw = treatments_art.content.get("treatments")
        if isinstance(raw, list) and raw:
            treatments = raw
    mental_object = None
    mental_art = newest.get("mental_object")
    if mental_art is not None and isinstance(mental_art.content, dict):
        mental_object = mental_art.content

    return {
        "note": note,
        "answer": answer,
        "mental_object": mental_object,
        "claims": claims,
        "sources": [
            {
                "id": str(source.id),
                "title": source.title,
                "url": source.url,
                "retrieved_at": opt_rfc3339(source.retrieved_at),
            }
            for source in sources
        ],
        "treatments": treatments,
        "tasks": task_dicts,
        "open_points": _open_points(triage),
    }
