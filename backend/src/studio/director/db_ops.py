"""Transactional DB operations for director entities."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from studio.director.db import (
    append_event_sync,
    det_uuid,
    get_sync_engine,
    run_idempotent_effect,
    utcnow,
)
from studio.director.policy import plain_style


def slugify(title: str, unique_suffix: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:80] or "project"
    return f"{base}-{unique_suffix[:8]}"


def create_director_message(
    database_url: str,
    *,
    effect_key: str,
    message_id: uuid.UUID,
    project_id: uuid.UUID | None,
    body_text: str,
    cards: list[dict[str, Any]] | None = None,
    capture_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Insert a director message (and optional cards) idempotently.

    ``capture_id`` links a reply to the recording it answers (the review
    dock reads it back through the capture API's ``reply`` field); it stays
    null for every other director message.
    """

    def _do(conn: Connection) -> dict[str, Any]:
        now = utcnow()
        clean_text = plain_style(body_text) or "Update recorded."
        conn.execute(
            text(
                """
                INSERT INTO message (id, role, project_id, text, capture_id, created_at)
                VALUES (:id, 'director', :project_id, :text, :capture_id, :created_at)
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": message_id,
                "project_id": project_id,
                "text": clean_text,
                "capture_id": capture_id,
                "created_at": now,
            },
        )
        append_event_sync(conn, "message.created", project_id, message_id)
        card_ids: list[str] = []
        for idx, spec in enumerate(cards or []):
            cid = (
                uuid.UUID(str(spec["id"]))
                if spec.get("id")
                else det_uuid(f"{effect_key}:card:{idx}")
            )
            kind = str(spec["kind"])
            state = str(spec.get("state", "open"))
            payload = dict(spec.get("payload") or {})
            c_proj = uuid.UUID(str(spec["project_id"])) if spec.get("project_id") else project_id
            conn.execute(
                text(
                    """
                    INSERT INTO card (
                        id, message_id, project_id, kind, version, state,
                        payload, created_at, updated_at
                    )
                    VALUES (
                        :id, :message_id, :project_id, :kind, 1, :state,
                        CAST(:payload AS jsonb), :now, :now
                    )
                    ON CONFLICT (id) DO NOTHING
                    """
                ),
                {
                    "id": cid,
                    "message_id": message_id,
                    "project_id": c_proj,
                    "kind": kind,
                    "state": state,
                    "payload": json.dumps(payload),
                    "now": now,
                },
            )
            append_event_sync(conn, "card.updated", c_proj, cid)
            card_ids.append(str(cid))
        return {"message_id": str(message_id), "card_ids": card_ids}

    return run_idempotent_effect(database_url, effect_key, _do)


def upsert_transcript(
    database_url: str,
    *,
    effect_key: str,
    capture_id: uuid.UUID,
    message_id: uuid.UUID,
    variant: str,
    state: str,
    body_text: str,
    words: list[dict[str, Any]] | None = None,
    model: str | None = None,
    error: str | None = None,
    project_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Store raw, cleaned, or interpretation transcript row idempotently."""
    tid = det_uuid(f"transcript:{capture_id}:{variant}")

    def _do(conn: Connection) -> dict[str, Any]:
        now = utcnow()
        conn.execute(
            text(
                """
                INSERT INTO transcript (
                    id, capture_id, message_id, project_id, variant, state,
                    text, words, model, error, created_at, updated_at
                )
                VALUES (
                    :id, :capture_id, :message_id, :project_id, :variant, :state,
                    :text, CAST(:words AS jsonb), :model, :error, :now, :now
                )
                ON CONFLICT (id) DO UPDATE SET
                    state = EXCLUDED.state,
                    text = EXCLUDED.text,
                    words = EXCLUDED.words,
                    model = EXCLUDED.model,
                    error = EXCLUDED.error,
                    updated_at = EXCLUDED.updated_at
                """
            ),
            {
                "id": tid,
                "capture_id": capture_id,
                "message_id": message_id,
                "project_id": project_id,
                "variant": variant,
                "state": state,
                "text": body_text,
                "words": json.dumps(words) if words is not None else None,
                "model": model,
                "error": error,
                "now": now,
            },
        )
        return {"transcript_id": str(tid)}

    return run_idempotent_effect(database_url, effect_key, _do)


def update_owner_message_transcription(
    database_url: str,
    *,
    effect_key: str,
    message_id: uuid.UUID,
    state: str,
    progress: float | None = None,
    body_text: str | None = None,
    spoken_ms: int | None = None,
) -> dict[str, Any]:
    """Update owner message transcription state/text and emit message.updated once."""

    def _do(conn: Connection) -> dict[str, Any]:
        row = (
            conn.execute(
                text("SELECT project_id, text, spoken_ms FROM message WHERE id = :id"),
                {"id": message_id},
            )
            .mappings()
            .first()
        )
        if row is None:
            return {"missing": True}
        new_text = body_text if body_text is not None else row["text"]
        new_spoken = (
            spoken_ms
            if (spoken_ms is not None and (row["spoken_ms"] or 0) <= 0)
            else row["spoken_ms"]
        )
        conn.execute(
            text(
                """
                UPDATE message
                SET transcription_state = :state,
                    transcription_progress = :progress,
                    text = :text,
                    spoken_ms = :spoken_ms
                WHERE id = :id
                """
            ),
            {
                "id": message_id,
                "state": state,
                "progress": progress,
                "text": new_text,
                "spoken_ms": new_spoken,
            },
        )
        append_event_sync(conn, "message.updated", row["project_id"], message_id)
        return {"message_id": str(message_id), "state": state}

    return run_idempotent_effect(database_url, effect_key, _do)


def save_artifact(
    database_url: str,
    *,
    effect_key: str,
    artifact_id: uuid.UUID,
    project_id: uuid.UUID | None,
    run_id: uuid.UUID | None,
    task_id: uuid.UUID | None,
    kind: str,
    title: str,
    content: dict[str, Any],
    search_text: str,
) -> dict[str, Any]:
    """Insert or update an artifact row idempotently."""

    def _do(conn: Connection) -> dict[str, Any]:
        now = utcnow()
        conn.execute(
            text(
                """
                INSERT INTO artifact (
                    id, project_id, run_id, task_id, kind, title,
                    mime_type, content, search_text, created_at
                )
                VALUES (
                    :id, :project_id, :run_id, :task_id, :kind, :title,
                    'application/json', CAST(:content AS jsonb), :search_text, :now
                )
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": artifact_id,
                "project_id": project_id,
                "run_id": run_id,
                "task_id": task_id,
                "kind": kind,
                "title": title[:255],
                "content": json.dumps(content),
                "search_text": search_text,
                "now": now,
            },
        )
        return {"artifact_id": str(artifact_id)}

    return run_idempotent_effect(database_url, effect_key, _do)


def mark_outbox_state(database_url: str, outbox_id: str | None, state: str) -> None:
    if not outbox_id:
        return
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text("UPDATE job_outbox SET state = :state WHERE id = :id"),
            {"id": uuid.UUID(outbox_id), "state": state},
        )


#: Failure summaries are one plain sentence for the owner, never a stack
#: trace or a server's technical body; the raw text stays in the stored
#: error/detail fields for debugging.
_MAX_FAILURE_CHARS = 120

#: Known technical failures map to one plain sentence. Checked on the raw
#: text before any noise is stripped: a server body's wording is a signal.
_BUSY_RE = re.compile(
    r"(?i)backend at capacity|too many requests|rate.?limit|overloaded"
    r"|modelratelimiterror|modelquotaexceedederror|modeloverloadederror"
    r"|modelunavailableerror"
    r"|\b(?:error|status|code|response|http)\D{0,10}(?:429|503)\b"
    r"|\b(?:429|503)\s*(?:too many|service|unavailable|error|status|rate)"
)
_TOKEN_LIMIT_RE = re.compile(r"(?i)outputtokenlimitexceeded|output token limit|token limit")
_TIMEOUT_RE = re.compile(
    r"(?i)timed?\s*out|timeout|modeltimeouterror|modelrequesttimeout|deadline exceeded"
)
_CONNECTION_RE = re.compile(
    r"(?i)modelconnectionerror|modelconnectionstalled|connectionerror"
    r"|connection\s+(?:refused|reset|closed|aborted|failed|error)"
    r"|(?:failed|could ?not|couldn't|unable to)\s+(?:connect|establish)"
    r"|network\s+(?:error|is\s+(?:unreachable|down))|no route to host"
    r"|name or service not known"
)
#: Technical noise stripped from fallback summaries: "(model=…, elapsed=…)"
#: tails, server fields, dict/JSON bodies, step ids like "task:Read the docs".
_NOISE_RES = (
    re.compile(r"\s*\([^)]*\bmodel\s*=[^)]*\)"),
    re.compile(r"(?i)\b(?:model_name|status_code|error_type)\s*[:=]\s*[^,;]*[,;]?\s*"),
    re.compile(r"(?i)\bbody\s*[:=]\s*(?:\{(?:[^{}]|\{[^{}]*\})*\}|\[[^\]]*\])"),
    re.compile(r"\{(?:[^{}]|\{[^{}]*\})*\}"),
    re.compile(r"(?i)\b(?:task|step)[:_][\w.-]*"),
)
_COULD_NOT_RE = re.compile(r"(?i)^could not\b")
_EMPTY_SUMMARY = "The server could not finish the transcript."


def _first_sentence(text: str) -> str:
    """The first sentence of *text*; a decimal point never ends one."""
    parts = re.split(r"(?<=[.!?])\s+", text)
    return parts[0].strip() if parts else text.strip()


def _clip_at_word(text: str) -> str:
    """*text* bounded to the owner's one-line cap, cut at a word boundary."""
    if len(text) <= _MAX_FAILURE_CHARS:
        return text
    cut = text[:_MAX_FAILURE_CHARS]
    space = cut.rfind(" ")
    if space > 0:
        cut = cut[:space]
    return cut.rstrip(" ,;:-")


def _strip_technical_noise(text: str) -> str:
    out = text
    for pattern in _NOISE_RES:
        out = pattern.sub("", out)
    return re.sub(r"\s{2,}", " ", out).strip()


def failure_summary(text: str) -> str:
    """One plain sentence about a failure, for the owner; never a trace.

    Known technical errors (a busy or unreachable model server, a token
    limit, a timeout, a model-repair failure) map to plain words; anything
    else falls back to the first sentence of *text* with the server's
    technical noise stripped, capped at ~120 chars on a word boundary. The
    raw text stays in the stored error/detail fields for debugging.
    """
    raw = text.strip()
    if not raw:
        return _EMPTY_SUMMARY
    if "Traceback (most recent call last)" in raw:
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        raw = lines[-1] if lines else ""
        if not raw:
            return _EMPTY_SUMMARY
    if _BUSY_RE.search(raw):
        return "The model server was busy; try again in a few minutes."
    if _TOKEN_LIMIT_RE.search(raw):
        return "The model ran out of room to answer; try again."
    if _CONNECTION_RE.search(raw):
        return "Couldn't reach the model server."
    if _TIMEOUT_RE.search(raw):
        return "The model took too long to answer."
    cleaned = _strip_technical_noise(raw)
    if not cleaned:
        # Everything looked technical (a bare "status_code: 404, body: {…}");
        # say the server had a problem rather than leak the fields.
        return "The model server had a problem; try again in a few minutes."
    summary = _first_sentence(cleaned)
    if _COULD_NOT_RE.search(summary):
        # A model-repair failure: "Could not grade X." -> "Couldn't grade X."
        summary = _COULD_NOT_RE.sub("Couldn't", summary, count=1)
        if not summary.endswith((".", "!", "?")):
            summary += "."
    return _clip_at_word(summary)


def exception_summary(exc: BaseException) -> str:
    """One plain sentence about *exc*: its failure summary, or the class name."""
    detail = str(exc).strip()
    if not detail:
        return type(exc).__name__[:_MAX_FAILURE_CHARS]
    return failure_summary(detail)


def mark_transcription_job_state(
    database_url: str, capture_id: str, state: str, failure: str | None = None
) -> None:
    """Set one capture's transcription job state, storing the failure line.

    ``failure`` is kept for the ``failed`` state (what the owner is shown)
    and cleared for every other state, so a retry starts clean.
    """
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "UPDATE transcription_job SET state = :state, failure = :failure "
                "WHERE capture_id = :cid"
            ),
            {"cid": uuid.UUID(capture_id), "state": state, "failure": failure},
        )


def mark_owner_message_transcription_failed(database_url: str, message_id: uuid.UUID) -> None:
    """Mark the owner message of a failed capture, without an effect key.

    The transcription-step updates are idempotent per capture, so a retried
    note would skip them; the failure marker is a plain write that must run
    on every failed attempt. It also emits ``message.updated`` so open
    conversations move from "still transcribing" to the failure at once.
    """
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        row = (
            conn.execute(
                text("SELECT project_id FROM message WHERE id = :id"),
                {"id": message_id},
            )
            .mappings()
            .first()
        )
        if row is None:
            return
        conn.execute(
            text("UPDATE message SET transcription_state = 'failed' WHERE id = :id"),
            {"id": message_id},
        )
        append_event_sync(conn, "message.updated", row["project_id"], message_id)
