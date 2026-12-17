"""Capability-gated tools for child task agents."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from pydantic_ai import Agent, RunContext
from sqlalchemy import text

from studio.director.claims import _format_locator, verify_quote_in_sources
from studio.director.db import det_uuid, get_sync_engine
from studio.director.db_ops import save_artifact
from studio.director.db_work import save_source, update_task_progress
from studio.director.policy import plain_style, verify_calculation
from studio.director.schemas import CalculationSpec
from studio.research import (
    ResearchError,
    Resolver,
    SearchProvider,
    combined_search,
    fetch,
    numbered_lines,
    wrap_untrusted,
)


@dataclass
class ChildToolDeps:
    database_url: str
    run_id: uuid.UUID
    project_id: uuid.UUID | None
    task_id: uuid.UUID
    capabilities: frozenset[str]
    task_title: str
    notes: list[dict[str, Any]] = field(default_factory=list)
    proposed_claims: list[dict[str, Any]] = field(default_factory=list)
    fetched_sources: list[dict[str, Any]] = field(default_factory=list)
    search_providers: Sequence[SearchProvider] | None = None
    fetch_resolver: Resolver | None = None
    fetch_transport: Any | None = None


def _ensure_not_cancelled(deps: ChildToolDeps) -> None:
    eng = get_sync_engine(deps.database_url)
    with eng.connect() as conn:
        state = conn.execute(
            text("SELECT state FROM task WHERE id = :id"),
            {"id": deps.task_id},
        ).scalar_one_or_none()
    if state == "cancelled":
        raise asyncio.CancelledError("Task stopped by owner")


async def _ensure_not_cancelled_async(deps: ChildToolDeps) -> None:
    await asyncio.to_thread(_ensure_not_cancelled, deps)


def _excerpt_matching_lines(
    full_text: str, query: str, max_chars: int = 10000, *, include_line_numbers: bool = True
) -> str:
    lines = full_text.splitlines()
    tokens = [t.casefold() for t in query.split() if len(t) > 2]
    if not tokens:
        raw = "\n".join(lines[:140])
        return (numbered_lines(raw) if include_line_numbers else raw)[:max_chars]
    matched_idx: list[int] = []
    for idx, line in enumerate(lines):
        low = line.casefold()
        if any(tok in low for tok in tokens):
            matched_idx.append(idx)
    if not matched_idx:
        raw = "\n".join(lines[:120])
        return (numbered_lines(raw) if include_line_numbers else raw)[:max_chars]
    chosen: set[int] = set()
    for idx in matched_idx[:25]:
        for k in range(max(0, idx - 2), min(len(lines), idx + 4)):
            chosen.add(k)
    if include_line_numbers:
        snippets = [f"{i + 1:5d} | {lines[i]}" for i in sorted(chosen)]
    else:
        snippets = [lines[i] for i in sorted(chosen)]
    out = "\n".join(snippets)
    return out[:max_chars]


def register_granted_tools(agent: Agent[ChildToolDeps, str], capabilities: frozenset[str]) -> None:
    """Register ONLY the tools explicitly granted in *capabilities*."""

    if "web.search" in capabilities:

        @agent.tool
        async def search_web(ctx: RunContext[ChildToolDeps], query: str) -> str:
            """Search papers, repos, HF, and web using 2-5 focused keywords (no 'site:')."""
            if "web.search" not in ctx.deps.capabilities:
                raise PermissionError("web.search capability not granted")
            await _ensure_not_cancelled_async(ctx.deps)
            await asyncio.to_thread(
                update_task_progress,
                ctx.deps.database_url,
                task_id=ctx.deps.task_id,
                progress=0.25,
                detail=f"Searching for {plain_style(query, max_len=120)}",
            )
            res = await combined_search(
                query, providers=ctx.deps.search_providers, limit=5, timeout=10.0
            )
            lines = []
            for item in res.results[:12]:
                lines.append(
                    f"- [{item.provider}] {item.title}\n  URL: {item.url}\n  {item.snippet}"
                )
            if res.errors:
                lines.append(
                    "Provider notices: " + "; ".join(f"{k}: {v}" for k, v in res.errors.items())
                )
            body = "\n".join(lines) if lines else "No search results found."
            wrapped, _ = wrap_untrusted(body, source="combined_search")
            return wrapped

    if "web.fetch" in capabilities:

        @agent.tool
        async def fetch_url(ctx: RunContext[ChildToolDeps], url: str) -> str:
            """Fetch a web page or paper and return an untrusted excerpt."""
            if "web.fetch" not in ctx.deps.capabilities:
                raise PermissionError("web.fetch capability not granted")
            await _ensure_not_cancelled_async(ctx.deps)
            host = urlsplit(url).netloc or url[:60]
            await asyncio.to_thread(
                update_task_progress,
                ctx.deps.database_url,
                task_id=ctx.deps.task_id,
                progress=0.5,
                detail=f"Reading {host}",
            )
            try:
                fetched = await fetch(
                    url,
                    resolver=ctx.deps.fetch_resolver,
                    transport=ctx.deps.fetch_transport,
                )
            except (ResearchError, ValueError) as exc:
                return f"Could not fetch URL ({plain_style(str(exc))})."

            if ctx.deps.project_id is not None:
                sid = await asyncio.to_thread(
                    save_source,
                    ctx.deps.database_url,
                    project_id=ctx.deps.project_id,
                    title=fetched.title or fetched.final_url,
                    url=fetched.final_url,
                    content_text=fetched.text,
                    sha256=fetched.sha256,
                )
            else:
                sid = det_uuid(f"source:{ctx.deps.run_id}:{fetched.final_url}")

            ctx.deps.fetched_sources.append(
                {
                    "id": str(sid),
                    "url": fetched.final_url,
                    "title": fetched.title or fetched.final_url,
                    "chars": len(fetched.text),
                }
            )
            numbered = numbered_lines(fetched.text)[:12000]
            wrapped, _ = wrap_untrusted(numbered, source=fetched.final_url)
            return f"Saved source ({len(fetched.text)} chars). Excerpt:\n{wrapped}"

        @agent.tool
        async def read_source_lines(
            ctx: RunContext[ChildToolDeps], source_url: str, query: str
        ) -> str:
            """Search inside a previously fetched source for exact lines and quotes."""
            if "web.fetch" not in ctx.deps.capabilities:
                raise PermissionError("web.fetch capability not granted")
            await _ensure_not_cancelled_async(ctx.deps)
            if ctx.deps.project_id is None:
                return "No project sources stored."

            def _load_src():
                eng = get_sync_engine(ctx.deps.database_url)
                target = source_url.strip().rstrip("/")
                with eng.connect() as conn:
                    row = (
                        conn.execute(
                            text(
                                "SELECT url, content_text FROM source "
                                "WHERE project_id = :pid AND rtrim(url, '/') = :url"
                            ),
                            {"pid": ctx.deps.project_id, "url": target},
                        )
                        .mappings()
                        .first()
                    )
                    if row is None and target:
                        row = (
                            conn.execute(
                                text(
                                    "SELECT url, content_text FROM source "
                                    "WHERE project_id = :pid AND url ILIKE :pat LIMIT 1"
                                ),
                                {"pid": ctx.deps.project_id, "pat": f"%{target}%"},
                            )
                            .mappings()
                            .first()
                        )
                    return row

            row = await asyncio.to_thread(_load_src)
            if row is None:
                return "Source URL not found in saved sources."
            excerpt = _excerpt_matching_lines(str(row["content_text"]), query)
            wrapped, _ = wrap_untrusted(excerpt, source=str(row["url"]))
            return wrapped

    if "project.read" in capabilities:

        @agent.tool
        async def read_project_context(ctx: RunContext[ChildToolDeps]) -> str:
            """Read existing project goal, notes, claims, and saved source list."""
            if "project.read" not in ctx.deps.capabilities:
                raise PermissionError("project.read capability not granted")
            await _ensure_not_cancelled_async(ctx.deps)
            if ctx.deps.project_id is None:
                return "No project associated with this task."

            def _load_proj():
                eng = get_sync_engine(ctx.deps.database_url)
                with eng.connect() as conn:
                    proj = (
                        conn.execute(
                            text("SELECT title, goal, state FROM project WHERE id = :pid"),
                            {"pid": ctx.deps.project_id},
                        )
                        .mappings()
                        .first()
                    )
                    sources = (
                        conn.execute(
                            text(
                                "SELECT title, url FROM source "
                                "WHERE project_id = :pid ORDER BY created_at"
                            ),
                            {"pid": ctx.deps.project_id},
                        )
                        .mappings()
                        .all()
                    )
                    claims = (
                        conn.execute(
                            text(
                                "SELECT text, status, quote FROM claim "
                                "WHERE project_id = :pid ORDER BY created_at"
                            ),
                            {"pid": ctx.deps.project_id},
                        )
                        .mappings()
                        .all()
                    )
                    notes = (
                        conn.execute(
                            text(
                                "SELECT kind, title, content FROM artifact "
                                "WHERE project_id = :pid AND kind IN ('task_note', 'calculation') "
                                "ORDER BY created_at"
                            ),
                            {"pid": ctx.deps.project_id},
                        )
                        .mappings()
                        .all()
                    )
                    return proj, sources, claims, notes

            proj, sources, claims, notes = await asyncio.to_thread(_load_proj)
            parts = []
            if proj:
                parts.append(f"Project: {proj['title']}\nGoal: {proj['goal']}")
            if sources:
                parts.append(
                    "Saved sources:\n" + "\n".join(f"- {s['title']} ({s['url']})" for s in sources)
                )
            if notes:
                note_lines = []
                for n in notes[:20]:
                    content = dict(n["content"] or {})
                    summary_txt = str(content.get("summary") or content.get("claim") or "")[:400]
                    findings_txt = "; ".join(
                        str(f)[:160] for f in (content.get("findings") or [])[:5]
                    )
                    line = f"- [{n['kind']}] {n['title']}: {summary_txt}"
                    if findings_txt:
                        line += f" | Key findings: {findings_txt}"
                    note_lines.append(line)
                parts.append("Existing task notes & calculations:\n" + "\n".join(note_lines))
            if claims:
                parts.append(
                    "Existing claims:\n"
                    + "\n".join(f"- [{c['status']}] {c['text']}" for c in claims[:15])
                )
            return "\n\n".join(parts) if parts else "Project has no prior notes yet."

    if "note.write" in capabilities:

        @agent.tool
        async def save_note(
            ctx: RunContext[ChildToolDeps],
            title: str,
            summary: str,
            findings: list[str],
            calculations: list[dict[str, Any]] | None = None,
        ) -> str:
            """Save structured task findings immediately so partial progress is durable."""
            if "note.write" not in ctx.deps.capabilities:
                raise PermissionError("note.write capability not granted")
            await _ensure_not_cancelled_async(ctx.deps)
            note_idx = len(ctx.deps.notes)
            note_obj = {
                "title": plain_style(title, max_len=200),
                "summary": plain_style(summary),
                "findings": findings,
                "calculations": calculations or [],
            }
            ctx.deps.notes.append(note_obj)
            await asyncio.to_thread(
                update_task_progress,
                ctx.deps.database_url,
                task_id=ctx.deps.task_id,
                progress=0.85,
                detail="Writing research notes",
            )
            art_id = det_uuid(f"task-partial-note:{ctx.deps.task_id}:{note_idx}")
            await asyncio.to_thread(
                save_artifact,
                ctx.deps.database_url,
                effect_key=f"task-partial-note:{ctx.deps.task_id}:{note_idx}",
                artifact_id=art_id,
                project_id=ctx.deps.project_id,
                run_id=ctx.deps.run_id,
                task_id=ctx.deps.task_id,
                kind="task_note",
                title=note_obj["title"] or ctx.deps.task_title,
                content=note_obj,
                search_text=f"{note_obj['title']} {note_obj['summary']} {' '.join(findings)}",
            )
            return f"Saved note: {note_obj['title']}"

    if "claim.write" in capabilities:

        @agent.tool
        async def propose_claim(
            ctx: RunContext[ChildToolDeps],
            text: str,
            source_url: str | None = None,
            quote: str | None = None,
            calculation_expression: str | None = None,
            calculation_inputs: dict[str, float] | None = None,
            calculation_result: float | None = None,
            calculation_unit: str = "",
            derived_from: list[str] | None = None,
        ) -> str:
            """Record a candidate claim and immediately verify its verbatim quote or calculation."""
            if "claim.write" not in ctx.deps.capabilities:
                raise PermissionError("claim.write capability not granted")
            await _ensure_not_cancelled_async(ctx.deps)
            entry: dict[str, Any] = {
                "text": text,
                "source_url": source_url,
                "quote": quote,
                "quote_verified": False,
            }
            feedback_parts: list[str] = []
            if calculation_expression is not None and calculation_result is not None:
                calc_spec = CalculationSpec(
                    expression=calculation_expression,
                    inputs=calculation_inputs or {},
                    result=calculation_result,
                    unit=calculation_unit,
                    derived_from=derived_from or [],
                )
                ok, actual = verify_calculation(calc_spec)
                entry["calculation"] = calc_spec.model_dump()
                entry["calc_verified"] = ok
                if ok:
                    feedback_parts.append(
                        f"calculation verified ({calculation_expression} = {actual})"
                    )
                else:
                    feedback_parts.append(
                        f"calculation FAILED check (computed {actual} != {calculation_result}); "
                        "fix numbers"
                    )
            if quote and ctx.deps.project_id is not None:
                matched_src, loc = await asyncio.to_thread(
                    verify_quote_in_sources,
                    ctx.deps.database_url,
                    ctx.deps.project_id,
                    source_url,
                    quote,
                )
                if matched_src is not None and loc is not None:
                    entry["quote_verified"] = True
                    entry["quote"] = loc.quote
                    entry["source_url"] = str(matched_src["url"])
                    entry["locator"] = _format_locator(loc)
                    feedback_parts.append(f"quote verified (sourced at {entry['locator']})")
                else:
                    feedback_parts.append(
                        "quote NOT found verbatim in stored sources (would become assumed); "
                        "copy an exact contiguous line/cell from fetch_url or read_source_lines "
                        "(including JSON keys or table '|' separators, no '...', "
                        "no line-number prefixes) and re-propose"
                    )
            elif not quote and "calculation" not in entry:
                feedback_parts.append("no verbatim quote supplied (will be marked assumed)")

            ctx.deps.proposed_claims.append(entry)
            return "Claim recorded: " + ("; ".join(feedback_parts) or "ok") + "."
