"""Revision service: state machine, readiness invariants, restore, branch, combine."""

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from sqlalchemy import CursorResult, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core import events
from studio.core.jobs import JobLauncher
from studio.core.media import resolve_artifact_path
from studio.core.models import (
    Artifact,
    Candidate,
    Claim,
    GuidanceVersion,
    JobOutbox,
    Project,
    Remark,
    Revision,
    Run,
    Source,
)
from studio.core.services.serializers import (
    claim_dict,
    remark_dict,
    revision_is_stuck_queued,
    revision_summary_dict,
)
from studio.core.services.status_line import refresh_status_line
from studio.director.db import det_uuid
from studio.errors import ApiError

#: Allowed state transitions for a revision. Ready is strictly terminal/immutable.
REVISION_TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"scripting", "failed"}),
    "scripting": frozenset({"voicing", "failed"}),
    "voicing": frozenset({"animating", "failed"}),
    "animating": frozenset({"rendering", "failed"}),
    "rendering": frozenset({"checking", "failed"}),
    "checking": frozenset({"ready", "failed"}),
    "ready": frozenset(),
    "failed": frozenset({"queued"}),
}


def verify_ready_invariants(
    rev: Revision,
    *,
    video_artifact: Artifact | None = None,
    media_dir: Path,
) -> None:
    """Enforce contract readiness invariants before marking a revision ready."""
    if not rev.render_sha256:
        raise ApiError(409, "invalid_state", "ready revision requires render_sha256")
    if rev.duration_ms is None or rev.duration_ms <= 0:
        raise ApiError(409, "invalid_state", "ready revision requires positive duration_ms")
    for cue in rev.cues or []:
        start_ms = cue.get("start_ms", -1)
        end_ms = cue.get("end_ms", -1)
        if start_ms < 0 or end_ms < start_ms or end_ms > rev.duration_ms:
            raise ApiError(409, "invalid_state", "caption cues must lie inside duration_ms")
    for check in rev.checks or []:
        if check.get("status") == "fail":
            raise ApiError(
                409,
                "invalid_state",
                f"check {check.get('code', 'unknown')} failed",
            )
    if video_artifact is None or not video_artifact.path:
        raise ApiError(409, "invalid_state", "ready revision requires a stored video file")
    with resolve_artifact_path(media_dir, video_artifact.path).open("rb") as handle:
        actual_hash = hashlib.file_digest(handle, "sha256").hexdigest()
    if actual_hash != rev.render_sha256:
        raise ApiError(409, "invalid_state", "video file hash does not match render_sha256")


def _media_url(artifact_id: uuid.UUID | None) -> str | None:
    return f"/api/media/{artifact_id}" if artifact_id is not None else None


