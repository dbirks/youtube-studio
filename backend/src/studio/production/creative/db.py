"""Durable database helpers for production creative workflows.

Every revision transition is checked against the contract state machine and
announces exactly one ``revision.updated`` event when the state actually
changes (a repeated call for the same target state is a no-op). Creative
artifacts (scene source, manifest, segment audio) are stored with deterministic
ids under the revision, so restarts never create duplicates.
"""

from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from studio.core.media import resolve_artifact_path, store_bytes
from studio.core.services.status_line import (
    IN_FLIGHT_REVISION_STATES,
    STOPPED_REVISION_ERROR,
    VideoCounts,
    count_videos,
    video_status_line,
)
from studio.director.db import (
    append_event_sync,
    det_uuid,
    get_sync_engine,
    run_idempotent_effect,
    utcnow,
)
from studio.director.db_work import update_run_state
from studio.errors import ApiError

logger = logging.getLogger(__name__)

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

CREATE_SEGMENT_KIND = "segment_audio"
SCENE_SOURCE_KIND = "scene_source"
CREATIVE_MANIFEST_KIND = "creative_manifest"
VISUAL_REVIEW_KIND = "visual_review"
REVISION_COMPARE_KIND = "revision_compare"


def settle_revision_runs(
    conn: Connection,
    revision_id: uuid.UUID,
    *,
    state: str,
    error: str | None = None,
) -> int:
    """End every still-active run of one revision inside this transaction.

    A run row says which pipeline is making a video. When the revision
    settles - ready, failed, including the owner's stop - its run must end
    with it, or the badge and Home keep counting a video that is finished
    (seen live: stopped revisions' runs stayed 'running' forever). A run is
    found by the workflow id of the pipeline that started it
    (``produce-<revision>``, ``revise-<revision>``, ``retry-<revision>-…``
    with the per-press outbox suffix, or a legacy bare ``retry-<revision>``);
    a produce run that never started carries no workflow id, and its row id
    is the deterministic ``produce-run:<revision>`` uuid the handoff wrote.
    Only queued/running runs are touched, so calling it again - or after the
    workflow already finished its run - changes nothing.
    """
    rid = str(revision_id)
    result = conn.execute(
        text(
            """
            UPDATE run
            SET state = :state,
                error = COALESCE(:error, error),
                finished_at = COALESCE(finished_at, :now),
                updated_at = :now
            WHERE state IN ('queued', 'running')
              AND (
                  workflow_id IN (:produce_wfid, :revise_wfid, :retry_wfid)
                  OR workflow_id LIKE :retry_prefix
                  OR id = :produce_run_id
              )
            """
        ),
        {
            "state": state,
            "error": error,
            "now": utcnow(),
            "produce_wfid": f"produce-{rid}",
            "revise_wfid": f"revise-{rid}",
            "retry_wfid": f"retry-{rid}",
            "retry_prefix": f"retry-{rid}-%",
            "produce_run_id": det_uuid(f"produce-run:{revision_id}"),
        },
    )
    return int(result.rowcount or 0)


def _finished_videos_line(ready: int, failed: int, stopped: int = 0, in_progress: int = 0) -> str:
    """Backward-compatible wrapper around the shared plain count formatter."""
    return (
        video_status_line(
            VideoCounts(
                ready=ready,
                failed=failed,
                stopped=stopped,
                in_progress=in_progress,
            )
        )
        or ""
    )


