"""Publish page assembly: fields, digest, approval, operation, problems.

Contract: docs/contracts/app.md (PublishFields, PublishPage, the publish
endpoints). ADR 0009: the owner approves an immutable candidate plus the
intended fields before upload; one approval is one upload.

Everything here is plain words for David: problems say what is wrong and
what to do; a refused approval says what is missing. Nothing in this module
talks to YouTube — uploads belong to the durable runner
(``studio.core.publish_runner``), which only uses the loopback-guarded
client. Fields start from the revision (title, a description built from the
mental object with the sources of its claims, language, synthetic-media
disclosure), default to private, and are saved as a draft on PUT.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from studio.config import Settings
from studio.core import events
from studio.core.media import resolve_artifact_path
from studio.core.models import Approval as ApprovalRow
from studio.core.models import Artifact, Candidate, Claim, Project, Revision, Setting, Source
from studio.core.services.description import (
    fallback_description,
    generate_viewer_description,
    is_viewer_safe,
    make_model_call,
    model_enabled,
)
from studio.core.services.serializers import revision_summary_dict, rfc3339
from studio.errors import ApiError
from studio.publish import (
    LOOPBACK_HOSTS,
    PRIVACY_STATUSES,
    STATE_ORDER,
    TERMINAL_STATES,
    PublishIntent,
    hash_file,
)
from studio.publish.operation import state_proves_untouched_failure
from studio.publish.pg_store import operation_row_id
from studio.publish.validate import (
    CATEGORY_ID_PATTERN,
    DESCRIPTION_MAX_CHARS,
    LANGUAGE_PATTERN,
    TAGS_TOTAL_MAX_CHARS,
    TITLE_MAX_CHARS,
)

#: Watch URL for a YouTube video id (same shape as the publisher's claims).
_WATCH = "https://www.youtube.com/watch?v={video_id}"

#: The PublishFields keys, in contract order.
FIELD_KEYS = (
    "title",
    "description",
    "tags",
    "category_id",
    "language",
    "channel_id",
    "privacy",
    "publish_at",
    "playlist_ids",
    "contains_synthetic_media",
)


# --- small helpers ----------------------------------------------------------


def operation_id_for(revision_id: uuid.UUID, intent_digest: str) -> str:
    """The deterministic operation id for one approved intent.

    Two approvals of the same digest (two clicks, two tabs) map to the same
    ``publish_operation`` row, so the durable queue holds exactly one upload
    per approval.
    """
    return f"publish:{revision_id}:{intent_digest[:40]}"


def intent_to_dict(intent: PublishIntent) -> dict[str, Any]:
    """JSON-safe form of an intent, stored on approval and operation rows."""
    return {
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
        "allow_duplicate_render": intent.allow_duplicate_render,
    }


def intent_from_dict(data: dict[str, Any]) -> PublishIntent:
    """Rebuild an intent from its stored JSON (the runner does this)."""
    fields = dict(data)
    fields["tags"] = tuple(fields.get("tags") or ())
    fields["playlist_ids"] = tuple(fields.get("playlist_ids") or ())
    if fields.get("publish_at"):
        fields["publish_at"] = datetime.fromisoformat(str(fields["publish_at"]))
    return PublishIntent(**fields)


def _file_sha(path: Path | None) -> str | None:
    if path is not None and path.is_file():
        return hash_file(path)
    return None


def _media_url(artifact_id: uuid.UUID | None) -> str | None:
    return f"/api/media/{artifact_id}" if artifact_id is not None else None


async def _artifact_path(
    session: AsyncSession, settings: Settings, artifact_id: uuid.UUID | None
) -> Path | None:
    if artifact_id is None:
        return None
    art = await session.get(Artifact, artifact_id)
    if art is None or not art.path:
        return None
    return resolve_artifact_path(settings.media_dir, art.path)


def _test_mode(base_url: str) -> bool:
    """True unless a real (non-loopback) endpoint is configured.

    Live uploads are off in this build: the publisher client refuses every
    host but loopback unless ``allow_live`` is passed, and nothing passes it.
    """
    if not base_url:
        return True
    return (urlsplit(base_url).hostname or "").lower() in LOOPBACK_HOSTS


async def _load_revision(session: AsyncSession, revision_id: uuid.UUID) -> Revision:
    rev = await session.get(Revision, revision_id)
    if rev is None:
        raise ApiError(404, "not_found", "revision not found", revision_id=str(revision_id))
    return rev


def _require_ready(rev: Revision) -> None:
    if rev.state != "ready":
        raise ApiError(
            400,
            "bad_request",
            "This video cannot be opened for publishing yet: it is not "
            f"finished (state: {rev.state}).",
            revision_id=str(rev.id),
            state=rev.state,
        )


async def _channel_config(session: AsyncSession) -> dict[str, Any]:
    row = (
        await session.execute(select(Setting).where(Setting.section == "channel"))
    ).scalar_one_or_none()
    data = dict(row.data or {}) if row is not None else {}
    secrets = dict(row.secrets or {}) if row is not None else {}
    return {
        "channel_id": str(data.get("channel_id") or ""),
        "channel_title": str(data.get("channel_title") or ""),
        "footer": str(data.get("description_footer") or ""),
        "default_playlists": [str(p) for p in (data.get("default_playlists") or [])],
        "has_token": bool(str(secrets.get("youtube_oauth_token") or "").strip()),
    }


# --- default fields ---------------------------------------------------------


async def _default_description(session: AsyncSession, rev: Revision, video_title: str) -> str:
    """Viewer-facing description from the script opening, plus sources.

    The mental object is an internal note (raw config identifiers, notes
    to the owner); it is never copied verbatim. The body comes from
    :func:`studio.core.services.description.fallback_description`, which
    only uses guard-passing sentences.
    """
    body = fallback_description(rev.script_text or "", dict(rev.mental_object or {}), video_title)
    claim_ids: list[uuid.UUID] = []
    for cid in rev.claim_ids or []:
        try:
            claim_ids.append(uuid.UUID(str(cid)))
        except (ValueError, AttributeError):
            continue
    source_lines: list[str] = []
    if claim_ids:
        rows = (
            await session.execute(
                select(Claim.source_id, Source.title, Source.url)
                .join(Source, Source.id == Claim.source_id)
                .where(Claim.id.in_(claim_ids))
            )
        ).all()
        seen: set[str] = set()
        for _source_id, title, url in rows:
            if url and url not in seen:
                seen.add(url)
                source_lines.append(f"- {title or url}: {url}")
    if source_lines:
        body += "\n\nSources:\n" + "\n".join(source_lines)
    return body


async def _video_title(session: AsyncSession, rev: Revision) -> str:
    """The video's own title, not the project's.

    Revisions store the title they were made with; rows made before that
    stored the project title on every revision (seen 2026-12-18: four
    videos all stored as "Lookup tables in DeepSeek and Qwen models"). A
    revision title that is just the project's title yields to the
    candidate's, which names the video.
    """
    own = (rev.title or "").strip()
    project = await session.get(Project, rev.project_id)
    if own != "" and (project is None or own != project.title):
        return own
    candidate = await session.get(Candidate, rev.candidate_id)
    return (candidate.title if candidate is not None else "") or own


async def _default_fields(
    session: AsyncSession, rev: Revision, chan: dict[str, Any], video_title: str
) -> dict[str, Any]:
    """Start the fields from the revision; private until the owner says so."""
    return {
        "title": video_title,
        "description": await _default_description(session, rev, video_title),
        "tags": [],
        "category_id": "28",  # Science & Technology; owner-editable on the page
        "language": "en",
        "channel_id": chan["channel_id"],
        "privacy": "private",
        "publish_at": None,
        "playlist_ids": list(chan["default_playlists"]),
        # The voice is synthetic whenever a speech model produced it.
        "contains_synthetic_media": bool((rev.voice or {}).get("model")),
    }


def _resolve_fields(base: dict[str, Any], draft: dict | None) -> dict[str, Any]:
    """Current fields from a saved draft, regenerating unedited defaults.

    A draft description the owner edited (``description_source`` is
    ``"owner"``, or a pre-marker draft whose text passes the viewer
    guard) is kept as written. A generated default that now fails the
    guard, or a pre-marker draft failing it (the old mental-object
    defaults), is regenerated from the current default instead.
    """
    if draft is None:
        return base
    fields = _normalize_fields(draft, base)
    description = str(fields.get("description") or "")
    if description == str(base.get("description") or ""):
        return fields
    if draft.get("description_source") == "owner":
        return fields
    if draft.get("description_source") == "generated" and is_viewer_safe(description):
        return fields
    if draft.get("description_source") is None and is_viewer_safe(description):
        return fields
    return dict(base)


def _normalize_fields(overrides: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """Merge a PUT body over the current fields, coercing contract types."""
    fields = dict(base)
    for key in FIELD_KEYS:
        if key not in overrides:
            continue
        value = overrides[key]
        if key in ("tags", "playlist_ids"):
            fields[key] = [str(item) for item in (value or [])]
        elif key == "contains_synthetic_media":
            fields[key] = bool(value)
        elif key == "publish_at":
            fields[key] = str(value) if value else None
        else:
            fields[key] = str(value) if value is not None else ""
    return fields


async def _draft_fields(session: AsyncSession, revision_id: uuid.UUID) -> dict | None:
    row = (
        await session.execute(
            text("SELECT fields FROM publish_draft WHERE revision_id = :rid"),
            {"rid": revision_id},
        )
    ).fetchone()
    if row is None or not isinstance(row[0], dict):
        return None
    return dict(row[0])


# --- problems in plain words -------------------------------------------------


def _tag_problem(tags: list[str]) -> str | None:
    for tag in tags:
        if not tag.strip():
            return "Tags must not be empty."
        if tag != tag.strip():
            return "Tags must not have leading or trailing spaces."
    tag_chars = sum(len(tag) for tag in tags) + max(0, len(tags) - 1)
    if tag_chars > TAGS_TOTAL_MAX_CHARS:
        return f"Tags exceed {TAGS_TOTAL_MAX_CHARS} characters combined ({tag_chars})."
    return None


def _sent_description(fields: dict[str, Any], footer: str) -> str:
    """The description exactly as it is uploaded: the text plus the channel footer.

    The page shows it, the digest covers it, the limits are checked on it and
    the upload sends it. They must never be built in different ways: an
    approval is for exactly what is sent.
    """
    description = str(fields.get("description") or "")
    return f"{description}\n\n{footer}" if footer else description


def _problems(fields: dict[str, Any], now: datetime, footer: str) -> list[dict[str, str]]:
    """validate.py's limits, in plain words, one entry per problem."""
    problems: list[dict[str, str]] = []
    title = str(fields.get("title") or "")
    if not title.strip():
        problems.append({"field": "title", "text": "The title must not be empty."})
    elif len(title) > TITLE_MAX_CHARS:
        problems.append(
            {
                "field": "title",
                "text": f"The title is {len(title)} characters; YouTube allows at most "
                f"{TITLE_MAX_CHARS}.",
            }
        )
    description = _sent_description(fields, footer)
    if len(description) > DESCRIPTION_MAX_CHARS:
        problems.append(
            {
                "field": "description",
                "text": f"The description{' with the channel footer' if footer else ''} is "
                f"{len(description)} characters; YouTube allows "
                f"at most {DESCRIPTION_MAX_CHARS}.",
            }
        )
    tag_problem = _tag_problem(list(fields.get("tags") or []))
    if tag_problem:
        problems.append({"field": "tags", "text": tag_problem})
    category_id = str(fields.get("category_id") or "")
    if not CATEGORY_ID_PATTERN.match(category_id):
        problems.append(
            {
                "field": "category_id",
                "text": f"The category id {category_id!r} is not valid; YouTube wants "
                "exactly 2 letters or digits, like 28.",
            }
        )
    language = str(fields.get("language") or "")
    if not LANGUAGE_PATTERN.match(language):
        problems.append(
            {
                "field": "language",
                "text": f"The language {language!r} does not look like a language tag "
                "such as en or en-US.",
            }
        )
    privacy = str(fields.get("privacy") or "")
    if privacy not in PRIVACY_STATUSES:
        problems.append(
            {
                "field": "privacy",
                "text": f"The privacy {privacy!r} is not one of "
                + ", ".join(PRIVACY_STATUSES)
                + ".",
            }
        )
    raw_publish_at = fields.get("publish_at")
    if raw_publish_at:
        try:
            publish_at = datetime.fromisoformat(str(raw_publish_at))
        except ValueError:
            publish_at = None
            problems.append(
                {
                    "field": "publish_at",
                    "text": "The scheduled time is not a valid time; use RFC3339 like "
                    "2026-12-20T18:00:00Z.",
                }
            )
        if publish_at is not None:
            if publish_at.tzinfo is None:
                problems.append(
                    {
                        "field": "publish_at",
                        "text": "The scheduled time has no time zone; include one, like Z for UTC.",
                    }
                )
            elif privacy != "private":
                problems.append(
                    {
                        "field": "publish_at",
                        "text": 'A schedule only makes sense with privacy "private".',
                    }
                )
            elif publish_at <= now:
                problems.append(
                    {
                        "field": "publish_at",
                        "text": "The scheduled time is in the past; YouTube publishes "
                        "a past time at once, so pick a future time.",
                    }
                )
    return problems