async def get_revision(session: AsyncSession, revision_id: uuid.UUID) -> dict:
    rev = (
        await session.execute(select(Revision).where(Revision.id == revision_id))
    ).scalar_one_or_none()
    if rev is None:
        raise ApiError(404, "not_found", "revision not found", revision_id=str(revision_id))

    claims_out: list[dict] = []
    raw_claim_ids = [uuid.UUID(str(cid)) for cid in (rev.claim_ids or [])]
    if raw_claim_ids:
        claim_rows = (
            (await session.execute(select(Claim).where(Claim.id.in_(raw_claim_ids))))
            .scalars()
            .all()
        )
        source_ids = [c.source_id for c in claim_rows if c.source_id is not None]
        sources_by_id: dict[uuid.UUID, Source] = {}
        if source_ids:
            src_rows = (
                (await session.execute(select(Source).where(Source.id.in_(source_ids))))
                .scalars()
                .all()
            )
            sources_by_id = {s.id: s for s in src_rows}
        claims_by_id = {c.id: c for c in claim_rows}
        for cid in raw_claim_ids:
            c = claims_by_id.get(cid)
            if c is not None:
                src = sources_by_id.get(c.source_id) if c.source_id else None
                claims_out.append(claim_dict(c, src))
    if not claims_out:
        # Truth in the panel: a revision that cites no claim of this project
        # (cited ids that no longer resolve, a script made before the ledger)
        # shows the project's claims instead of an empty list while the
        # project has them - the videos are made from this ledger.
        fallback_rows = (
            (
                await session.execute(
                    select(Claim)
                    .where(Claim.project_id == rev.project_id)
                    .order_by(Claim.created_at.asc(), Claim.id.asc())
                )
            )
            .scalars()
            .all()
        )
        fallback_source_ids = [c.source_id for c in fallback_rows if c.source_id is not None]
        fallback_sources: dict[uuid.UUID, Source] = {}
        if fallback_source_ids:
            fallback_src_rows = (
                (await session.execute(select(Source).where(Source.id.in_(fallback_source_ids))))
                .scalars()
                .all()
            )
            fallback_sources = {s.id: s for s in fallback_src_rows}
        for c in fallback_rows:
            claims_out.append(
                claim_dict(c, fallback_sources.get(c.source_id) if c.source_id else None)
            )

    remarks = (
        (
            await session.execute(
                select(Remark).where(Remark.revision_id == rev.id).order_by(Remark.at_ms.asc())
            )
        )
        .scalars()
        .all()
    )

    # What each remark named (ADR 0020): the remark_targets artifact of this
    # revision. The review screen places a remark at the sentence its quote
    # names, or says "whole video" instead of a misleading 0:00 pin.
    targets_art = (
        (
            await session.execute(
                select(Artifact)
                .where(Artifact.revision_id == rev.id, Artifact.kind == "remark_targets")
                .order_by(Artifact.created_at.desc(), Artifact.id.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    remark_targets: list[dict] = []
    if targets_art is not None and isinstance(targets_art.content, dict):
        for item in targets_art.content.get("requests") or []:
            if not isinstance(item, dict):
                continue
            panel = item.get("panel")
            remark_targets.append(
                {
                    "id": str(item.get("id", "")),
                    "at_ms": int(item.get("at_ms") or 0),
                    "quote": str(item.get("quote", "")),
                    "short": str(item.get("short", "")),
                    "panel": panel if isinstance(panel, str) else None,
                    "kind": str(item.get("kind", "")),
                    "line_ids": [str(x) for x in (item.get("line_ids") or [])],
                    "target": str(item.get("target", "")),
                }
            )

    summary = revision_summary_dict(rev)
    mo = dict(rev.mental_object or {})
    voice = dict(rev.voice or {})
    return {
        **summary,
        "title": rev.title,
        "mental_object": {
            "summary": mo.get("summary", ""),
            "mechanism": mo.get("mechanism", ""),
            "picture": mo.get("picture", ""),
            "maps_to": list(mo.get("maps_to") or []),
            "breaks_at": list(mo.get("breaks_at") or []),
            "viewer_can_predict": list(mo.get("viewer_can_predict") or []),
        },
        "video_url": _media_url(rev.video_artifact_id),
        "poster_url": _media_url(rev.poster_artifact_id),
        "srt_url": _media_url(rev.srt_artifact_id),
        "vtt_url": _media_url(rev.vtt_artifact_id),
        "script": list(rev.script or []),
        "scenes": list(rev.scenes or []),
        "cues": list(rev.cues or []),
        "claims": claims_out,
        "remarks": [remark_dict(r) for r in remarks],
        "remark_targets": remark_targets,
        "voice": {"model": voice.get("model", ""), "voice": voice.get("voice", "")},
        "checks": list(rev.checks or []),
        "render_sha256": rev.render_sha256,
    }


async def transition_revision(
    session: AsyncSession,
    revision_id: uuid.UUID,
    target_state: str,
    *,
    progress: float | None = None,
    detail: str | None = None,
    error: str | None = None,
    media_dir: Path | None = None,
) -> dict:
    rev = (
        await session.execute(select(Revision).where(Revision.id == revision_id).with_for_update())
    ).scalar_one_or_none()
    if rev is None:
        raise ApiError(404, "not_found", "revision not found", revision_id=str(revision_id))

    allowed = REVISION_TRANSITIONS.get(rev.state, frozenset())
    if target_state not in allowed:
        raise ApiError(
            409,
            "invalid_transition",
            f"cannot transition revision from {rev.state!r} to {target_state!r}",
            current_state=rev.state,
            target_state=target_state,
        )

    if target_state == "ready":
        if media_dir is None:
            raise ValueError("media_dir is required to mark a revision ready")
        video_art = None
        if rev.video_artifact_id is not None:
            video_art = (
                await session.execute(select(Artifact).where(Artifact.id == rev.video_artifact_id))
            ).scalar_one_or_none()
        # Hashing a video takes a while; keep the event loop free.
        await asyncio.to_thread(
            verify_ready_invariants, rev, video_artifact=video_art, media_dir=media_dir
        )

    now = datetime.now(UTC)
    rev.state = target_state
    if progress is not None:
        rev.progress = progress
    if detail is not None:
        rev.detail = detail
    if error is not None:
        rev.error = error
    elif target_state == "queued":
        rev.error = None
    if target_state == "ready":
        rev.ready_at = now
        rev.progress = 1.0
        if detail is None:
            # A finished video says so; the last stage text ("Running final
            # checks") must not stay on the record (truth in the status).
            rev.detail = "Ready"
        cand = (
            await session.execute(
                select(Candidate).where(Candidate.id == rev.candidate_id).with_for_update()
            )
        ).scalar_one()
        # An older revision that finishes late must not replace a newer one.
        current = (
            await session.execute(
                select(Revision.number).where(Revision.id == cand.latest_ready_revision_id)
            )
        ).scalar_one_or_none()
        if current is None or (rev.number > current and not rev.branch):
            cand.latest_ready_revision_id = rev.id
        cand.updated_at = now
    rev.updated_at = now
    await session.flush()
    await refresh_status_line(session, rev.project_id)
    await events.append(session, "revision.updated", rev.project_id, rev.id)
    return revision_summary_dict(rev)


async def _next_revision_number(session: AsyncSession, candidate_id: uuid.UUID) -> int:
    max_num = (
        await session.execute(
            select(func.coalesce(func.max(Revision.number), 0)).where(
                Revision.candidate_id == candidate_id
            )
        )
    ).scalar_one()
    return int(max_num) + 1


async def _cancel_pending_production_jobs(session: AsyncSession, revision_id: uuid.UUID) -> int:
    """Pull the pending produce/retry outbox rows of one revision (Retry on a
    stuck queued revision: a row the claim loop never dispatched must not also
    start once it recovers)."""
    result = await session.execute(
        update(JobOutbox)
        .where(
            JobOutbox.state == "pending",
            JobOutbox.target_id == revision_id,
            JobOutbox.job_type.in_(("start_produce", "start_revise", "retry_revision")),
        )
        .values(state="failed")
    )
    return int(cast(CursorResult[Any], result).rowcount or 0)


async def _resume_revision_run(session: AsyncSession, revision_id: uuid.UUID) -> None:
    """Mark the revision's run active again when its video is queued again.

    A stopped video's run ended (cancelled) with the stop; Continue starts
    the pipeline again and the worker marks the same run running from its
    saved checkpoint (the retry mode carries the run id). Resetting the row
    here - in the retry job's transaction - keeps it honest between the press
    and the worker's start, instead of a stale finished_at on a run that is
    being made again. A finished ('done') run is never reopened. The run is
    found like in production.creative.db.settle_revision_runs (workflow id
    patterns plus the deterministic never-started produce run id).
    """
    rid = str(revision_id)
    runs = (
        (
            await session.execute(
                select(Run)
                .where(
                    Run.state.in_(("queued", "running", "failed", "cancelled")),
                    or_(
                        Run.workflow_id.in_([f"produce-{rid}", f"revise-{rid}", f"retry-{rid}"]),
                        Run.workflow_id.like(f"retry-{rid}-%"),
                        Run.id == det_uuid(f"produce-run:{revision_id}"),
                    ),
                )
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    now = datetime.now(UTC)
    for run in runs:
        run.state = "queued"
        run.started_at = None
        run.finished_at = None
        run.updated_at = now


async def _project_producing_again(session: AsyncSession, project_id: uuid.UUID) -> None:
    """A queued video makes a settled project 'producing' again.

    Settling a project's state when its videos finished (see
    refresh_project_status_line) must not hide a video being made again:
    Continue on a stopped video moves a settled project back to 'producing'
    with an empty status line, which the activity list reads as "Working".
    """
    proj = (
        await session.execute(select(Project).where(Project.id == project_id).with_for_update())
    ).scalar_one_or_none()
    if proj is None or proj.state not in ("ready", "idle"):
        return
    proj.state = "producing"
    proj.updated_at = datetime.now(UTC)
    await refresh_status_line(session, project_id)
    await events.append(session, "project.updated", project_id, project_id)


async def retry_revision(
    session: AsyncSession, launcher: JobLauncher, revision_id: uuid.UUID
) -> dict:
    """Queue a failed revision again; the worker continues from its saved work.

    A revision queued with no workflow progress for over ten minutes (its
    workflow was lost with a dead worker) gets the same Retry: pending start
    rows are pulled and a fresh retry job is queued. Its state stays "queued"
    (queued -> queued is not a transition). Continuing a stopped video marks
    its ended run queued again and moves a settled project back to
    producing; the worker marks the run running when the retry starts.
    """
    rev = await session.get(Revision, revision_id)
    if rev is not None and rev.state == "queued" and revision_is_stuck_queued(rev):
        await _cancel_pending_production_jobs(session, revision_id)
        await _resume_revision_run(session, revision_id)
        await _project_producing_again(session, rev.project_id)
        await launcher.retry_revision(session, revision_id)
        return revision_summary_dict(rev)
    if rev is not None and rev.state != "failed":
        raise ApiError(
            409, "invalid_state", f"cannot retry revision in state {rev.state!r}", state=rev.state
        )
    summary = await transition_revision(
        session, revision_id, "queued", progress=0.0, detail="Queued to try again"
    )
    if rev is not None:
        await _resume_revision_run(session, revision_id)
        await _project_producing_again(session, rev.project_id)
    await launcher.retry_revision(session, revision_id)
    return summary


#: States in which a revision is still being made and can be stopped.
STOPPABLE_REVISION_STATES = frozenset(
    {"queued", "scripting", "voicing", "animating", "rendering", "checking"}
)


async def stop_revision(
    session: AsyncSession, launcher: JobLauncher, revision_id: uuid.UUID
) -> dict:
    """Ask the worker to stop one revision being made; 202 with the record.

    The API process does not run workflows, so this writes a ``stop_revision``
    outbox job (the same way stopping a task does); the worker cancels the
    durable workflow within seconds, keeps the finished work and marks the
    revision failed with a plain reason - and in that same transaction ends
    the revision's run (cancelled, finished_at set) and settles the project
    when its last video settles. Pressing twice writes no second job while
    one is still pending.
    """
    rev = (
        await session.execute(select(Revision).where(Revision.id == revision_id).with_for_update())
    ).scalar_one_or_none()
    if rev is None:
        raise ApiError(404, "not_found", "revision not found", revision_id=str(revision_id))
    if rev.state not in STOPPABLE_REVISION_STATES:
        reason = (
            "this video is already finished"
            if rev.state == "ready"
            else "this video is not being made, so there is nothing to stop"
        )
        raise ApiError(
            409,
            "invalid_state",
            f"cannot stop revision in state {rev.state!r}: {reason}",
            state=rev.state,
        )
    pending_stop = (
        await session.execute(
            select(JobOutbox.id)
            .where(
                JobOutbox.job_type == "stop_revision",
                JobOutbox.target_id == revision_id,
                JobOutbox.state.in_(("pending", "dispatched")),
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if pending_stop is None:
        await launcher.stop_revision(session, revision_id)
    return revision_summary_dict(rev)


async def restore_revision(
    session: AsyncSession,
    revision_id: uuid.UUID,
    as_mode: str,
) -> dict:
    if as_mode not in ("revision", "branch"):
        raise ApiError(422, "validation_error", "as must be 'revision' or 'branch'")

    src = (
        await session.execute(select(Revision).where(Revision.id == revision_id))
    ).scalar_one_or_none()
    if src is None:
        raise ApiError(404, "not_found", "revision not found", revision_id=str(revision_id))
    if src.state != "ready":
        raise ApiError(
            409,
            "invalid_state",
            f"cannot restore revision in state {src.state!r}",
            state=src.state,
        )

    cand = (
        await session.execute(
            select(Candidate).where(Candidate.id == src.candidate_id).with_for_update()
        )
    ).scalar_one()
    next_num = await _next_revision_number(session, cand.id)
    now = datetime.now(UTC)
    is_branch = as_mode == "branch"
    summary_text = (
        f"Branched from rev {src.number}" if is_branch else f"Restored from rev {src.number}"
    )

    new_rev = Revision(
        candidate_id=src.candidate_id,
        project_id=src.project_id,
        number=next_num,
        parent_ids=[str(src.id)],
        branch=is_branch,
        state="ready",
        progress=src.progress,
        detail=src.detail,
        duration_ms=src.duration_ms,
        ready_at=now,
        change_summary=summary_text,
        cause_quote=None,
        approved_at=None,
        title=src.title,
        mental_object=dict(src.mental_object or {}),
        video_artifact_id=src.video_artifact_id,
        poster_artifact_id=src.poster_artifact_id,
        srt_artifact_id=src.srt_artifact_id,
        vtt_artifact_id=src.vtt_artifact_id,
        script=list(src.script or []),
        scenes=list(src.scenes or []),
        cues=list(src.cues or []),
        claim_ids=list(src.claim_ids or []),
        voice=dict(src.voice or {}),
        checks=list(src.checks or []),
        render_sha256=src.render_sha256,
        guidance_version_id=src.guidance_version_id,
        script_text=src.script_text,
    )
    session.add(new_rev)
    await session.flush()

    if not is_branch or cand.latest_ready_revision_id is None:
        cand.latest_ready_revision_id = new_rev.id
    cand.updated_at = now
    await session.flush()
    await refresh_status_line(session, new_rev.project_id)
    await events.append(session, "revision.updated", new_rev.project_id, new_rev.id)
    return revision_summary_dict(new_rev)


async def combine_revisions(
    session: AsyncSession,
    launcher: JobLauncher,
    project_id: uuid.UUID,
    visuals_revision_id: uuid.UUID,
    script_revision_id: uuid.UUID,
    note: str | None = None,
) -> dict:
    proj = (
        await session.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if proj is None:
        raise ApiError(404, "not_found", "project not found", project_id=str(project_id))

    vis = (
        await session.execute(select(Revision).where(Revision.id == visuals_revision_id))
    ).scalar_one_or_none()
    scr = (
        await session.execute(select(Revision).where(Revision.id == script_revision_id))
    ).scalar_one_or_none()
    if vis is None or scr is None:
        raise ApiError(404, "not_found", "source revision not found")
    if vis.project_id != project_id or scr.project_id != project_id:
        raise ApiError(422, "validation_error", "revisions must belong to the target project")
    if vis.state != "ready" or scr.state != "ready":
        raise ApiError(409, "invalid_state", "both source revisions must be ready to combine")

    cand = (
        await session.execute(
            select(Candidate).where(Candidate.id == vis.candidate_id).with_for_update()
        )
    ).scalar_one()
    next_num = await _next_revision_number(session, cand.id)

    # A combined revision is made now, so it records the guidance version that
    # is current at combine time (restore keeps its source's version).
    current_guidance_id = (
        await session.execute(
            select(GuidanceVersion.id).order_by(GuidanceVersion.version.desc()).limit(1)
        )
    ).scalar_one_or_none()

    new_rev = Revision(
        candidate_id=cand.id,
        project_id=project_id,
        number=next_num,
        parent_ids=[str(vis.id), str(scr.id)],
        branch=False,
        state="queued",
        progress=0.0,
        detail="Queued combined revision",
        change_summary=(
            f"Visuals from {vis.title or cand.title}, script from {scr.title or 'source'}"
        ),
        cause_quote=note,
        title=vis.title or cand.title,
        mental_object=dict(scr.mental_object or {}),
        script=list(scr.script or []),
        scenes=list(vis.scenes or []),
        claim_ids=list(scr.claim_ids or []),
        voice=dict(scr.voice or {}),
        guidance_version_id=current_guidance_id,
        script_text=scr.script_text,
    )
    session.add(new_rev)
    await session.flush()

    run = Run(project_id=project_id, kind="combine", state="queued", note=note)
    session.add(run)
    await session.flush()
    await refresh_status_line(session, project_id)
    await launcher.start_produce(session, project_id, cand.id, new_rev.id, run_id=run.id)
    await events.append(session, "revision.updated", project_id, new_rev.id)
    return revision_summary_dict(new_rev)
