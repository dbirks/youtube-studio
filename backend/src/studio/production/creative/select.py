"""After candidates finish, the director chooses which to watch first from frames.

Only terminal latest revisions count; in-flight candidates wait. A failed
candidate never blocks the others. The choice is a single plain sentence from
looking at frames of each ready candidate, stored on Project.suggestion and
announced as a director message.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import text

from studio.core.media import resolve_artifact_path
from studio.core.services.serializers import name_revision_ids
from studio.director.config import RuntimeModels
from studio.director.db import append_event_sync, det_uuid, get_sync_engine, utcnow
from studio.director.db_ops import create_director_message
from studio.production.creative.vision_agents import run_pick_first

PICK_ARTIFACT_KIND = "watch_first"


def _latest_revisions(database_url: str, project_id: uuid.UUID) -> list[dict[str, Any]]:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        candidates = (
            conn.execute(
                text(
                    "SELECT id, title, position FROM candidate WHERE project_id = :pid "
                    "ORDER BY position ASC, created_at ASC"
                ),
                {"pid": project_id},
            )
            .mappings()
            .all()
        )
        out: list[dict[str, Any]] = []
        for candidate in candidates:
            rev = (
                conn.execute(
                    text(
                        "SELECT id, number, state, title, candidate_id FROM revision "
                        "WHERE candidate_id = :cid ORDER BY number DESC LIMIT 1"
                    ),
                    {"cid": candidate["id"]},
                )
                .mappings()
                .first()
            )
            out.append(
                {
                    "candidate_id": str(candidate["id"]),
                    "candidate_title": str(candidate["title"]),
                    "revision": dict(rev) if rev else None,
                }
            )
    return out


def _frame_artifacts(
    database_url: str, media_dir: Path, revision_id: uuid.UUID
) -> list[dict[str, str]]:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT title, path FROM artifact WHERE revision_id = :rid "
                    "AND kind = 'frame' ORDER BY title ASC"
                ),
                {"rid": revision_id},
            )
            .mappings()
            .all()
        )
    frames: list[dict[str, str]] = []
    for row in rows:
        try:
            resolved = resolve_artifact_path(media_dir, row["path"])
        except Exception:
            continue
        frames.append({"filename": str(row["title"]), "path": str(resolved)})
    if len(frames) > 4:
        step = max(1, len(frames) // 3)
        chosen = frames[::step][:3]
        # Ensure the last frame is among those looked at.
        if frames[-1]["filename"] not in {item["filename"] for item in chosen}:
            chosen.append(frames[-1])
        frames = chosen
    return frames


def _existing_pick(
    database_url: str, project_id: uuid.UUID, revision_ids: list[str]
) -> dict[str, Any] | None:
    eng = get_sync_engine(database_url)
    artifact_id = det_uuid(f"watch_first:{project_id}:{','.join(sorted(revision_ids))}")
    with eng.connect() as conn:
        row = (
            conn.execute(text("SELECT content FROM artifact WHERE id = :id"), {"id": artifact_id})
            .mappings()
            .first()
        )
    if row and isinstance(row["content"], dict):
        return dict(row["content"])
    return None


def _save_pick(
    database_url: str,
    *,
    project_id: uuid.UUID,
    revision_ids: list[str],
    chosen_revision_id: str,
    sentence: str,
) -> dict[str, Any]:
    eng = get_sync_engine(database_url)
    content = {"revision_id": chosen_revision_id, "sentence": sentence}
    artifact_id = det_uuid(f"watch_first:{project_id}:{','.join(sorted(revision_ids))}")
    now = utcnow()
    with eng.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO artifact (
                    id, project_id, kind, title, mime_type, content, search_text, created_at
                )
                VALUES (:id, :pid, 'watch_first', 'Which to watch first', 'application/json',
                        CAST(:content AS jsonb), :search, :now)
                ON CONFLICT (id) DO UPDATE SET content = EXCLUDED.content,
                                               search_text = EXCLUDED.search_text
                """
            ),
            {
                "id": artifact_id,
                "pid": project_id,
                "content": json.dumps(content),
                "search": sentence,
                "now": now,
            },
        )
        chosen_uuid = uuid.UUID(chosen_revision_id)
        proj_row = (
            conn.execute(
                text(
                    "SELECT suggested_revision_id, suggestion FROM project "
                    "WHERE id = :pid FOR UPDATE"
                ),
                {"pid": project_id},
            )
            .mappings()
            .one()
        )
        conn.execute(
            text(
                "UPDATE project SET suggested_revision_id = :rid, suggestion = :sentence, "
                "updated_at = :now WHERE id = :pid"
            ),
            {"rid": chosen_uuid, "sentence": sentence, "now": now, "pid": project_id},
        )
        if proj_row["suggestion"] != sentence or proj_row["suggested_revision_id"] != chosen_uuid:
            append_event_sync(conn, "project.updated", project_id, project_id)
    create_director_message(
        database_url,
        effect_key=f"pick-first-msg:{project_id}:{','.join(sorted(revision_ids))}",
        message_id=det_uuid(f"pick-first-msg:{project_id}:{','.join(sorted(revision_ids))}"),
        project_id=project_id,
        body_text=sentence,
    )
    return content


