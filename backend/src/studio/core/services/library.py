"""Library search service using Postgres full-text search and ts_headline."""

import uuid

from sqlalchemy import exists, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.models import (
    Artifact,
    Candidate,
    Claim,
    Project,
    PublishOperation,
    Revision,
    Transcript,
)
from studio.errors import ApiError

_START_SEL = "\x01M\x02"
_STOP_SEL = "\x01/M\x02"
_HEADLINE_OPTS = (
    f"StartSel={_START_SEL}, StopSel={_STOP_SEL}, "
    "MaxFragments=1, MaxWords=24, MinWords=6, HighlightAll=false"
)
_VALID_SIMPLE_FILTERS = frozenset({"", "all", "published", "drafts", "research", "playlist"})


def _split_headline(headline: str) -> tuple[str, str, str]:
    start = headline.find(_START_SEL)
    if start == -1:
        cleaned = headline.replace(_START_SEL, "").replace(_STOP_SEL, "")
        return cleaned, "", ""
    after_start = start + len(_START_SEL)
    end = headline.find(_STOP_SEL, after_start)
    if end == -1:
        before = headline[:start].replace(_START_SEL, "").replace(_STOP_SEL, "")
        match = headline[after_start:].replace(_START_SEL, "").replace(_STOP_SEL, "")
        return before, match, ""
    before = headline[:start].replace(_START_SEL, "").replace(_STOP_SEL, "")
    match = headline[after_start:end]
    after = headline[end + len(_STOP_SEL) :].replace(_START_SEL, "").replace(_STOP_SEL, "")
    return before, match, after


def _apply_project_filter(stmt, filter_value: str):
    norm = (filter_value or "").strip()
    low = norm.lower()
    if low in ("", "all"):
        return stmt.where(Project.state != "archived")
    if low == "published":
        pub_exists = exists().where(
            PublishOperation.project_id == Project.id,
            PublishOperation.state.in_(("published", "scheduled")),
        )
        return stmt.where(Project.state != "archived", pub_exists)
    if low == "drafts":
        pub_exists = exists().where(
            PublishOperation.project_id == Project.id,
            PublishOperation.state.in_(("published", "scheduled")),
        )
        cand_exists = exists().where(Candidate.project_id == Project.id)
        return stmt.where(Project.state != "archived", cand_exists, ~pub_exists)
    if low == "research":
        cand_exists = exists().where(Candidate.project_id == Project.id)
        return stmt.where(
            Project.state.in_(("researching", "idle")),
            ~cand_exists,
        )
    if low == "playlist":
        return stmt.where(Project.state != "archived", Project.playlist.is_not(None))
    if low.startswith("playlist:"):
        playlist_name = norm.split(":", 1)[1].strip()
        if not playlist_name:
            raise ApiError(422, "validation_error", "playlist filter requires a name")
        return stmt.where(Project.state != "archived", Project.playlist == playlist_name)
    raise ApiError(
        422,
        "validation_error",
        "filter must be one of: all, published, drafts, research, playlist, playlist:<name>",
    )


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


async def _playlist_names(session: AsyncSession) -> list[str]:
    """Distinct playlist names across the live library, for the filter chips.

    The Library chips are named per playlist ("Playlist: LLM inference",
    handoff 07); a studio without playlists shows no playlist chip at all
    (usage review 2026-12). The list is independent of the current
    search filter so the chips do not jump around while typing.
    """
    rows = (
        await session.execute(
            select(Project.playlist)
            .where(Project.state != "archived", Project.playlist.is_not(None))
            .distinct()
            .order_by(Project.playlist)
        )
    ).all()
    return [playlist for (playlist,) in rows if playlist]


