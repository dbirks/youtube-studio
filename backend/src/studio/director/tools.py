"""Capability-gated tools for child task agents."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic_ai import Agent, RunContext
from pydantic_ai.tools import ToolDefinition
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
    task_id: uuid.UUID | None
    capabilities: frozenset[str]
    task_title: str
    task_goal: str = ""
    last_search_query: str = ""
    request_limit: int = 14
    read_only_sources: bool = False
    note_nudges: int = 0
    final_status: str = "done"
    final_reason: str | None = None
    notes: list[dict[str, Any]] = field(default_factory=list)
    proposed_claims: list[dict[str, Any]] = field(default_factory=list)
    fetched_sources: list[dict[str, Any]] = field(default_factory=list)
    fetched_source_texts: dict[str, str] = field(default_factory=dict)
    search_providers: Sequence[SearchProvider] | None = None
    fetch_resolver: Resolver | None = None
    fetch_transport: Any | None = None


def _ensure_not_cancelled(deps: ChildToolDeps) -> None:
    if deps.task_id is None:
        return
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


_EXCERPT_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "what",
        "why",
        "how",
        "when",
        "where",
        "which",
        "does",
        "have",
        "will",
        "would",
        "could",
        "into",
        "about",
        "they",
        "their",
        "same",
        "both",
        "already",
        "really",
        "actually",
        "short",
        "video",
        "not",
        "are",
        "was",
        "were",
    }
)


def _query_tokens(query: str) -> list[str]:
    raw = [t.strip(".,;:!?\"'()[]{}").casefold() for t in query.split()]
    tokens = [t for t in raw if len(t) >= 2 and t not in _EXCERPT_STOPWORDS]
    return list(dict.fromkeys(tokens))


def _excerpt_matching_lines(
    full_text: str, query: str, max_chars: int = 4500, *, include_line_numbers: bool = True
) -> str:
    lines = full_text.splitlines()
    tokens = _query_tokens(query)
    if not tokens:
        raw = "\n".join(lines[:100])
        return (numbered_lines(raw) if include_line_numbers else raw)[:max_chars]

    scored: list[tuple[int, int]] = []
    for idx, line in enumerate(lines):
        low = line.casefold()
        hits = sum(1 for tok in tokens if tok in low)
        if hits:
            scored.append((hits, idx))
    if not scored:
        raw = "\n".join(lines[:80])
        return (numbered_lines(raw) if include_line_numbers else raw)[:max_chars]

    # Prefer lines matching more query terms, then earlier occurrences.
    scored.sort(key=lambda item: (-item[0], item[1]))
    chosen: set[int] = set()
    for _, idx in scored[:22]:
        for k in range(max(0, idx - 2), min(len(lines), idx + 4)):
            chosen.add(k)
    if include_line_numbers:
        snippets = [f"{i + 1:5d} | {lines[i]}" for i in sorted(chosen)]
    else:
        snippets = [lines[i] for i in sorted(chosen)]
    out = "\n".join(snippets)
    return out[:max_chars]


def _budget_remaining(ctx: RunContext[ChildToolDeps]) -> int | None:
    if ctx.deps.request_limit <= 0:
        return None
    used = int(getattr(getattr(ctx, "usage", None), "requests", 0) or 0)
    return max(0, ctx.deps.request_limit - used)


def _budget_notice(ctx: RunContext[ChildToolDeps]) -> str:
    rem = _budget_remaining(ctx)
    if rem is not None and rem <= 3:
        return (
            f"\n[BUDGET NOTICE: {rem} steps left. Stop opening new pages; call save_note and "
            "propose_claim now with the verbatim quotes you already read, then summarize.]"
        )
    return ""


def _record_hint(ctx: RunContext[ChildToolDeps], source_url: str) -> str:
    parts: list[str] = []
    can_note = "note.write" in ctx.deps.capabilities
    can_claim = "claim.write" in ctx.deps.capabilities
    if can_note or can_claim:
        actions: list[str] = []
        if can_note:
            actions.append("save_note(title=..., summary=..., findings=[...])")
        if can_claim:
            actions.append(
                f"propose_claim(text=..., source_url={source_url!r}, quote=<exact line/phrase>)"
            )
        parts.append(
            "If this page answers part of the goal, record it now before reading more: call "
            + " and/or ".join(actions)
            + "."
        )
    if can_note and len(ctx.deps.fetched_sources) >= 2 and not ctx.deps.notes:
        parts.append(
            f"You have fetched {len(ctx.deps.fetched_sources)} pages and saved 0 notes—save a "
            "note with key quotes now."
        )
    notice = _budget_notice(ctx)
    return ("\n" + " ".join(parts) if parts else "") + notice


def _allow_new_reading(
    ctx: RunContext[ChildToolDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    if ctx.deps.read_only_sources:
        return None
    rem = _budget_remaining(ctx)
    if rem is not None and rem <= 3:
        return None
    return tool_def


def _allow_web_search(
    ctx: RunContext[ChildToolDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    return _allow_new_reading(ctx, tool_def)


def _format_hf_models_listing(payload: str) -> str:
    try:
        items = json.loads(payload)
    except ValueError:
        return ""
    if not isinstance(items, list):
        return ""
    lines: list[str] = []
    for item in items[:15]:
        if not isinstance(item, dict):
            continue
        mid = item.get("id") or item.get("modelId") or ""
        if not mid:
            continue
        created = str(item.get("createdAt") or "")[:10]
        modified = str(item.get("lastModified") or "")[:10]
        dl = item.get("downloads", 0)
        likes = item.get("likes", 0)
        lines.append(
            f"- {mid} | created={created or '?'} | modified={modified or '?'} | "
            f"downloads={dl} likes={likes} | URL: https://huggingface.co/{mid}"
        )
    return "\n".join(lines)


def register_granted_tools(agent: Agent[ChildToolDeps, str], capabilities: frozenset[str]) -> None:
    """Register ONLY the tools explicitly granted in *capabilities*."""

    if "web.search" in capabilities:

        @agent.tool(prepare=_allow_web_search)
        async def search_web(ctx: RunContext[ChildToolDeps], query: str) -> str:
            """Search papers, repos, HF, and web using 2-5 focused keywords (no 'site:')."""
            if "web.search" not in ctx.deps.capabilities:
                raise PermissionError("web.search capability not granted")
            await _ensure_not_cancelled_async(ctx.deps)
            ctx.deps.last_search_query = query
            if ctx.deps.task_id is not None:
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
            return wrapped + _budget_notice(ctx)

        @agent.tool(prepare=_allow_web_search)
        async def list_recent_models(ctx: RunContext[ChildToolDeps], maker_or_query: str) -> str:
            """List recent Hugging Face model releases with dates sorted newest-first."""
            if "web.search" not in ctx.deps.capabilities:
                raise PermissionError("web.search capability not granted")
            await _ensure_not_cancelled_async(ctx.deps)
            term = maker_or_query.strip().split()[0] if maker_or_query.strip() else ""
            if not term:
                return "Provide a maker or model family name (e.g., 'Qwen' or 'DeepSeek')."
            queries = [
                {"author": term, "sort": "lastModified", "direction": "-1", "limit": "12"},
                {"search": term, "sort": "lastModified", "direction": "-1", "limit": "12"},
            ]
            chunks: list[str] = []
            client_kwargs: dict[str, Any] = {
                "timeout": 12.0,
                "headers": {"User-Agent": "studio-research/0.1"},
            }
            if ctx.deps.fetch_transport is not None:
                client_kwargs["transport"] = ctx.deps.fetch_transport
            async with httpx.AsyncClient(**client_kwargs) as client:
                for params in queries:
                    try:
                        resp = await client.get("https://huggingface.co/api/models", params=params)
                        if resp.status_code == 200:
                            formatted = _format_hf_models_listing(resp.text)
                            if formatted:
                                label = (
                                    f"author={params['author']}"
                                    if "author" in params
                                    else f"search={params['search']}"
                                )
                                chunks.append(f"[{label}]\n{formatted}")
                    except (httpx.HTTPError, ValueError):
                        continue
            body = "\n\n".join(chunks) if chunks else "No dated model listing returned."
            wrapped, _ = wrap_untrusted(body, source="https://huggingface.co/api/models")
            return wrapped + _budget_notice(ctx)

    if "web.fetch" in capabilities:

        @agent.tool(prepare=_allow_new_reading)
        async def fetch_url(ctx: RunContext[ChildToolDeps], url: str, query: str = "") -> str:
            """Fetch a web page or paper and return relevant parts around *query* or task goal."""
            if "web.fetch" not in ctx.deps.capabilities:
                raise PermissionError("web.fetch capability not granted")
            await _ensure_not_cancelled_async(ctx.deps)
            host = urlsplit(url).netloc or url[:60]
            if ctx.deps.task_id is not None:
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
            ctx.deps.fetched_source_texts[fetched.final_url] = fetched.text
            all_lines = fetched.text.splitlines()
            total_lines = len(all_lines)
            if len(fetched.text) <= 4500:
                shown = numbered_lines(fetched.text)
                scope_note = (
                    f"Saved source ({len(fetched.text)} chars, {total_lines} lines, full shown)."
                )
            else:
                search_q = (
                    query.strip()
                    or ctx.deps.last_search_query
                    or ctx.deps.task_goal
                    or ctx.deps.task_title
                )
                head = numbered_lines("\n".join(all_lines[:10]))[:700]
                matched = _excerpt_matching_lines(
                    fetched.text, search_q, max_chars=3800, include_line_numbers=True
                )
                shown = f"{head}\n...\n{matched}" if matched else head
                scope_note = (
                    f"Saved source ({len(fetched.text)} chars, {total_lines} lines). "
                    f"Showing parts matching {search_q[:80]!r}. "
                    f"Use read_source_lines(source_url={fetched.final_url!r}, "
                    "query=..., start_line=..., num_lines=120) to read further."
                )
            wrapped, _ = wrap_untrusted(shown, source=fetched.final_url)
            return f"{scope_note}\n{wrapped}{_record_hint(ctx, fetched.final_url)}"

        @agent.tool
        async def read_source_lines(
            ctx: RunContext[ChildToolDeps],
            source_url: str,
            query: str = "",
            start_line: int | None = None,
            num_lines: int = 120,
        ) -> str:
            """Read exact lines from a fetched source (by *query* or *start_line* window)."""
            if "web.fetch" not in ctx.deps.capabilities:
                raise PermissionError("web.fetch capability not granted")
            await _ensure_not_cancelled_async(ctx.deps)

            def _load_src():
                if ctx.deps.project_id is None:
                    target = source_url.strip().rstrip("/")
                    for u, txt in ctx.deps.fetched_source_texts.items():
                        if u.rstrip("/") == target or (target and target in u):
                            return {"url": u, "content_text": txt}
                    return None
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
            full_text = str(row["content_text"])
            actual_url = str(row["url"])
            lines = full_text.splitlines()
            total_lines = len(lines)
            if start_line is not None:
                s_idx = max(0, int(start_line) - 1)
                count = max(10, min(int(num_lines), 180))
                e_idx = min(total_lines, s_idx + count)
                excerpt = "\n".join(f"{i + 1:5d} | {lines[i]}" for i in range(s_idx, e_idx))[:4800]
                more = f" Next: start_line={e_idx + 1}." if e_idx < total_lines else " (end)"
                hdr = f"Lines {s_idx + 1}-{e_idx} of {total_lines}.{more}"
            elif query.strip():
                excerpt = _excerpt_matching_lines(full_text, query, max_chars=4500)
                hdr = (
                    f"Matching lines (total {total_lines} lines). "
                    "Use start_line=... to read further."
                )
            else:
                e_idx = min(total_lines, max(10, min(int(num_lines), 120)))
                excerpt = "\n".join(f"{i + 1:5d} | {lines[i]}" for i in range(0, e_idx))[:4800]
                more = f" Next: start_line={e_idx + 1}." if e_idx < total_lines else ""
                hdr = f"Lines 1-{e_idx} of {total_lines}.{more}"
            wrapped, _ = wrap_untrusted(excerpt, source=actual_url)
            return f"{hdr}\n{wrapped}{_record_hint(ctx, actual_url)}"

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
            if ctx.deps.task_id is not None:
                await asyncio.to_thread(
                    update_task_progress,
                    ctx.deps.database_url,
                    task_id=ctx.deps.task_id,
                    progress=0.85,
                    detail="Writing research notes",
                )
            scope_id = ctx.deps.task_id or ctx.deps.run_id
            art_id = det_uuid(f"task-partial-note:{scope_id}:{note_idx}")
            await asyncio.to_thread(
                save_artifact,
                ctx.deps.database_url,
                effect_key=f"task-partial-note:{scope_id}:{note_idx}",
                artifact_id=art_id,
                project_id=ctx.deps.project_id,
                run_id=ctx.deps.run_id,
                task_id=ctx.deps.task_id,
                kind="task_note",
                title=note_obj["title"] or ctx.deps.task_title,
                content=note_obj,
                search_text=f"{note_obj['title']} {note_obj['summary']} {' '.join(findings)}",
            )
            return f"Saved note: {note_obj['title']}{_budget_notice(ctx)}"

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
            msg = "Claim recorded: " + ("; ".join(feedback_parts) or "ok") + "."
            return msg + _budget_notice(ctx)
