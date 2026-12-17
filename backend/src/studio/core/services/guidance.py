"""Versioned editorial guidance and owner approval of director proposals."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.models import GuidanceProposal, GuidanceVersion, Remark, Revision
from studio.core.services.serializers import guidance_proposal_dict, guidance_version_dict
from studio.errors import ApiError

#: Usage review 2026-12: evidence for a revision that was deleted reads
#: as this sentence instead of an id or an empty chip.
MISSING_REVISION_LABEL = "a version that no longer exists"
#: A remark further away than this from the evidence time is about something
#: else: the quote stays empty rather than showing words that do not belong.
QUOTE_WINDOW_MS = 1000


async def _evidence_out(session: AsyncSession, prop: GuidanceProposal) -> list[dict]:
    """Evidence items enriched with their revision label and remark quote.

    Stored rows only carry ``{revision_id, at_ms}`` (older rows too — the
    enrichment happens at read time, so existing proposals are filled as
    well). The label names the revision ("… rev 4"). A stored quote wins;
    without one it is the remark at that time on the same revision. A revision that no
    longer exists reads as :data:`MISSING_REVISION_LABEL`.
    """
    items = [item for item in (prop.evidence or []) if isinstance(item, dict)]
    rev_ids: set[uuid.UUID] = set()
    for item in items:
        raw = item.get("revision_id")
        if isinstance(raw, str):
            try:
                rev_ids.add(uuid.UUID(raw))
            except ValueError:
                pass
    revisions: dict[uuid.UUID, Revision] = {}
    remarks: dict[uuid.UUID, list[Remark]] = {}
    if rev_ids:
        rows = (
            (await session.execute(select(Revision).where(Revision.id.in_(rev_ids))))
            .scalars()
            .all()
        )
        revisions = {row.id: row for row in rows}
        remark_rows = (
            (await session.execute(select(Remark).where(Remark.revision_id.in_(rev_ids))))
            .scalars()
            .all()
        )
        for remark in remark_rows:
            remarks.setdefault(remark.revision_id, []).append(remark)
    out: list[dict] = []
    for item in items:
        raw_id = item.get("revision_id")
        revision_id = raw_id if isinstance(raw_id, str) else ""
        raw_at = item.get("at_ms")
        at_ms = int(raw_at) if isinstance(raw_at, (int, float)) else 0
        label = MISSING_REVISION_LABEL
        stored_quote = item.get("quote")
        quote = stored_quote if isinstance(stored_quote, str) else ""
        revision: Revision | None = None
        if revision_id != "":
            try:
                revision = revisions.get(uuid.UUID(revision_id))
            except ValueError:
                revision = None
        if revision is not None:
            label = f"{revision.title} rev {str(revision.number)}"
            near = [
                rem
                for rem in remarks.get(revision.id, [])
                if abs(rem.at_ms - at_ms) <= QUOTE_WINDOW_MS
            ]
            if quote == "" and near:
                quote = min(near, key=lambda rem: abs(rem.at_ms - at_ms)).text
        out.append({"revision_id": revision_id, "at_ms": at_ms, "label": label, "quote": quote})
    return out


async def _proposal_out(session: AsyncSession, prop: GuidanceProposal) -> dict:
    """The proposal dict with its evidence enriched (see :func:`_evidence_out`)."""
    out = guidance_proposal_dict(prop)
    out["evidence"] = await _evidence_out(session, prop)
    return out


def merge_guidance_contents(
    teaching: str,
    visual: str,
    glossary: dict[str, str],
    kind: str,
    proposed_content: dict[str, Any],
) -> tuple[str, str, dict[str, str]]:
    """One proposal's content applied to the current texts (pure, no ORM).

    The single version of the merge rules: :func:`_apply_proposal_to_version`
    (the async accept path) and the sync reader
    ``studio.production.creative.scripting.owner.load_guidance`` both call it,
    so the text a running video reads is built by the same code that stored
    it. ``full_text`` replaces, ``text`` appends on a new line, glossary
    entries merge term by term.
    """
    if kind == "teaching_guide":
        addition = str(proposed_content.get("text") or "").strip()
        if "full_text" in proposed_content:
            teaching = str(proposed_content["full_text"])
        elif addition:
            teaching = f"{teaching}\n{addition}".strip() if teaching else addition
    elif kind == "visual_guide":
        addition = str(proposed_content.get("text") or "").strip()
        if "full_text" in proposed_content:
            visual = str(proposed_content["full_text"])
        elif addition:
            visual = f"{visual}\n{addition}".strip() if visual else addition
    elif kind == "pronunciation_glossary":
        if "entries" in proposed_content and isinstance(proposed_content["entries"], dict):
            glossary.update(proposed_content["entries"])
        elif "term" in proposed_content and "pronunciation" in proposed_content:
            glossary[str(proposed_content["term"])] = str(proposed_content["pronunciation"])
    return teaching, visual, glossary


def _apply_proposal_to_version(
    current: GuidanceVersion | None,
    kind: str,
    proposed_content: dict[str, Any],
    next_num: int,
    now: datetime,
) -> GuidanceVersion:
    teaching = current.teaching_guide if current else ""
    visual = current.visual_guide if current else ""
    glossary = dict(current.pronunciation_glossary or {}) if current else {}
    teaching, visual, glossary = merge_guidance_contents(
        teaching, visual, glossary, kind, proposed_content
    )

    return GuidanceVersion(
        version=next_num,
        teaching_guide=teaching,
        visual_guide=visual,
        pronunciation_glossary=glossary,
        accepted_at=now,
    )


async def get_guidance(session: AsyncSession) -> dict:
    versions = (
        (await session.execute(select(GuidanceVersion).order_by(GuidanceVersion.version.desc())))
        .scalars()
        .all()
    )
    proposals = (
        (
            await session.execute(
                select(GuidanceProposal).order_by(GuidanceProposal.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    current = versions[0] if versions else None
    return {
        "current": guidance_version_dict(current) if current else None,
        "versions": [guidance_version_dict(v) for v in versions],
        "proposals": [await _proposal_out(session, p) for p in proposals],
    }


async def _lock_pending_proposal(session: AsyncSession, proposal_id: uuid.UUID) -> GuidanceProposal:
    prop = (
        await session.execute(
            select(GuidanceProposal).where(GuidanceProposal.id == proposal_id).with_for_update()
        )
    ).scalar_one_or_none()
    if prop is None:
        raise ApiError(
            404, "not_found", "guidance proposal not found", proposal_id=str(proposal_id)
        )
    if prop.state != "pending":
        raise ApiError(
            409,
            "invalid_state",
            f"guidance proposal is already {prop.state!r}",
            state=prop.state,
        )
    return prop


async def _create_next_version(
    session: AsyncSession, prop: GuidanceProposal, now: datetime
) -> GuidanceVersion:
    current = (
        await session.execute(
            select(GuidanceVersion).order_by(GuidanceVersion.version.desc()).limit(1)
        )
    ).scalar_one_or_none()
    max_ver = (
        await session.execute(select(func.coalesce(func.max(GuidanceVersion.version), 0)))
    ).scalar_one()
    new_ver = _apply_proposal_to_version(
        current, prop.kind, dict(prop.proposed_content or {}), int(max_ver) + 1, now
    )
    session.add(new_ver)
    await session.flush()
    return new_ver


async def accept_proposal(session: AsyncSession, proposal_id: uuid.UUID) -> dict:
    prop = await _lock_pending_proposal(session, proposal_id)
    now = datetime.now(UTC)
    new_ver = await _create_next_version(session, prop, now)
    prop.state = "accepted"
    prop.applied_version_id = new_ver.id
    prop.resolved_at = now
    await session.flush()
    return {
        "proposal": await _proposal_out(session, prop),
        "version": guidance_version_dict(new_ver),
    }


async def edit_proposal(
    session: AsyncSession,
    proposal_id: uuid.UUID,
    *,
    title: str | None = None,
    diff_text: str | None = None,
    proposed_content: dict[str, Any] | None = None,
    apply: bool = True,
) -> dict:
    prop = await _lock_pending_proposal(session, proposal_id)
    if title is not None:
        prop.title = title
    if diff_text is not None:
        prop.diff_text = diff_text
    if proposed_content is not None:
        prop.proposed_content = proposed_content

    new_ver = None
    if apply:
        now = datetime.now(UTC)
        new_ver = await _create_next_version(session, prop, now)
        prop.state = "accepted"
        prop.applied_version_id = new_ver.id
        prop.resolved_at = now
    await session.flush()
    return {
        "proposal": await _proposal_out(session, prop),
        "version": guidance_version_dict(new_ver) if new_ver else None,
    }


async def reject_proposal(session: AsyncSession, proposal_id: uuid.UUID) -> dict:
    prop = await _lock_pending_proposal(session, proposal_id)
    prop.state = "rejected"
    prop.resolved_at = datetime.now(UTC)
    await session.flush()
    return {"proposal": await _proposal_out(session, prop), "version": None}


async def project_only_proposal(
    session: AsyncSession,
    proposal_id: uuid.UUID,
    project_id: uuid.UUID | None = None,
) -> dict:
    prop = await _lock_pending_proposal(session, proposal_id)
    if project_id is not None:
        prop.project_id = project_id
    if prop.project_id is None:
        raise ApiError(
            422,
            "validation_error",
            "project_only requires a project_id on the proposal or request",
        )
    prop.state = "project_only"
    prop.resolved_at = datetime.now(UTC)
    await session.flush()
    return {"proposal": await _proposal_out(session, prop), "version": None}


async def current_guidance_for(
    session: AsyncSession, *, project_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """The accepted guidance text and version number production prompts read.

    Returns the latest accepted :class:`GuidanceVersion` text plus its version
    number; ``version`` is ``None`` while nothing has been accepted. When
    *project_id* is given, the text of proposals the owner marked "Only for
    this project" for that project is appended afterwards: those additions
    apply to that project only and never change the global version number.
    New revisions record the version they were made with in
    ``revision.guidance_version_id``.
    """
    current = (
        await session.execute(
            select(GuidanceVersion).order_by(GuidanceVersion.version.desc()).limit(1)
        )
    ).scalar_one_or_none()
    now = datetime.now(UTC)
    merged = current or GuidanceVersion(
        version=0,
        teaching_guide="",
        visual_guide="",
        pronunciation_glossary={},
        accepted_at=now,
    )
    applied_project_only: list[str] = []
    if project_id is not None:
        props = (
            (
                await session.execute(
                    select(GuidanceProposal)
                    .where(
                        GuidanceProposal.state == "project_only",
                        GuidanceProposal.project_id == project_id,
                    )
                    .order_by(GuidanceProposal.resolved_at)
                )
            )
            .scalars()
            .all()
        )
        for prop in props:
            merged = _apply_proposal_to_version(
                merged, prop.kind, dict(prop.proposed_content or {}), merged.version, now
            )
            applied_project_only.append(str(prop.id))
    return {
        "version": current.version if current else None,
        "version_id": str(current.id) if current else None,
        "teaching_guide": merged.teaching_guide,
        "visual_guide": merged.visual_guide,
        "pronunciation_glossary": dict(merged.pronunciation_glossary or {}),
        "project_only_applied": applied_project_only,
    }
