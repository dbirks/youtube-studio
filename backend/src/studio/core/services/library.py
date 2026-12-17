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
from studio.core.services.serializers import project_dict
from studio.errors import ApiError

_START_SEL = "\x01M\x02"
_STOP_SEL = "\x01/M\x02"
_HEADLINE_OPTS = (
    f"StartSel={_START_SEL}, StopSel={_STOP_SEL}, "
    "MaxFragments=1, MaxWords=24, MinWords=6, HighlightAll=false"
)
_VALID_SIMPLE_FILTERS = frozenset({"", "all", "published", "drafts", "research_only", "playlist"})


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
    if low == "research_only":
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
        "filter must be one of: all, published, drafts, research_only, playlist, playlist:<name>",
    )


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
    if not query_text or not allowed_ids:
        return {
            "projects": [project_dict(p) for p in filtered_projects],
            "hits": [],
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
                Transcript.variant,
                func.ts_headline("english", Transcript.text, tsq, _HEADLINE_OPTS).label("hl"),
            ).where(
                Transcript.project_id.in_(allowed_ids),
                Transcript.variant.in_(("raw", "cleaned")),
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
                "kind": "transcript",
                "project_id": str(proj.id),
                "title": proj.title,
                "before": before,
                "match": match,
                "after": after,
                "where": f"Voice note ({row.variant})",
            }
        )

    # 3. Script hits across revisions
    rev_text = func.coalesce(Revision.title, "") + " " + func.coalesce(Revision.script_text, "")
    rev_rows = (
        await session.execute(
            select(
                Revision.project_id,
                Revision.number,
                Revision.title,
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
        hits.append(
            {
                "kind": "script",
                "project_id": str(proj.id),
                "title": proj.title,
                "before": before,
                "match": match,
                "after": after,
                "where": f"Script · rev {row.number}",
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
                "where": "Claim",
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

    matched_projects = [project_dict(p) for p in filtered_projects if p.id in matched_project_ids]
    return {"projects": matched_projects, "hits": hits}