def refresh_project_status_line(database_url: str, project_id: uuid.UUID) -> None:
    """Refresh the short video count after a revision changes state.

    A candidate with any ready revision is ready even when its newest
    revision was subsequently stopped. Otherwise its newest revision decides
    between in progress, failed, and owner-stopped. Active work does not hide
    the count, but it does keep a producing project in its producing state.
    A failure here never breaks the workflow that called it.
    """
    try:
        eng = get_sync_engine(database_url)
        with eng.begin() as conn:
            candidate_rows = (
                conn.execute(
                    text(
                        "SELECT id, latest_ready_revision_id FROM candidate WHERE project_id = :pid"
                    ),
                    {"pid": project_id},
                )
                .mappings()
                .all()
            )
            revision_rows = (
                conn.execute(
                    text(
                        "SELECT candidate_id, number, state, error FROM revision "
                        "WHERE project_id = :pid ORDER BY candidate_id, number"
                    ),
                    {"pid": project_id},
                )
                .mappings()
                .all()
            )
            revisions_by_candidate: dict[str, list[dict[str, Any]]] = {}
            for row in revision_rows:
                revisions_by_candidate.setdefault(str(row["candidate_id"]), []).append(
                    {
                        "number": int(row["number"]),
                        "state": str(row["state"]),
                        "error": row["error"],
                    }
                )
            candidates = [
                {
                    "latest_ready_revision_id": row["latest_ready_revision_id"],
                    "revisions": revisions_by_candidate.get(str(row["id"]), []),
                }
                for row in candidate_rows
            ]
            counts = count_videos(candidates)
            line = video_status_line(counts)
            if line is None:
                return
            has_in_flight = any(
                str(row["state"]) in IN_FLIGHT_REVISION_STATES for row in revision_rows
            )
            params: dict[str, Any] = {
                "line": line,
                "now": utcnow(),
                "pid": project_id,
            }
            current = conn.execute(
                text("SELECT state FROM project WHERE id = :pid"),
                {"pid": project_id},
            ).scalar_one_or_none()
            sql = "UPDATE project SET status_line = :line, updated_at = :now"
            settled = (
                current == "producing"
                and not has_in_flight
                and bool(counts.ready or counts.failed or counts.stopped)
            )
            if settled:
                sql += ", state = :state"
                params["state"] = "ready" if counts.ready else "idle"
            conn.execute(text(sql), params)
            if settled:
                append_event_sync(conn, "project.updated", project_id, project_id)
    except Exception as exc:  # noqa: BLE001 - the status line never breaks a workflow
        logger.warning("project status refresh failed for %s: %s", project_id, exc)