async def _project_cards(session: AsyncSession, projects: list[Project]) -> list[dict]:
    """One card per project: picture, one summary line and the one thing to do with it."""
    ids = [p.id for p in projects]
    revisions = (
        await session.execute(
            select(
                Revision.project_id,
                Revision.candidate_id,
                Revision.id,
                Revision.state,
                Revision.poster_artifact_id,
            )
            .where(Revision.project_id.in_(ids))
            .order_by(Revision.ready_at.desc().nulls_last())
        )
    ).all()
    uploads = (
        await session.execute(
            select(PublishOperation)
            .where(
                PublishOperation.project_id.in_(ids),
                PublishOperation.state.in_(("published", "scheduled")),
            )
            .order_by(PublishOperation.updated_at.desc())
        )
    ).scalars()
    upload_for: dict[uuid.UUID, PublishOperation] = {}
    for upload in uploads:
        upload_for.setdefault(upload.project_id, upload)

    cards = []
    for proj in projects:
        mine = [r for r in revisions if r.project_id == proj.id]
        pictured = [r for r in mine if r.state == "ready" and r.poster_artifact_id]
        # Prefer the revision the director suggests, else the newest finished one.
        pictured.sort(key=lambda r: r.id != proj.suggested_revision_id)
        upload = upload_for.get(proj.id)
        card = {
            "id": str(proj.id),
            "title": proj.title,
            "poster_url": f"/api/media/{pictured[0].poster_artifact_id}" if pictured else None,
            "action_label": "Review",
            "action_href": f"/projects/{proj.id}/review",
            "action_external": False,
            "category": "draft",
        }
        if upload is not None:
            when = f"{upload.updated_at:%b} {upload.updated_at.day}"
            card["meta"] = " · ".join(filter(None, [f"{upload.state} {when}", proj.playlist]))
            card["category"] = "published"
            if upload.youtube_url:
                card["action_label"] = "On YouTube ↗"
                card["action_href"] = upload.youtube_url
                card["action_external"] = True
        elif mine:
            candidates = len({r.candidate_id for r in mine})
            card["meta"] = f"{_plural(candidates, 'candidate')} · {_plural(len(mine), 'revision')}"
        else:
            card["meta"] = "research only · never published"
            card["action_label"] = "Research"
            card["category"] = "research"
        cards.append(card)
    return cards


def _spoken_at(script: list[dict], cues: list[dict], match: str) -> int | None:
    """When the matched word is said: its caption if there is one, else its line."""
    needle = match.lower()
    for segment in script or []:
        if needle and needle in str(segment.get("written", "")).lower():
            for cue in cues or []:
                inside = segment["start_ms"] <= cue["start_ms"] < segment["end_ms"]
                if inside and needle in str(cue.get("text", "")).lower():
                    return cue["start_ms"]
            return segment["start_ms"]
    return None


