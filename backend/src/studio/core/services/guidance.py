"""Versioned editorial guidance and owner approval of director proposals."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.models import GuidanceProposal, GuidanceVersion
from studio.core.services.serializers import guidance_proposal_dict, guidance_version_dict
from studio.errors import ApiError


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
        "proposals": [guidance_proposal_dict(p) for p in proposals],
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
        "proposal": guidance_proposal_dict(prop),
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
        "proposal": guidance_proposal_dict(prop),
        "version": guidance_version_dict(new_ver) if new_ver else None,
    }


async def reject_proposal(session: AsyncSession, proposal_id: uuid.UUID) -> dict:
    prop = await _lock_pending_proposal(session, proposal_id)
    prop.state = "rejected"
    prop.resolved_at = datetime.now(UTC)
    await session.flush()
    return {"proposal": guidance_proposal_dict(prop), "version": None}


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
    return {"proposal": guidance_proposal_dict(prop), "version": None}