def transition_revision(
    database_url: str,
    revision_id: uuid.UUID,
    target: str,
    *,
    detail: str | None = None,
    progress: float | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    """Move a revision to *target* if allowed; no-op/one event if already there."""
    eng = get_sync_engine(database_url)
    result: dict[str, Any]
    settled_project: uuid.UUID | None = None
    with eng.begin() as conn:
        row = (
            conn.execute(
                text("SELECT state, project_id FROM revision WHERE id = :id FOR UPDATE"),
                {"id": revision_id},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ApiError(404, "not_found", "revision not found", revision_id=str(revision_id))
        current = str(row["state"])
        if current == target:
            if detail is not None or progress is not None:
                conn.execute(
                    text(
                        "UPDATE revision SET detail = COALESCE(:detail, detail), "
                        "progress = COALESCE(:progress, progress), updated_at = :now "
                        "WHERE id = :id"
                    ),
                    {"detail": detail, "progress": progress, "now": utcnow(), "id": revision_id},
                )
            result = {"state": current, "unchanged": True}
        allowed = REVISION_TRANSITIONS.get(current, frozenset())
        if target not in allowed:
            raise ApiError(
                409,
                "invalid_transition",
                f"cannot transition revision from {current!r} to {target!r}",
            )
        conn.execute(
            text(
                """
                UPDATE revision
                SET state = :target,
                    progress = COALESCE(:progress, progress),
                    detail = COALESCE(:detail, detail),
                    error = :error,
                    updated_at = :now
                WHERE id = :id
                """
            ),
            {
                "target": target,
                "progress": progress,
                "detail": detail,
                "error": error,
                "now": utcnow(),
                "id": revision_id,
            },
        )
        append_event_sync(conn, "revision.updated", row["project_id"], revision_id)
        result = {"state": target, "unchanged": False}
        # Every actual state change can alter the video count, including a
        # move into an in-flight stage or back to queued.
        settled_project = row["project_id"]
    if settled_project is not None:
        # After the commit: the refresh must see the settled revision.
        refresh_project_status_line(database_url, settled_project)
    return result


def note_progress(
    database_url: str,
    *,
    effect_key: str,
    revision_id: uuid.UUID,
    progress: float | None,
    detail: str,
) -> None:
    """Idempotently say what is happening in plain words."""

    def _do(conn: Connection) -> dict[str, Any]:
        row = (
            conn.execute(
                text("SELECT project_id FROM revision WHERE id = :id"),
                {"id": revision_id},
            )
            .mappings()
            .first()
        )
        if row is None:
            return {"missing": True}
        conn.execute(
            text(
                "UPDATE revision SET progress = COALESCE(:progress, progress), "
                "detail = :detail, updated_at = :now WHERE id = :id"
            ),
            {"progress": progress, "detail": detail, "now": utcnow(), "id": revision_id},
        )
        append_event_sync(conn, "revision.updated", row["project_id"], revision_id)
        return {"ok": True}

    run_idempotent_effect(database_url, effect_key, _do)


def fail_revision(
    database_url: str,
    revision_id: uuid.UUID,
    *,
    error: str,
    detail: str = "Stopped with a reason",
) -> None:
    eng = get_sync_engine(database_url)
    settled_project: uuid.UUID | None = None
    # An owner stop cancels the run (it was stopped, not broken); any other
    # failure fails it (the workflow's own abandon_run already ended it, so
    # this is a no-op there).
    run_state = "cancelled" if error == STOPPED_REVISION_ERROR else "failed"
    with eng.begin() as conn:
        row = (
            conn.execute(
                text("SELECT state, project_id FROM revision WHERE id = :id FOR UPDATE"),
                {"id": revision_id},
            )
            .mappings()
            .first()
        )
        if row is None:
            return
        current = str(row["state"])
        if current == "failed":
            conn.execute(
                text("UPDATE revision SET error = :err, detail = :d WHERE id = :id"),
                {"err": error, "d": detail, "id": revision_id},
            )
            # A repeated stop settle still ends a run left active on a
            # revision that failed before this ended runs (seen live). The
            # error can also change stopped <-> failed, so refresh afterward.
            settle_revision_runs(conn, revision_id, state=run_state, error=error)
            settled_project = row["project_id"]
        else:
            if "failed" not in REVISION_TRANSITIONS.get(current, frozenset()):
                return  # ready is terminal/immutable
            conn.execute(
                text(
                    "UPDATE revision SET state = 'failed', error = :err, detail = :d, "
                    "updated_at = :now WHERE id = :id"
                ),
                {"err": error, "d": detail, "now": utcnow(), "id": revision_id},
            )
            # The revision's run ends in the same transaction: a stopped or
            # failed video has no running pipeline to count (seen live: the run
            # row of two stopped revisions stayed 'running' forever).
            settle_revision_runs(conn, revision_id, state=run_state, error=error)
            append_event_sync(conn, "revision.updated", row["project_id"], revision_id)
            settled_project = row["project_id"]
    if settled_project is not None:
        # After the commit: the refresh must see the failed revision.
        refresh_project_status_line(database_url, settled_project)


def _load_artifact_content(conn: Connection, revision_id: uuid.UUID, kind: str) -> dict | None:
    row = (
        conn.execute(
            text(
                "SELECT content FROM artifact WHERE revision_id = :rid AND kind = :kind "
                "ORDER BY created_at DESC LIMIT 1"
            ),
            {"rid": revision_id, "kind": kind},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    content = row["content"]
    return dict(content) if isinstance(content, dict) else None


def _project_artifacts(conn: Connection, project_id: uuid.UUID) -> tuple[dict, list]:
    mental = conn.execute(
        text(
            "SELECT content FROM artifact WHERE project_id = :pid AND kind = 'mental_object' "
            "ORDER BY created_at DESC LIMIT 1"
        ),
        {"pid": project_id},
    ).scalar_one_or_none()
    tr_row = conn.execute(
        text(
            "SELECT content FROM artifact WHERE project_id = :pid AND kind = 'treatments' "
            "ORDER BY created_at DESC LIMIT 1"
        ),
        {"pid": project_id},
    ).scalar_one_or_none()
    mental_obj = dict(mental) if isinstance(mental, dict) else {}
    treatments: list = []
    if isinstance(tr_row, dict):
        raw = tr_row.get("treatments") or []
        treatments = list(raw) if isinstance(raw, list) else []
    return mental_obj, treatments


def _load_claims(conn: Connection, project_id: uuid.UUID) -> dict[str, dict]:
    rows = (
        conn.execute(
            text(
                """
                SELECT c.id, c.text, c.status, c.quote, c.locator, c.subject, c.unit,
                       s.title AS source_title, s.url AS source_url
                FROM claim c
                LEFT JOIN source s ON s.id = c.source_id
                WHERE c.project_id = :pid
                ORDER BY c.created_at ASC
                """
            ),
            {"pid": project_id},
        )
        .mappings()
        .all()
    )
    out: dict[str, dict] = {}
    for row in rows:
        out[str(row["id"])] = {
            "id": str(row["id"]),
            "text": str(row["text"]),
            "status": str(row["status"]),
            "quote": row["quote"],
            "locator": row["locator"],
            "subject": row["subject"] or "",
            "unit": row["unit"] or "",
            "source_title": row["source_title"],
            "source_url": row["source_url"],
        }
    return out


def load_production_input(
    database_url: str, revision_id: uuid.UUID, project_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """Load revision/candidate/project plus mental object, treatment, claims."""
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rev = (
            conn.execute(text("SELECT * FROM revision WHERE id = :rid"), {"rid": revision_id})
            .mappings()
            .first()
        )
        if rev is None:
            raise ApiError(404, "not_found", "revision not found", revision_id=str(revision_id))
        cand = (
            conn.execute(
                text("SELECT * FROM candidate WHERE id = :cid"), {"cid": rev["candidate_id"]}
            )
            .mappings()
            .one()
        )
        pid = project_id or rev["project_id"]
        proj = (
            conn.execute(text("SELECT * FROM project WHERE id = :pid"), {"pid": pid})
            .mappings()
            .one()
        )
        mental_obj, treatments = _project_artifacts(conn, pid)
        claims = _load_claims(conn, pid)
        if not claims and rev["claim_ids"]:
            # Combine/fork may point at claims on another project; include them by id.
            ids = [uuid.UUID(str(cid)) for cid in rev["claim_ids"]]
            rows = (
                conn.execute(
                    text(
                        "SELECT id, text, status, quote, subject, unit "
                        "FROM claim WHERE id = ANY(:ids)"
                    ),
                    {"ids": ids},
                )
                .mappings()
                .all()
            )
            for row in rows:
                claims[str(row["id"])] = {
                    "id": str(row["id"]),
                    "text": str(row["text"]),
                    "status": str(row["status"]),
                    "quote": row["quote"],
                    "subject": row["subject"] or "",
                    "unit": row["unit"] or "",
                }
    position = int(cand["position"] or 0)
    treatment: dict[str, Any]
    if 0 <= position < len(treatments) and isinstance(treatments[position], dict):
        treatment = dict(treatments[position])
    else:
        treatment = {
            "title": cand["title"],
            "mental_model": cand["idea"],
            "spatial_representation": cand["idea"],
            "what_moves_and_why": cand["idea"],
            "where_it_breaks": "",
            "viewer_can_predict": "",
        }
    base = {
        "revision_id": str(revision_id),
        "candidate_id": str(rev["candidate_id"]),
        "project_id": str(pid),
        "candidate_title": cand["title"],
        "candidate_idea": cand["idea"],
        "project_title": proj["title"],
        "project_goal": proj["goal"],
        "mental_object": mental_obj,
        "treatment": treatment,
        "claims": claims,
        "revision": {
            "id": str(rev["id"]),
            "number": rev["number"],
            "state": rev["state"],
            "parent_ids": list(rev["parent_ids"] or []),
            "branch": bool(rev["branch"]),
            "title": rev["title"],
            "mental_object": dict(rev["mental_object"] or {}),
            "script": list(rev["script"] or []),
            "scenes": list(rev["scenes"] or []),
            "cues": list(rev["cues"] or []),
            "claim_ids": list(rev["claim_ids"] or []),
            "voice": dict(rev["voice"] or {}),
            "render_sha256": rev["render_sha256"],
            "duration_ms": rev["duration_ms"],
        },
    }
    return base


def load_creative_manifest(database_url: str, revision_id: uuid.UUID) -> dict[str, Any] | None:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        return _load_artifact_content(conn, revision_id, CREATIVE_MANIFEST_KIND)


def load_scene_source(database_url: str, revision_id: uuid.UUID) -> str | None:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        content = _load_artifact_content(conn, revision_id, SCENE_SOURCE_KIND)
    if not content:
        return None
    source = content.get("scene_ts") or content.get("source") or ""
    return str(source) if source else None


def load_remark_requests(
    database_url: str, revision_id: uuid.UUID, *, note: str | None = None
) -> list[dict[str, Any]]:
    """Remarks on the revision become change requests, each quoting the owner exactly."""
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        scenes_raw = conn.execute(
            text("SELECT scenes FROM revision WHERE id = :rid"), {"rid": revision_id}
        ).scalar_one_or_none()
        rows = (
            conn.execute(
                text(
                    "SELECT id, at_ms, text, short, panel FROM remark "
                    "WHERE revision_id = :rid ORDER BY at_ms ASC, created_at ASC"
                ),
                {"rid": revision_id},
            )
            .mappings()
            .all()
        )
    scenes = [dict(s) for s in (scenes_raw or []) if isinstance(s, dict)]
    requests: list[dict[str, Any]] = []
    for row in rows:
        at_ms = int(row["at_ms"] or 0)
        scene = next(
            (s for s in scenes if int(s.get("start_ms", 0)) <= at_ms < int(s.get("end_ms", 0))),
            None,
        )
        requests.append(
            {
                "id": str(row["id"]),
                "at_ms": at_ms,
                "scene_id": str(scene["id"]) if scene else "",
                "scene_title": str(scene.get("title", "")) if scene else "",
                "quote": str(row["text"]),
                "short": str(row["short"] or ""),
                "panel": row["panel"],
            }
        )
    if not requests and note:
        requests.append(
            {
                "id": "note",
                "at_ms": 0,
                "scene_id": "",
                "scene_title": "",
                "quote": note,
                "short": "",
                "panel": None,
            }
        )
    return requests


def create_revision_from_base(
    database_url: str,
    *,
    base_revision_id: uuid.UUID,
    run_id: uuid.UUID | None,
    note: str | None = None,
) -> uuid.UUID:
    """Create one new revision for a revise run; old revision is untouched."""
    eng = get_sync_engine(database_url)
    suffix = str(run_id or note or base_revision_id)
    new_id = det_uuid(f"revise-rev:{base_revision_id}:{suffix}")
    project_id: uuid.UUID | None = None
    with eng.begin() as conn:
        existing = conn.execute(
            text("SELECT id FROM revision WHERE id = :nid"), {"nid": new_id}
        ).scalar_one_or_none()
        if existing is not None:
            return uuid.UUID(str(existing))
        base = (
            conn.execute(
                text("SELECT * FROM revision WHERE id = :bid FOR UPDATE"),
                {"bid": base_revision_id},
            )
            .mappings()
            .first()
        )
        if base is None:
            raise ApiError(
                404, "not_found", "source revision not found", revision_id=str(base_revision_id)
            )
        if base["state"] != "ready":
            raise ApiError(
                409,
                "invalid_state",
                f"cannot revise revision in state {base['state']!r}",
                state=base["state"],
            )
        project_id = uuid.UUID(str(base["project_id"]))
        next_number = int(
            conn.execute(
                text("SELECT COALESCE(MAX(number), 0) + 1 FROM revision WHERE candidate_id = :cid"),
                {"cid": base["candidate_id"]},
            ).scalar_one()
        )
        now = utcnow()
        conn.execute(
            text(
                """
                INSERT INTO revision (
                    id, candidate_id, project_id, number, parent_ids, branch,
                    state, progress, detail, change_summary, cause_quote, title,
                    mental_object, script, scenes, cues, claim_ids, voice,
                    guidance_version_id, script_text, created_at, updated_at
                )
                VALUES (
                    :id, :cid, :pid, :num, CAST(:parents AS jsonb), false,
                    'queued', 0.0, 'Queued to revise', '', :note, :title,
                    CAST(:mo AS jsonb), CAST(:script AS jsonb), CAST(:scenes AS jsonb),
                    CAST(:cues AS jsonb), CAST(:claims AS jsonb), CAST(:voice AS jsonb),
                    :gv, :stext, :now, :now
                )
                """
            ),
            {
                "id": new_id,
                "cid": base["candidate_id"],
                "pid": base["project_id"],
                "num": next_number,
                "parents": json.dumps([str(base["id"])]),
                "note": note,
                "title": base["title"],
                "mo": json.dumps(dict(base["mental_object"] or {})),
                "script": json.dumps(list(base["script"] or [])),
                "scenes": json.dumps(list(base["scenes"] or [])),
                "cues": json.dumps(list(base["cues"] or [])),
                "claims": json.dumps(list(base["claim_ids"] or [])),
                "voice": json.dumps(dict(base["voice"] or {})),
                # The guidance of today, not the base's: the revise start
                # step reads the accepted guidance once and writes its
                # version id on this revision (set_revision_guidance_version).
                "gv": None,
                "stext": base["script_text"],
                "now": now,
            },
        )
        append_event_sync(conn, "revision.updated", base["project_id"], new_id)
    if run_id is not None:
        update_run_state(database_url, run_id=run_id, state="running")
    if project_id is not None:
        refresh_project_status_line(database_url, project_id)
    return new_id


def set_revision_guidance_version(
    database_url: str, revision_id: uuid.UUID, version_id: str | None
) -> None:
    """Record the guidance version a revision was made with; no-op without one.

    A revision of an old video carries the guidance of today, not the base's
    id, so the revise start step writes the version it read once.
    """
    if version_id is None:
        return
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "UPDATE revision SET guidance_version_id = CAST(:gv AS uuid), "
                "updated_at = :now WHERE id = :id"
            ),
            {"gv": version_id, "now": utcnow(), "id": revision_id},
        )


def save_creative_artifact(
    database_url: str,
    *,
    revision_id: uuid.UUID,
    project_id: uuid.UUID,
    kind: str,
    title: str,
    content: dict[str, Any],
) -> str:
    """Upsert one JSON artifact attached to the revision with a deterministic id."""
    artifact_id = det_uuid(f"creative:{kind}:{revision_id}:{title}")
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO artifact (
                    id, project_id, revision_id, kind, title, mime_type,
                    content, search_text, created_at
                )
                VALUES (
                    :id, :pid, :rid, :kind, :title, 'application/json',
                    CAST(:content AS jsonb), :search, :now
                )
                ON CONFLICT (id) DO UPDATE SET
                    title = EXCLUDED.title,
                    content = EXCLUDED.content,
                    search_text = EXCLUDED.search_text
                """
            ),
            {
                "id": artifact_id,
                "pid": project_id,
                "rid": revision_id,
                "kind": kind,
                "title": title[:255],
                "content": json.dumps(content),
                "search": title,
                "now": utcnow(),
            },
        )
    return str(artifact_id)


def save_scene_source_artifact(
    database_url: str,
    *,
    revision_id: uuid.UUID,
    project_id: uuid.UUID,
    scene_ts: str,
    extra: dict[str, Any] | None = None,
) -> str:
    payload = {"scene_ts": scene_ts, **(extra or {})}
    return save_creative_artifact(
        database_url,
        revision_id=revision_id,
        project_id=project_id,
        kind=SCENE_SOURCE_KIND,
        title="Scene source",
        content=payload,
    )


def save_manifest_artifact(
    database_url: str,
    *,
    revision_id: uuid.UUID,
    project_id: uuid.UUID,
    manifest: dict[str, Any],
) -> str:
    return save_creative_artifact(
        database_url,
        revision_id=revision_id,
        project_id=project_id,
        kind=CREATIVE_MANIFEST_KIND,
        title="Creative manifest",
        content=manifest,
    )


def save_segment_artifacts(
    database_url: str,
    *,
    revision_id: uuid.UUID,
    project_id: uuid.UUID,
    media_dir: Path,
    segments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Store each segment WAV content-addressed and return manifest records."""
    media_dir.mkdir(parents=True, exist_ok=True)
    eng = get_sync_engine(database_url)
    out: list[dict[str, Any]] = []
    with eng.begin() as conn:
        for segment in segments:
            path = Path(segment["wav_path"])
            data = path.read_bytes()
            blob = store_bytes(media_dir, data)
            artifact_id = det_uuid(f"creative:segment:{revision_id}:{segment['id']}")
            conn.execute(
                text(
                    """
                    INSERT INTO artifact (
                        id, project_id, revision_id, kind, title, mime_type, path,
                        size_bytes, sha256, content, search_text, created_at
                    )
                    VALUES (
                        :id, :pid, :rid, 'segment_audio', :title, 'audio/wav', :path,
                        :size, :sha, CAST(:content AS jsonb), :search, :now
                    )
                    ON CONFLICT (id) DO UPDATE SET
                        path = EXCLUDED.path,
                        size_bytes = EXCLUDED.size_bytes,
                        sha256 = EXCLUDED.sha256,
                        content = EXCLUDED.content
                    """
                ),
                {
                    "id": artifact_id,
                    "pid": project_id,
                    "rid": revision_id,
                    "title": f"segment {segment['id']}",
                    "path": blob.rel_path,
                    "size": blob.size_bytes,
                    "sha": blob.sha256,
                    "content": json.dumps(
                        {
                            "segment_id": segment["id"],
                            "written": segment["written"],
                            "spoken": segment["spoken"],
                        }
                    ),
                    "search": segment["written"][:200],
                    "now": utcnow(),
                },
            )
            record = {
                "id": segment["id"],
                "written": segment["written"],
                "spoken": segment["spoken"],
                "check_status": segment.get("check_status", "pass"),
                "check_ok": bool(segment.get("check_ok", True)),
                "heard": segment.get("heard", ""),
                "artifact_id": str(artifact_id),
                "rel_path": blob.rel_path,
                "pause_after_ms": segment["pause_after_ms"],
            }
            out.append(record)
    return out


def copy_artifact_to_workdir(media_dir: Path, rel_path: str, destination: Path) -> Path:
    """Resolve a content-addressed segment audio artifact and copy it out."""
    source = resolve_artifact_path(media_dir, rel_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(source.read_bytes())
    return destination


def save_failed_checks(database_url: str, revision_id: uuid.UUID, rows: list[Any]) -> None:
    """Keep the check rows on a failed revision so partial diagnostics survive."""
    payload = [row.model_dump() if hasattr(row, "model_dump") else dict(row) for row in rows]
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text("UPDATE revision SET checks = CAST(:checks AS jsonb) WHERE id = :id"),
            {"checks": json.dumps(payload), "id": revision_id},
        )
