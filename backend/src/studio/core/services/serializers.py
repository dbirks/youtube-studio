"""Shared ORM-to-schema serializers for core services."""

import re
from collections.abc import Mapping
from datetime import UTC, datetime

from studio.core.models import (
    Artifact,
    Candidate,
    Card,
    Claim,
    GuidanceProposal,
    GuidanceVersion,
    Message,
    Project,
    Remark,
    Revision,
    Source,
    Task,
)

#: A queued revision with no progress for this long has a lost workflow.
STUCK_QUEUED_AFTER_S = 600.0


def rfc3339(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def opt_rfc3339(dt: datetime | None) -> str | None:
    return rfc3339(dt) if dt is not None else None


def name_revision_ids(text: str | None, titles: Mapping[str, str]) -> str | None:
    """Swap internal revision ids in owner-facing text for video titles.

    The pick-first sentence is written by a model told to name the revision
    it chose, so it leaks ids like "Watch 4bbc8b63 first…". The owner should
    read the video's title instead. Matches the full uuid and the 8-character
    prefix the model sometimes shortens to; longest ids first so a full uuid
    is replaced before its own prefix.
    """
    if not text or not titles:
        return text
    pairs = sorted(
        ((str(rid), str(title)) for rid, title in titles.items() if rid and title),
        key=lambda item: len(item[0]),
        reverse=True,
    )
    for revision_id, title in pairs:
        short = revision_id.split("-")[0] if "-" in revision_id else revision_id[:8]
        for token in dict.fromkeys((revision_id, short)):
            text = re.sub(re.escape(token), title, text, flags=re.IGNORECASE)
    return text


def project_dict(proj: Project) -> dict:
    return {
        "id": str(proj.id),
        "slug": proj.slug,
        "title": proj.title,
        "goal": proj.goal,
        "state": proj.state,
        "status_line": proj.status_line,
        "needs_you": proj.needs_you,
        "updated_at": rfc3339(proj.updated_at),
        "suggested_revision_id": (
            str(proj.suggested_revision_id) if proj.suggested_revision_id else None
        ),
        "suggestion": proj.suggestion,
    }


def task_dict(task: Task) -> dict:
    return {
        "id": str(task.id),
        "run_id": str(task.run_id),
        "project_id": str(task.project_id) if task.project_id else None,
        "parent_id": str(task.parent_id) if task.parent_id else None,
        "title": task.title,
        "goal": task.goal,
        "capabilities": list(task.capabilities or []),
        "state": task.state,
        "progress": task.progress,
        "detail": task.detail,
        "error": task.error,
        "started_at": opt_rfc3339(task.started_at),
        "finished_at": opt_rfc3339(task.finished_at),
    }


def card_dict(card: Card) -> dict:
    return {
        "id": str(card.id),
        "kind": card.kind,
        "version": card.version,
        "project_id": str(card.project_id) if card.project_id else None,
        "state": card.state,
        "payload": dict(card.payload or {}),
        "answer": dict(card.answer) if card.answer is not None else None,
        "created_at": rfc3339(card.created_at),
    }


def message_dict(msg: Message, cards: list[Card] | None = None) -> dict:
    transcription = None
    if msg.transcription_state is not None:
        transcription = {
            "state": msg.transcription_state,
            "progress": msg.transcription_progress,
            # Filled from the capture's transcription job when it failed
            # (core/services/messages.py); null for every other state.
            "failure": None,
        }
    return {
        "id": str(msg.id),
        "role": msg.role,
        "project_id": str(msg.project_id) if msg.project_id else None,
        "text": msg.text,
        "capture_id": str(msg.capture_id) if msg.capture_id else None,
        "spoken_ms": msg.spoken_ms,
        "transcription": transcription,
        "cards": [card_dict(c) for c in (cards or [])],
        "created_at": rfc3339(msg.created_at),
    }


def revision_is_stuck_queued(rev: Revision, *, now: datetime | None = None) -> bool:
    """True when a queued revision has made no progress for over ten minutes.

    ``updated_at`` moves on every transition and progress note, so a queued
    revision whose ``updated_at`` is old means its workflow never started (or
    died before the first note): the owner gets a Retry, as for a failed one.
    """
    if rev.state != "queued" or rev.updated_at is None:
        return False
    updated = rev.updated_at
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=UTC)
    moment = now or datetime.now(UTC)
    return (moment - updated).total_seconds() > STUCK_QUEUED_AFTER_S