async def search_library(
    session: AsyncSession,
    *,
    q: str = "",
    filter_value: str = "",
) -> dict:
    proj_stmt = _apply_project_filter(
        select(Project).order_by(Project.updated_at.desc()), filter_value
    )
    filtered_projects = (await session.execute(proj_stmt)).scalars().all()
    projects_by_id = {p.id: p for p in filtered_projects}
    allowed_ids = list(projects_by_id.keys())

    query_text = (q or "").strip()
    playlists = await _playlist_names(session)
    if not query_text or not allowed_ids:
        return {
            "projects": await _project_cards(session, list(filtered_projects)),
            "hits": [],
            "playlists": playlists,
        }

    tsq = func.websearch_to_tsquery("english", query_text)
    hits: list[dict] = []
    matched_project_ids: set[uuid.UUID] = set()

    # 1. Research / artifact hits
    art_text = func.coalesce(Artifact.title, "") + " " + func.coalesce(Artifact.search_text, "")
    art_rows = (
        await session.execute(
            select(
                Artifact.project_id,
                Artifact.kind,
                Artifact.title,
                func.ts_headline("english", art_text, tsq, _HEADLINE_OPTS).label("hl"),
            ).where(
                Artifact.project_id.in_(allowed_ids),
                Artifact.search_tsv.op("@@")(tsq),
            )
        )
    ).all()
    for row in art_rows:
        proj = projects_by_id[row.project_id]
        matched_project_ids.add(proj.id)
        before, match, after = _split_headline(row.hl or "")
        hits.append(
            {
                "kind": "research",
                "project_id": str(proj.id),
                "title": proj.title,
                "before": before,
                "match": match,
                "after": after,
                "where": row.title or row.kind.replace("_", " ").capitalize(),
            }
        )

    # 2. Voice-note transcript hits
    tr_rows = (
        await session.execute(
            select(
                Transcript.project_id,
                Transcript.created_at,
                func.ts_headline("english", Transcript.text, tsq, _HEADLINE_OPTS).label("hl"),
            ).where(
                Transcript.project_id.in_(allowed_ids),
                Transcript.variant == "cleaned",
                Transcript.search_tsv.op("@@")(tsq),
            )
        )
    ).all()
    for row in tr_rows:
        proj = projects_by_id[row.project_id]
        matched_project_ids.add(proj.id)
        before, match, after = _split_headline(row.hl or "")
        hits.append(
            {
                "kind": "voice_note",
                "project_id": str(proj.id),
                "title": proj.title,
                "before": before,
                "match": match,
                "after": after,
                "where": f"{row.created_at:%b} {row.created_at.day}",
            }
        )

    # 3. Script hits across revisions
    rev_text = func.coalesce(Revision.title, "") + " " + func.coalesce(Revision.script_text, "")
    rev_rows = (
        await session.execute(
            select(
                Revision.id,
                Revision.candidate_id,
                Revision.project_id,
                Revision.number,
                Revision.script,
                Revision.cues,
                func.ts_headline("english", rev_text, tsq, _HEADLINE_OPTS).label("hl"),
            ).where(
                Revision.project_id.in_(allowed_ids),
                Revision.search_tsv.op("@@")(tsq),
            )
        )
    ).all()
    for row in rev_rows:
        proj = projects_by_id[row.project_id]
        matched_project_ids.add(proj.id)
        before, match, after = _split_headline(row.hl or "")
        at_ms = _spoken_at(row.script, row.cues, match)
        hits.append(
            {
                "kind": "script",
                "project_id": str(proj.id),
                "title": proj.title,
                "before": before,
                "match": match,
                "after": after,
                "where": f"rev {row.number}",
                "revision_id": str(row.id),
                "candidate_id": str(row.candidate_id),
                "at_ms": at_ms,
            }
        )

    # 4. Claim hits
    claim_text = func.coalesce(Claim.text, "") + " " + func.coalesce(Claim.quote, "")
    claim_rows = (
        await session.execute(
            select(
                Claim.project_id,
                func.ts_headline("english", claim_text, tsq, _HEADLINE_OPTS).label("hl"),
            ).where(
                Claim.project_id.in_(allowed_ids),
                Claim.search_tsv.op("@@")(tsq),
            )
        )
    ).all()
    for row in claim_rows:
        proj = projects_by_id[row.project_id]
        matched_project_ids.add(proj.id)
        before, match, after = _split_headline(row.hl or "")
        hits.append(
            {
                "kind": "claim",
                "project_id": str(proj.id),
                "title": proj.title,
                "before": before,
                "match": match,
                "after": after,
                "where": "",
            }
        )

    # 5. Direct project title/goal matches
    proj_match_ids = set(
        (
            await session.execute(
                select(Project.id).where(
                    Project.id.in_(allowed_ids),
                    text("project.search_tsv @@ websearch_to_tsquery('english', :q)").bindparams(
                        q=query_text
                    ),
                )
            )
        )
        .scalars()
        .all()
    )
    matched_project_ids.update(proj_match_ids)

    matched_projects = await _project_cards(
        session, [p for p in filtered_projects if p.id in matched_project_ids]
    )
    return {"projects": matched_projects, "hits": hits, "playlists": playlists}