async def maybe_pick_watch_first(
    database_url: str,
    project_id: uuid.UUID,
    media_dir: Path,
    models_cfg: RuntimeModels,
) -> dict[str, Any]:
    candidates = _latest_revisions(database_url, project_id)
    if len(candidates) < 2:
        return {"picked": False, "reason": "fewer than two candidates"}
    for candidate in candidates:
        rev = candidate["revision"]
        if rev is None:
            return {"picked": False, "reason": "candidate has no revision yet"}
        if str(rev["state"]) not in ("ready", "failed"):
            return {"picked": False, "reason": "candidates still running"}
    ready = [
        candidate
        for candidate in candidates
        if candidate["revision"] and candidate["revision"]["state"] == "ready"
    ]
    if not ready:
        return {"picked": False, "reason": "no ready candidate"}
    # The owner-facing sentence names videos by title, never by revision id:
    # the pick-first model is told to name the revision it chose.
    titles = {str(candidate["revision"]["id"]): candidate["candidate_title"] for candidate in ready}
    revision_ids = [str(candidate["revision"]["id"]) for candidate in ready]
    existing = _existing_pick(database_url, project_id, revision_ids)
    if existing is not None:
        cached_sentence = name_revision_ids(existing.get("sentence"), titles)
        return {"picked": True, "cached": True, **existing, "sentence": cached_sentence}
    pick_candidates: list[dict[str, Any]] = []
    for candidate in ready:
        rev_id = uuid.UUID(str(candidate["revision"]["id"]))
        frames = _frame_artifacts(database_url, media_dir, rev_id)
        if not frames:
            continue
        pick_candidates.append(
            {
                "revision_id": str(rev_id),
                "title": str(candidate["revision"]["title"] or candidate["candidate_title"]),
                "candidate_title": candidate["candidate_title"],
                "frames": frames,
            }
        )
    if not pick_candidates:
        return {"picked": False, "reason": "ready candidates have no stored frames"}
    pick, usage = await run_pick_first(pick_candidates, models_cfg)
    allowed_ids = {item["revision_id"] for item in pick_candidates}
    chosen = (
        pick.revision_id if pick.revision_id in allowed_ids else pick_candidates[0]["revision_id"]
    )
    sentence = name_revision_ids(pick.sentence.strip().replace("\n", " "), titles) or ""
    _save_pick(
        database_url,
        project_id=project_id,
        revision_ids=revision_ids,
        chosen_revision_id=chosen,
        sentence=sentence,
    )
    return {
        "picked": True,
        "revision_id": chosen,
        "sentence": sentence,
        "usage": usage.model_dump(),
        "artifact_id": str(det_uuid(f"watch_first:{project_id}:{','.join(sorted(revision_ids))}")),
    }


def selection_step_result(
    database_url: str,
    project_id_str: str,
    revision_id_str: str,
) -> dict[str, Any]:
    """Read whether a project has finished enough to pick; used by durable step."""
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        states = (
            conn.execute(
                text(
                    "SELECT r.id, r.state FROM revision r WHERE r.project_id = :pid "
                    "AND r.id IN (SELECT id FROM (SELECT id, ROW_NUMBER() OVER "
                    "(PARTITION BY candidate_id ORDER BY number DESC) rn FROM revision "
                    "WHERE project_id = :pid) t WHERE rn = 1)"
                ),
                {"pid": uuid.UUID(project_id_str)},
            )
            .mappings()
            .all()
        )
    return {"revision_id": revision_id_str, "states": [dict(row) for row in states]}