def revision_summary_dict(rev: Revision) -> dict:
    return {
        "id": str(rev.id),
        "candidate_id": str(rev.candidate_id),
        "number": rev.number,
        "parent_ids": [str(pid) for pid in (rev.parent_ids or [])],
        "branch": rev.branch,
        "state": rev.state,
        "progress": rev.progress,
        "detail": rev.detail,
        "error": rev.error,
        "duration_ms": rev.duration_ms,
        "poster_url": (f"/api/media/{rev.poster_artifact_id}" if rev.poster_artifact_id else None),
        "ready_at": opt_rfc3339(rev.ready_at),
        "change_summary": rev.change_summary,
        "cause_quote": rev.cause_quote,
        "approved_at": opt_rfc3339(rev.approved_at),
        "stuck_queued": revision_is_stuck_queued(rev),
    }


def candidate_dict(cand: Candidate, revisions: list[Revision]) -> dict:
    return {
        "id": str(cand.id),
        "project_id": str(cand.project_id),
        "title": cand.title,
        "idea": cand.idea,
        "position": cand.position,
        "latest_ready_revision_id": (
            str(cand.latest_ready_revision_id) if cand.latest_ready_revision_id else None
        ),
        "revisions": [revision_summary_dict(r) for r in revisions],
    }


def source_dict(src: Source) -> dict:
    return {
        "id": str(src.id),
        "title": src.title,
        "url": src.url,
        "retrieved_at": rfc3339(src.retrieved_at),
    }


def claim_dict(claim: Claim, source: Source | None = None) -> dict:
    return {
        "id": str(claim.id),
        "text": claim.text,
        "status": claim.status,
        "quote": claim.quote,
        "quote_verified": claim.quote_verified,
        "locator": claim.locator,
        "source": source_dict(source) if source is not None else None,
    }


def remark_dict(rem: Remark) -> dict:
    return {
        "id": str(rem.id),
        "revision_id": str(rem.revision_id),
        "at_ms": rem.at_ms,
        "text": rem.text,
        "short": rem.short,
        "panel": rem.panel,
        "capture_id": str(rem.capture_id) if rem.capture_id else None,
    }


def artifact_dict(art: Artifact) -> dict:
    return {
        "id": str(art.id),
        "project_id": str(art.project_id) if art.project_id else None,
        "kind": art.kind,
        "title": art.title,
        "mime_type": art.mime_type,
        "content": art.content,
        "media_url": f"/api/media/{art.id}" if art.path else None,
        "sha256": art.sha256,
        "created_at": rfc3339(art.created_at),
    }


def guidance_version_dict(ver: GuidanceVersion) -> dict:
    return {
        "id": str(ver.id),
        "version": ver.version,
        "teaching_guide": ver.teaching_guide,
        "visual_guide": ver.visual_guide,
        "pronunciation_glossary": dict(ver.pronunciation_glossary or {}),
        "accepted_at": rfc3339(ver.accepted_at),
    }


def guidance_proposal_dict(prop: GuidanceProposal) -> dict:
    return {
        "id": str(prop.id),
        "project_id": str(prop.project_id) if prop.project_id else None,
        "base_version_id": str(prop.base_version_id) if prop.base_version_id else None,
        "applied_version_id": (str(prop.applied_version_id) if prop.applied_version_id else None),
        "kind": prop.kind,
        "title": prop.title,
        "reason": prop.reason,
        "diff_text": prop.diff_text,
        "proposed_content": dict(prop.proposed_content or {}),
        "evidence": list(prop.evidence or []),
        "state": prop.state,
        "created_at": rfc3339(prop.created_at),
        "resolved_at": opt_rfc3339(prop.resolved_at),
    }