# --- intent / digest ---------------------------------------------------------


def _build_intent(
    revision_id: uuid.UUID,
    fields: dict[str, Any],
    render_sha: str,
    captions_sha: str | None,
    footer: str,
) -> PublishIntent | None:
    """The intent the page's digest covers; None when fields are unbuildable."""
    try:
        publish_at = None
        raw = fields.get("publish_at")
        if raw:
            publish_at = datetime.fromisoformat(str(raw))
        return PublishIntent(
            revision_id=str(revision_id),
            render_sha256=render_sha or "",
            captions_sha256=captions_sha,
            title=str(fields.get("title") or ""),
            description=_sent_description(fields, footer),
            tags=tuple(fields.get("tags") or ()),
            category_id=str(fields.get("category_id") or ""),
            language=str(fields.get("language") or ""),
            channel_id=str(fields.get("channel_id") or ""),
            privacy=str(fields.get("privacy") or "private"),
            publish_at=publish_at,
            playlist_ids=tuple(fields.get("playlist_ids") or ()),
            contains_synthetic_media=bool(fields.get("contains_synthetic_media")),
        )
    except ValueError:
        return None


async def _active_approval(session: AsyncSession, revision_id: uuid.UUID) -> ApprovalRow | None:
    return (
        await session.execute(
            select(ApprovalRow)
            .where(ApprovalRow.revision_id == revision_id, ApprovalRow.state == "active")
            .order_by(ApprovalRow.approved_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def _earlier_uploads(
    session: AsyncSession, channel_id: str, render_sha: str
) -> list[dict[str, Any]]:
    """Same render already uploaded for this channel: warn before repeating."""
    if not channel_id or not render_sha:
        return []
    rows = (
        (
            await session.execute(
                text(
                    "SELECT operation_id, video_id, youtube_url FROM publish_claim "
                    "WHERE channel_id = :ch AND render_sha256 = :sha AND video_id IS NOT NULL"
                ),
                {"ch": channel_id, "sha": render_sha},
            )
        )
        .mappings()
        .all()
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        op = (
            (
                await session.execute(
                    text(
                        "SELECT created_at, intent->>'title' AS title FROM publish_operation "
                        "WHERE id = :id"
                    ),
                    {"id": operation_row_id(row["operation_id"])},
                )
            )
            .mappings()
            .first()
        )
        out.append(
            {
                "title": (op["title"] if op is not None else "") or "",
                "youtube_url": row["youtube_url"] or _WATCH.format(video_id=row["video_id"]),
                "at": rfc3339(op["created_at"]) if op is not None else None,
            }
        )
    return out


async def _operation_dict(
    session: AsyncSession,
    revision_id: uuid.UUID,
    current_digest: str,
    active_approval_digest: str | None,
) -> dict[str, Any] | None:
    """The page's operation object: state, progress, error, resume right."""
    row = (
        (
            await session.execute(
                text(
                    "SELECT state, state_doc, error, youtube_url, youtube_video_id,"
                    " not_before, attempts, lease_holder, intent_digest"
                    " FROM publish_operation WHERE revision_id = :rid"
                    " AND intent_digest IS NOT NULL"
                    " ORDER BY created_at DESC LIMIT 1"
                ),
                {"rid": revision_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    doc = dict(row["state_doc"] or {})
    state = str(doc.get("state") or row["state"])
    terminal = state in TERMINAL_STATES
    progress: float | None = None
    if not terminal and state in STATE_ORDER:
        total = doc.get("total_bytes")
        if state == "uploading" and total:
            progress = round(min(int(doc.get("received_bytes") or 0), total) / total, 3)
        else:
            progress = round(STATE_ORDER.index(state) / (len(STATE_ORDER) - 1), 3)
    video_id = doc.get("video_id")
    youtube_url = _WATCH.format(video_id=video_id) if video_id else row["youtube_url"]
    can_resume = (
        state in ("failed", "needs_attention")
        and active_approval_digest is not None
        and active_approval_digest == current_digest
    )
    # A mid-run failure waits for its next try: the page shows "trying
    # again at ...", not "failed", while the runner will retry.
    will_retry = (
        not terminal
        and row["attempts"] > 0
        and row["lease_holder"] is None
        and row["not_before"] is not None
        and row["not_before"] > datetime.now(UTC)
    )
    # The approval for this upload is gone while it runs: the fields
    # changed after the upload had already started with the earlier text.
    warning = None
    if (
        doc.get("state") is not None
        and state not in TERMINAL_STATES
        and active_approval_digest != row["intent_digest"]
    ):
        warning = (
            "the upload had already started with the earlier text when the "
            "fields changed; it cannot be changed now and will finish with "
            "that text. When it is done the video is on YouTube with the "
            "earlier text: change it there, or approve again to upload a "
            "second copy."
        )
    return {
        "state": state,
        "progress": progress,
        "unfinished_step": None if terminal else doc.get("pending_step"),
        "error": doc.get("error") or row["error"],
        "youtube_url": youtube_url,
        "can_resume": can_resume,
        "warning": warning,
        "will_retry": will_retry,
        "retry_at": rfc3339(row["not_before"]) if will_retry else None,
    }


# --- the page ----------------------------------------------------------------


async def get_page(
    session: AsyncSession,
    app_settings: Settings,
    revision_id: uuid.UUID,
    *,
    approval_cleared: bool = False,
) -> dict[str, Any]:
    """GET /api/revisions/{id}/publish: the PublishPage (contract app.md)."""
    rev = await _load_revision(session, revision_id)
    _require_ready(rev)
    chan = await _channel_config(session)
    base = await _default_fields(session, rev, chan, await _video_title(session, rev))
    draft = await _draft_fields(session, revision_id)
    fields = _resolve_fields(base, draft)
    render_path = await _artifact_path(session, app_settings, rev.video_artifact_id)
    captions_path = await _artifact_path(session, app_settings, rev.vtt_artifact_id) or (
        await _artifact_path(session, app_settings, rev.srt_artifact_id)
    )
    render_sha = rev.render_sha256 or (_file_sha(render_path) or "")
    captions_sha = _file_sha(captions_path)
    intent = _build_intent(rev.id, fields, render_sha, captions_sha, chan["footer"])
    digest = intent.digest() if intent is not None else ""
    final_description = _sent_description(fields, chan["footer"])
    problems = _problems(fields, datetime.now(UTC), chan["footer"])
    approval_row = await _active_approval(session, rev.id)
    approval = (
        None
        if approval_row is None
        else {
            "approved_at": rfc3339(approval_row.approved_at),
            "intent_digest": approval_row.intent_digest,
            "current": approval_row.intent_digest == digest,
        }
    )
    earlier = await _earlier_uploads(session, chan["channel_id"], render_sha)
    operation = await _operation_dict(
        session,
        rev.id,
        digest,
        approval_row.intent_digest if approval_row is not None else None,
    )
    channel_out = (
        None
        if not chan["channel_id"]
        else {
            "id": chan["channel_id"],
            "title": chan["channel_title"] or chan["channel_id"],
            "connected": chan["has_token"],
            "test_mode": _test_mode(app_settings.youtube_base_url),
        }
    )
    playlists = [{"id": p, "title": p} for p in chan["default_playlists"]]
    summary = revision_summary_dict(rev)
    summary.update(
        {
            "title": await _video_title(session, rev),
            "video_url": _media_url(rev.video_artifact_id),
            "poster_url": _media_url(rev.poster_artifact_id),
            "srt_url": _media_url(rev.srt_artifact_id),
            "render_sha256": rev.render_sha256,
        }
    )
    return {
        "revision": summary,
        "fields": fields,
        "final_description": final_description,
        "intent_digest": digest,
        "checks": list(rev.checks or []),
        "problems": problems,
        "channel": channel_out,
        "playlists": playlists,
        "approval": approval,
        "earlier_uploads": earlier,
        "operation": operation,
        # Local extension (not in the contract): true when the PUT just
        # cleared an approval, so the screen can say so in plain words.
        "approval_cleared": approval_cleared,
    }


# --- PUT: save the draft ------------------------------------------------------


async def update_fields(
    session: AsyncSession,
    app_settings: Settings,
    revision_id: uuid.UUID,
    overrides: dict[str, Any],
) -> dict[str, Any]:
    """PUT /api/revisions/{id}/publish: validate, save the draft, new digest.

    A change of any field clears the approval and says so: the approval row
    is invalidated and an upload that has not started yet is refused with a
    plain message (approve again to upload the new fields).
    """
    rev = await _load_revision(session, revision_id)
    _require_ready(rev)
    chan = await _channel_config(session)
    base = await _default_fields(session, rev, chan, await _video_title(session, rev))
    draft = await _draft_fields(session, revision_id)
    current = _resolve_fields(base, draft)
    new_fields = _normalize_fields(overrides, current)
    # First draft, description not owner-supplied: one model rewrite when
    # opted in, cached with the draft; otherwise the deterministic default.
    if draft is None and "description" not in overrides and model_enabled():
        new_fields["description"] = await generate_viewer_description(
            rev.script_text or "",
            dict(rev.mental_object or {}),
            str(new_fields.get("title") or ""),
            model_call=make_model_call(app_settings),
        )
    source = (
        "owner"
        if "description" in overrides or (draft or {}).get("description_source") == "owner"
        else "generated"
    )
    captions_sha = _file_sha(await _captions_path_for(rev, session, app_settings))
    current_intent = _build_intent(
        rev.id, current, rev.render_sha256 or "", captions_sha, chan["footer"]
    )
    new_intent = _build_intent(
        rev.id, new_fields, rev.render_sha256 or "", captions_sha, chan["footer"]
    )
    current_digest = current_intent.digest() if current_intent is not None else ""
    new_digest = new_intent.digest() if new_intent is not None else ""
    await session.execute(
        text(
            "INSERT INTO publish_draft (revision_id, fields, updated_at) "
            "VALUES (:rid, CAST(:fields AS jsonb), now()) "
            "ON CONFLICT (revision_id) DO UPDATE "
            "SET fields = CAST(:fields AS jsonb), updated_at = now()"
        ),
        {"rid": rev.id, "fields": _json_dumps({**new_fields, "description_source": source})},
    )
    cleared = False
    active = await _active_approval(session, rev.id)
    if active is not None and current_digest and new_digest != current_digest:
        await session.execute(
            text(
                "UPDATE approval SET state = 'invalidated', invalidated_at = now() "
                "WHERE revision_id = :rid AND state = 'active'"
            ),
            {"rid": rev.id},
        )
        # Refuse an upload that has not started: the approval it was queued
        # under is gone. A row the runner just claimed (not_before in the
        # future) is left alone: the runner rechecks the approval right
        # before the run and refuses it in plain words. A run that already
        # started keeps its own approved intent; the page says so.
        await session.execute(
            text(
                "UPDATE publish_operation "
                "SET state = 'failed', "
                "error = 'the publish fields changed after approval; approve again "
                "to upload the new fields', "
                "updated_at = now() "
                "WHERE revision_id = :rid AND intent_digest IS NOT NULL "
                "AND lease_holder IS NULL AND state_doc -> 'state' IS NULL "
                "AND resume_requested = false "
                "AND (not_before IS NULL OR not_before <= now())"
            ),
            {"rid": rev.id},
        )
        cleared = True
    await events.append(session, "publish.updated", rev.project_id, rev.id)
    return await get_page(session, app_settings, revision_id, approval_cleared=cleared)


async def _captions_path_for(
    rev: Revision, session: AsyncSession, settings: Settings
) -> Path | None:
    return await _artifact_path(session, settings, rev.vtt_artifact_id) or (
        await _artifact_path(session, settings, rev.srt_artifact_id)
    )


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


# --- approve: the owner's approval, bound to exact bytes and fields ----------


async def approve(
    session: AsyncSession,
    app_settings: Settings,
    revision_id: uuid.UUID,
    intent_digest: str,
) -> dict[str, Any]:
    """POST /api/revisions/{id}/approve: store the approval, queue one upload.

    409 ``intent_changed`` when the digest is not the current one. The
    approval stores the exact file hash, the fields and the channel; the
    files are hashed again right before the upload by the operation itself.
    Without a configured channel, or without an upload address, the page
    still works for drafting, but the approval is refused with a plain
    sentence saying what is missing.
    """
    rev = await _load_revision(session, revision_id)
    _require_ready(rev)
    # Serialize approvals per revision: two simultaneous approvals must not
    # both leave an active approval row (transaction-level advisory lock).
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": int.from_bytes(rev.id.bytes[:8], "big", signed=True)},
    )
    chan = await _channel_config(session)
    base = await _default_fields(session, rev, chan, await _video_title(session, rev))
    draft = await _draft_fields(session, revision_id)
    fields = _resolve_fields(base, draft)
    render_path = await _artifact_path(session, app_settings, rev.video_artifact_id)
    captions_path = await _captions_path_for(rev, session, app_settings)
    problems = _problems(fields, datetime.now(UTC), chan["footer"])
    if problems:
        raise ApiError(
            422,
            "validation_error",
            "The publish fields have problems: "
            + " ".join(problem["text"] for problem in problems),
            problems=problems,
        )
    render_sha = rev.render_sha256 or (_file_sha(render_path) or "")
    captions_sha = _file_sha(captions_path)
    intent = _build_intent(rev.id, fields, render_sha, captions_sha, chan["footer"])
    if intent is None:
        raise ApiError(
            422,
            "validation_error",
            "The publish fields are not valid yet; fix the "
            "problems listed on the page before approving.",
        )
    if intent.digest() != intent_digest:
        raise ApiError(
            409,
            "intent_changed",
            "The fields changed since this digest was issued; reload the publish "
            "page and approve the current fields.",
            current_digest=intent.digest(),
        )
    if not app_settings.youtube_base_url.strip():
        raise ApiError(
            422,
            "uploads_disabled",
            "Nothing was approved. Uploads to the real YouTube are switched "
            "off in this version of the studio. The MP4 and captions can be "
            "downloaded instead.",
        )
    if not chan["channel_id"]:
        raise ApiError(
            422,
            "channel_not_configured",
            "Nothing was approved: no YouTube channel is set up yet. Open "
            "Settings, then Channel, enter the channel id and the YouTube "
            "token, then approve again.",
        )
    if not chan["has_token"]:
        raise ApiError(
            422,
            "channel_not_configured",
            "Nothing was approved: the channel has no YouTube token yet. Open "
            "Settings, then Channel, set the token, then approve again.",
        )
    if render_path is None or not render_path.is_file():
        raise ApiError(
            409,
            "files_missing",
            "Nothing was approved: the video file is missing from studio "
            "storage. Finish the video again, then approve.",
        )
    actual_render_sha = hash_file(render_path)
    if rev.render_sha256 and actual_render_sha != rev.render_sha256:
        raise ApiError(
            409,
            "files_changed",
            "Nothing was approved: the video file changed since it was last "
            "checked. Check the video again, then approve.",
        )
    # The approval covers the exact bytes: re-hash the files now and store
    # what is actually on disk.
    intent = _build_intent(rev.id, fields, actual_render_sha, captions_sha, chan["footer"])
    assert intent is not None
    now_dt = datetime.now(UTC)
    approval_id = uuid.uuid4()
    await session.execute(
        text(
            "UPDATE approval SET state = 'invalidated', invalidated_at = now() "
            "WHERE revision_id = :rid AND state = 'active'"
        ),
        {"rid": rev.id},
    )
    await session.execute(
        text(
            "INSERT INTO approval (id, revision_id, render_sha256, intent_digest, "
            "intent, state, approved_at) "
            "VALUES (:id, :rid, :sha, :digest, CAST(:intent AS jsonb), 'active', :at)"
        ),
        {
            "id": approval_id,
            "rid": rev.id,
            "sha": actual_render_sha,
            "digest": intent.digest(),
            "intent": _json_dumps(intent_to_dict(intent)),
            "at": now_dt,
        },
    )
    # Queue exactly one upload: the operation id is deterministic from the
    # digest, so two quick clicks or two tabs insert one row. A row that
    # already exists is queued again only when it provably sent nothing (the
    # same proof the store applies); a run that is in progress or crashed
    # mid-way is continued, never started over; a row that sent something is
    # refused here — resuming it is the only safe way on.
    operation_id = operation_id_for(rev.id, intent.digest())
    row_id = operation_row_id(operation_id)
    existing = (
        await session.execute(
            text("SELECT state_doc FROM publish_operation WHERE id = :id"),
            {"id": row_id},
        )
    ).fetchone()
    doc = existing[0] if existing is not None else None
    doc = doc if isinstance(doc, dict) else {}
    doc_state = doc.get("state")
    if existing is None:
        await session.execute(
            text(
                "INSERT INTO publish_operation "
                "(id, revision_id, project_id, approval_id, state, intent, "
                "intent_digest) "
                "VALUES (:id, :rid, :pid, :aid, 'requested', CAST(:intent AS "
                "jsonb), :digest)"
            ),
            {
                "id": row_id,
                "rid": rev.id,
                "pid": rev.project_id,
                "aid": approval_id,
                "intent": _json_dumps(intent_to_dict(intent)),
                "digest": intent.digest(),
            },
        )
    elif doc_state is None or state_proves_untouched_failure(doc):
        # Nothing was ever sent (or no state document at all): queue it
        # again from the top, exactly as a first approval would.
        await session.execute(
            text(
                "UPDATE publish_operation "
                "SET approval_id = :aid, state = 'requested', "
                "state_doc = '{}'::jsonb, error = NULL, attempts = 0, "
                "not_before = NULL, updated_at = now() "
                "WHERE id = :id"
            ),
            {"id": row_id, "aid": approval_id},
        )
    elif doc_state not in TERMINAL_STATES:
        # A run is in progress or crashed mid-way: continue it from its
        # saved state; never start it over.
        await session.execute(
            text(
                "UPDATE publish_operation SET approval_id = :aid, updated_at = now() WHERE id = :id"
            ),
            {"id": row_id, "aid": approval_id},
        )
    else:
        raise ApiError(
            409,
            "already_started",
            "Nothing was approved: this upload already started, and starting "
            "it again from zero could make a second copy of the video. Use "
            "Resume to continue it, or check your channel if a video may "
            "exist.",
        )
    await events.append(session, "publish.updated", rev.project_id, rev.id)
    return await get_page(session, app_settings, revision_id)


# --- resume: continue a halted operation, only when can_resume ----------------


async def resume(
    session: AsyncSession,
    app_settings: Settings,
    revision_id: uuid.UUID,
) -> dict[str, Any]:
    """POST /api/revisions/{id}/publish/resume: re-queue a halted upload."""
    rev = await _load_revision(session, revision_id)
    row = (
        (
            await session.execute(
                text(
                    "SELECT id, state_doc FROM publish_operation "
                    "WHERE revision_id = :rid AND intent_digest IS NOT NULL "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"rid": rev.id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ApiError(
            409,
            "cannot_resume",
            "Nothing to resume: no upload has been approved for this video "
            "yet. Approve the publish fields first.",
        )
    chan = await _channel_config(session)
    base = await _default_fields(session, rev, chan, await _video_title(session, rev))
    draft = await _draft_fields(session, rev.id)
    fields = _resolve_fields(base, draft)
    render_sha = rev.render_sha256 or ""
    intent = _build_intent(
        rev.id,
        fields,
        render_sha,
        _file_sha(await _captions_path_for(rev, session, app_settings)),
        chan["footer"],
    )
    digest = intent.digest() if intent is not None else ""
    approval_row = await _active_approval(session, rev.id)
    operation = await _operation_dict(session, rev.id, digest, None)
    state = (operation or {}).get("state") or ""
    if state not in ("failed", "needs_attention") or (
        approval_row is None or approval_row.intent_digest != digest
    ):
        if state == "complete":
            reason = "the upload already finished; what is on YouTube is listed below"
        elif state not in ("failed", "needs_attention"):
            reason = f"the upload is still running (state: {state})"
        else:
            reason = (
                "the approval for this upload no longer covers the current "
                "fields; approve the new fields before continuing it"
            )
        raise ApiError(409, "cannot_resume", f"Nothing to resume: {reason}.")
    await session.execute(
        text(
            "UPDATE publish_operation SET resume_requested = true, "
            "attempts = 0, not_before = NULL, updated_at = now() "
            "WHERE id = :id"
        ),
        {"id": row["id"]},
    )
    await events.append(session, "publish.updated", rev.project_id, rev.id)
    return await get_page(session, app_settings, revision_id)


# --- GET /api/publishing: real operations only --------------------------------


async def list_publishing(session: AsyncSession) -> list[dict[str, Any]]:
    rows = (
        (
            await session.execute(
                text(
                    "SELECT po.revision_id, po.project_id, po.state, po.state_doc, "
                    "po.youtube_url, po.youtube_video_id, po.updated_at, "
                    "r.title, r.poster_artifact_id "
                    "FROM publish_operation po JOIN revision r ON r.id = po.revision_id "
                    "WHERE po.intent_digest IS NOT NULL "
                    "ORDER BY po.updated_at DESC"
                )
            )
        )
        .mappings()
        .all()
    )
    items: list[dict[str, Any]] = []
    for row in rows:
        doc = dict(row["state_doc"] or {})
        state = str(doc.get("state") or row["state"])
        video_id = doc.get("video_id") or row["youtube_video_id"]
        youtube_url = row["youtube_url"] or (_WATCH.format(video_id=video_id) if video_id else None)
        items.append(
            {
                "revision_id": str(row["revision_id"]),
                "project_id": str(row["project_id"]),
                "title": row["title"],
                "poster_url": _media_url(row["poster_artifact_id"]),
                "state": state,
                "youtube_url": youtube_url,
                "at": rfc3339(row["updated_at"]),
            }
        )
    return items
