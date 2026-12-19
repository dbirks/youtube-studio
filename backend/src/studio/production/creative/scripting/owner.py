"""The owner's own words for ``write_script`` (orchestrator 09:35).

``owner_words`` is the owner's note of the project (the transcript of the
message that started it, verbatim) plus the stored wishes (artifact kind
``style_wishes``, ``content["wishes"]``) plus the goal. This loads them from
the development database; it never sends them anywhere else.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import text

from studio.core.services.guidance import merge_guidance_contents
from studio.director.db import det_uuid, utcnow
from studio.production.creative.db import get_sync_engine


def load_guidance(database_url: str, project_id: uuid.UUID) -> dict[str, Any]:
    """The accepted guidance a production run reads once at its start.

    Same meaning as ``core.services.guidance.current_guidance_for`` (the
    latest accepted version, plus the "Only for this project" additions of
    this project), built by the same merge rules: both paths call
    :func:`studio.core.services.guidance.merge_guidance_contents`. The
    version number and id are the accepted version's; project-only
    additions never change them. Returns ``{"version", "version_id",
    "teaching", "visual", "glossary"}``; ``version``/``version_id`` are
    ``None`` while nothing has been accepted and the texts are empty.
    """
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT id, version, teaching_guide, visual_guide, "
                    "pronunciation_glossary FROM guidance_version "
                    "ORDER BY version DESC LIMIT 1"
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            version: int | None = None
            version_id: str | None = None
            teaching = ""
            visual = ""
            glossary: dict[str, str] = {}
        else:
            version = int(row["version"])
            version_id = str(row["id"])
            teaching = str(row["teaching_guide"] or "")
            visual = str(row["visual_guide"] or "")
            glossary = dict(row["pronunciation_glossary"] or {})
        prop_rows = (
            conn.execute(
                text(
                    "SELECT kind, proposed_content FROM guidance_proposal "
                    "WHERE state = 'project_only' AND project_id = :pid "
                    "ORDER BY resolved_at"
                ),
                {"pid": project_id},
            )
            .mappings()
            .all()
        )
        proposals = [
            (str(item["kind"]), dict(item["proposed_content"] or {})) for item in prop_rows
        ]
    for kind, proposed_content in proposals:
        teaching, visual, glossary = merge_guidance_contents(
            teaching, visual, glossary, kind, proposed_content
        )
    return {
        "version": version,
        "version_id": version_id,
        "teaching": teaching,
        "visual": visual,
        "glossary": glossary,
    }


def load_owner_words(database_url: str, project_id: uuid.UUID, goal: str) -> str:
    """Verbatim owner note + stored style wishes + goal, in that order."""
    note_parts: list[str] = []
    wishes: list[str] = []
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT text FROM transcript WHERE project_id = :pid "
                    "AND variant = 'raw' AND state = 'done' "
                    "ORDER BY created_at ASC"
                ),
                {"pid": project_id},
            )
            .mappings()
            .all()
        )
        for row in rows:
            value = str(row["text"] or "").strip()
            if value:
                note_parts.append(value)
        artifact_rows = (
            conn.execute(
                text(
                    "SELECT content FROM artifact WHERE project_id = :pid "
                    "AND kind = 'style_wishes' ORDER BY created_at ASC"
                ),
                {"pid": project_id},
            )
            .mappings()
            .all()
        )
        for row in artifact_rows:
            content: Any = row["content"]
            if isinstance(content, dict):
                for wish in content.get("wishes") or []:
                    if isinstance(wish, str) and wish.strip():
                        wishes.append(wish.strip())
    parts: list[str] = []
    if note_parts:
        parts.append("\n\n".join(note_parts))
    if wishes:
        parts.append("Style wishes: " + "; ".join(wishes))
    if goal.strip():
        parts.append(f"Goal: {goal.strip()}")
    return "\n\n".join(parts)


def load_sibling_videos(
    database_url: str, project_id: uuid.UUID, exclude_candidate_id: uuid.UUID
) -> list[str]:
    """One line per OTHER video of the project (its title and idea).

    The videos of a project are produced separately, so the other treatments
    are already candidates in the database (orchestrator 10:30). The writer
    gets these as "told in the other videos, do not tell it here" so one
    video stays one idea instead of telling the whole story four times.
    """
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT title, idea FROM candidate WHERE project_id = :pid "
                    "AND id != :exclude ORDER BY position ASC"
                ),
                {"pid": project_id, "exclude": exclude_candidate_id},
            )
            .mappings()
            .all()
        )
    siblings: list[str] = []
    for row in rows:
        title = str(row["title"] or "").strip()
        idea = str(row["idea"] or "").strip()
        line = f"{title} — {idea}" if idea else title
        if line.strip():
            siblings.append(line.strip())
    return siblings


def load_project_angles(database_url: str, project_id: uuid.UUID) -> list[str]:
    """One angle per video of the project (title — idea), in position order."""
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT title, idea FROM candidate WHERE project_id = :pid "
                    "ORDER BY position ASC"
                ),
                {"pid": project_id},
            )
            .mappings()
            .all()
        )
    angles: list[str] = []
    for row in rows:
        title = str(row["title"] or "").strip()
        idea = str(row["idea"] or "").strip()
        line = f"{title} — {idea}" if idea else title
        if line.strip():
            angles.append(line.strip())
    return angles


def load_candidate_index(
    database_url: str, project_id: uuid.UUID, candidate_id: uuid.UUID
) -> int | None:
    """This video's position among the project's candidates, in position order.

    The division's items are in the same order as ``load_project_angles``, so
    the index finds this video's item.
    """
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rows = (
            conn.execute(
                text("SELECT id FROM candidate WHERE project_id = :pid ORDER BY position ASC"),
                {"pid": project_id},
            )
            .mappings()
            .all()
        )
    ids = [str(row["id"]) for row in rows]
    try:
        return ids.index(str(candidate_id))
    except ValueError:
        return None


def load_division(database_url: str, project_id: uuid.UUID) -> dict[str, Any] | None:
    """The project's stored script division, if one exists (11:52).

    The division is made once per project and stored as a project-scoped
    artifact, so every video of the project reads the same one and a video
    made later gets its idea from it instead of choosing its own.
    """
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT content FROM artifact WHERE project_id = :pid "
                    "AND kind = 'script_division' AND revision_id IS NULL "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"pid": project_id},
            )
            .mappings()
            .first()
        )
    if row is None:
        return None
    content: Any = row["content"]
    return content if isinstance(content, dict) else None


def save_division(database_url: str, project_id: uuid.UUID, plan: dict[str, Any]) -> dict[str, Any]:
    """Store the project's division once and return the stored one.

    Videos of one project can start at the same moment and each make a
    division. The first one stored wins and every video uses that one,
    otherwise two videos could take the same idea.
    """
    artifact_id = det_uuid(f"creative:script_division:{project_id}")
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO artifact (id, project_id, revision_id, kind, title, "
                "mime_type, content, search_text, created_at) VALUES "
                "(:id, :pid, NULL, 'script_division', 'Script division', "
                "'application/json', CAST(:content AS jsonb), 'script division', :now) "
                "ON CONFLICT (id) DO NOTHING"
            ),
            {
                "id": artifact_id,
                "pid": project_id,
                "content": json.dumps(plan),
                "now": utcnow(),
            },
        )
    return load_division(database_url, project_id) or plan


def apply_candidate_titles(database_url: str, project_id: uuid.UUID, plan: dict[str, Any]) -> None:
    """Store the division's titles where the app reads a candidate's title.

    The app shows ``candidate.title`` (``serializers.candidate_dict``). The
    division is made once per project and stored, so re-applying it writes the
    same titles: the result is the same after a crash. Division items are in
    the order the candidates were made in, so item *i* titles the project's
    candidate at position *i* - read from the stored candidate rows, never
    recomputed from a deterministic id (a second research round adds its own
    candidates with run-scoped ids; seen live 2026-12-19). Candidates beyond
    the plan keep the title the research wrote them.
    """
    items = plan.get("items") or []
    eng = get_sync_engine(database_url)
    now = utcnow()
    with eng.begin() as conn:
        rows = conn.execute(
            text(
                "SELECT id FROM candidate WHERE project_id = :pid "
                "ORDER BY position ASC, created_at ASC"
            ),
            {"pid": project_id},
        ).all()
        cand_ids = [row[0] for row in rows]
        for pos, item in enumerate(items):
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            if pos >= len(cand_ids):
                break
            conn.execute(
                text("UPDATE candidate SET title = :title, updated_at = :now WHERE id = :cid"),
                {"title": title, "now": now, "cid": cand_ids[pos]},
            )
