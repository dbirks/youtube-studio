"""Code-enforced claim verification: sourced, assumed, disputed, measured, or derived."""

from __future__ import annotations

import json
import math
import re
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from studio.director.db import det_uuid, get_sync_engine, run_idempotent_effect, utcnow
from studio.director.db_ops import save_artifact
from studio.director.policy import _extract_numbers, plain_style, verify_calculation
from studio.director.schemas import CalculationSpec, ClaimProposal
from studio.research.quotes import QuoteLocator, find_quote

_LINE_PREFIX_RE = re.compile(r"^\s*\d+\s*\|\s?")


def _strip_line_prefixes(quote: str) -> str:
    lines = [ln for ln in quote.splitlines() if ln.strip()]
    if lines and all(_LINE_PREFIX_RE.match(ln) for ln in lines):
        return "\n".join(_LINE_PREFIX_RE.sub("", ln, count=1) for ln in lines)
    return quote


def _find_best_line(content_text: str, needle: str) -> int:
    tokens = [t for t in re.findall(r"[A-Za-z0-9_.-]{3,}", needle)]
    if tokens:
        key = tokens[0]
        for idx, line in enumerate(content_text.splitlines(), start=1):
            if key in line:
                return idx
    return 1


def verify_quote_against_source(content_text: str, quote: str) -> QuoteLocator | None:
    """Verify *quote* against *content_text*, supporting prose, tables, and JSON configs."""
    if not content_text or not quote or not quote.strip():
        return None
    loc = find_quote(content_text, quote)
    if loc is not None:
        return loc
    cleaned = _strip_line_prefixes(quote)
    if cleaned != quote:
        loc = find_quote(content_text, cleaned)
        if loc is not None:
            return loc
    if content_text.lstrip().startswith(("{", "[")):
        try:
            parsed = json.loads(content_text)
        except ValueError:
            return None
        for dumped in (json.dumps(parsed), json.dumps(parsed, separators=(",", ":"))):
            jloc = find_quote(dumped, cleaned)
            if jloc is not None:
                return QuoteLocator(
                    quote=jloc.quote,
                    line=_find_best_line(content_text, cleaned),
                    heading="json",
                    page=None,
                    negation_before=jloc.negation_before,
                )
    return None


def verify_quote_in_sources(
    database_url: str,
    project_id: uuid.UUID,
    source_url: str | None,
    quote: str,
) -> tuple[dict[str, Any] | None, QuoteLocator | None]:
    """Check *quote* against stored sources for *project_id* (checking *source_url* first)."""
    sources = _load_project_sources(database_url, project_id)
    src1 = _match_source(sources, source_url)
    candidates = [src1] if src1 is not None else sources
    for cand in candidates:
        if cand is None:
            continue
        loc = verify_quote_against_source(str(cand["content_text"] or ""), quote)
        if loc is not None and not loc.negation_before:
            return cand, loc
    return None, None


def _load_existing_sourced_claims(database_url: str, project_id: uuid.UUID) -> list[dict[str, Any]]:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rows = (
            conn.execute(
                text(
                    """
                    SELECT c.id, c.text, c.quote, s.title AS source_title, s.url AS source_url
                    FROM claim c
                    LEFT JOIN source s ON s.id = c.source_id
                    WHERE c.project_id = :pid AND c.status = 'sourced'
                    ORDER BY c.created_at ASC
                    """
                ),
                {"pid": project_id},
            )
            .mappings()
            .all()
        )
    return [dict(r) for r in rows]


def _claim_search_blob(claim: dict[str, Any]) -> str:
    return " ".join(
        str(claim.get(k) or "") for k in ("id", "text", "quote", "source_title", "source_url")
    )


def _ref_matches_claim(ref: str, claim: dict[str, Any]) -> bool:
    needle = ref.strip().casefold()
    if not needle:
        return False
    blob = _claim_search_blob(claim).casefold()
    if needle in blob:
        return True
    tokens = [t for t in re.findall(r"[a-z0-9_.+-]{2,}", needle) if len(t) >= 2]
    if not tokens:
        return False
    blob_tokens = set(re.findall(r"[a-z0-9_.+-]+", blob))
    return all(tok in blob or tok in blob_tokens for tok in tokens)


def _input_numbers_in_sourced_claims(
    calc: CalculationSpec, sourced_claims: list[dict[str, Any]]
) -> bool:
    """True iff calc names >=1 sourced claim and every input number appears in those claims."""
    refs = [r.strip() for r in calc.derived_from if r and r.strip()]
    if not refs or not calc.inputs or not sourced_claims:
        return False
    matched_claims: list[dict[str, Any]] = []
    for ref in refs:
        hits = [c for c in sourced_claims if _ref_matches_claim(ref, c)]
        if not hits:
            return False
        matched_claims.extend(hits)
    evidence_text = " ".join(
        f"{c.get('text') or ''} {c.get('quote') or ''}" for c in matched_claims
    )
    extracted = _extract_numbers(evidence_text)
    raw_strs = {raw.replace(",", "").casefold().rstrip("%×x") for raw, _ in extracted}
    vals = [val for _, val in extracted]
    for input_val in calc.inputs.values():
        fval = float(input_val)
        str_val = f"{int(fval)}" if fval.is_integer() else str(fval)
        if str_val.casefold() in raw_strs:
            continue
        if any(math.isclose(fval, ev, rel_tol=1e-4, abs_tol=1e-6) for ev in vals):
            continue
        return False
    return True


def _format_locator(loc: QuoteLocator) -> str:
    parts = [f"line {loc.line}"]
    if loc.page is not None:
        parts.append(f"page {loc.page}")
    if loc.heading:
        parts.append(loc.heading)
    return ", ".join(parts)[:500]


def _load_project_sources(database_url: str, project_id: uuid.UUID) -> list[dict[str, Any]]:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rows = (
            conn.execute(
                text(
                    """
                    SELECT id, title, url, content_text, retrieved_at
                    FROM source
                    WHERE project_id = :pid
                    ORDER BY created_at ASC
                    """
                ),
                {"pid": project_id},
            )
            .mappings()
            .all()
        )
    return [dict(r) for r in rows]


def _match_source(sources: list[dict[str, Any]], url_or_id: str | None) -> dict[str, Any] | None:
    if not url_or_id:
        return None
    target = url_or_id.strip().rstrip("/")
    for src in sources:
        if str(src["id"]) == target or str(src["url"]).strip().rstrip("/") == target:
            return src
    return None


def verify_and_store_claims(
    database_url: str,
    *,
    run_id: uuid.UUID,
    project_id: uuid.UUID,
    proposals: list[ClaimProposal],
) -> list[dict[str, Any]]:
    """Verify every claim by code against stored Sources and arithmetic, then store Claim rows."""
    sources = _load_project_sources(database_url, project_id)
    existing_sourced = _load_existing_sourced_claims(database_url, project_id)
    prepared: list[dict[str, Any] | None] = [None] * len(proposals)
    sourced_pool: list[dict[str, Any]] = list(existing_sourced)

    # Pass 1: verify quoted and disputed claims so derived calculations can reference them
    # regardless of order in *proposals*.
    for idx, prop in enumerate(proposals):
        if prop.calculation is not None and prop.disputed_by is None:
            continue
        claim_id = det_uuid(f"claim:{run_id}:{idx}")
        claim_text = plain_style(prop.text)
        status = "assumed"
        source_id: uuid.UUID | None = None
        quote: str | None = None
        quote_verified = False
        locator: str | None = None

        src1 = _match_source(sources, prop.source_url)
        if prop.disputed_by is not None and prop.quote:
            src2 = _match_source(sources, prop.disputed_by.source_url)
            loc1 = verify_quote_against_source(src1["content_text"], prop.quote) if src1 else None
            loc2 = (
                verify_quote_against_source(src2["content_text"], prop.disputed_by.quote)
                if src2
                else None
            )
            if (
                loc1 is not None
                and loc2 is not None
                and not loc1.negation_before
                and not loc2.negation_before
            ):
                status = "disputed"
                source_id = src1["id"] if src1 else None
                quote = f'"{loc1.quote}" vs "{loc2.quote}"'
                quote_verified = True
                locator = f"{_format_locator(loc1)} vs {_format_locator(loc2)}"[:500]
        elif prop.quote:
            # Check the named source first; if omitted, scan all fetched sources for this project.
            candidates = [src1] if src1 is not None else sources
            for cand in candidates:
                if cand is None:
                    continue
                loc = verify_quote_against_source(cand["content_text"], prop.quote)
                if loc is not None and not loc.negation_before:
                    status = "sourced"
                    source_id = cand["id"]
                    quote = loc.quote
                    quote_verified = True
                    locator = _format_locator(loc)
                    sourced_pool.append(
                        {
                            "id": str(claim_id),
                            "text": claim_text,
                            "quote": quote,
                            "source_title": cand.get("title"),
                            "source_url": cand.get("url"),
                        }
                    )
                    break

        prepared[idx] = {
            "cid": claim_id,
            "sid": source_id,
            "ctext": claim_text,
            "cstatus": status,
            "cquote": quote,
            "cqv": quote_verified,
            "cloc": locator,
            "calc": None,
        }

    # Pass 2: verify calculation claims against arithmetic and named sourced claims.
    for idx, prop in enumerate(proposals):
        if prepared[idx] is not None:
            continue
        claim_id = det_uuid(f"claim:{run_id}:{idx}")
        claim_text = plain_style(prop.text)
        status = "assumed"
        locator = None
        calc_payload: dict[str, Any] | None = None

        if prop.calculation is not None:
            ok, actual = verify_calculation(prop.calculation)
            if ok and actual is not None:
                calc_id = det_uuid(f"calc:{run_id}:{idx}")
                calc_payload = {
                    "expression": prop.calculation.expression,
                    "inputs": prop.calculation.inputs,
                    "result": actual,
                    "unit": prop.calculation.unit,
                    "derived_from": prop.calculation.derived_from,
                    "claim": claim_text,
                }
                save_artifact(
                    database_url,
                    effect_key=f"calc:{run_id}:{idx}",
                    artifact_id=calc_id,
                    project_id=project_id,
                    run_id=run_id,
                    task_id=None,
                    kind="calculation",
                    title=f"Calculation: {claim_text[:80]}",
                    content=calc_payload,
                    search_text=f"{claim_text} {prop.calculation.expression} {actual}",
                )
                locator = f"calculation:{calc_id}"
                if _input_numbers_in_sourced_claims(prop.calculation, sourced_pool):
                    status = "derived"

        prepared[idx] = {
            "cid": claim_id,
            "sid": None,
            "ctext": claim_text,
            "cstatus": status,
            "cquote": None,
            "cqv": False,
            "cloc": locator,
            "calc": calc_payload,
        }

    verified_rows: list[dict[str, Any]] = []
    for idx, item in enumerate(prepared):
        assert item is not None

        def _insert_claim(
            conn: Connection,
            *,
            cid: uuid.UUID = item["cid"],
            pid: uuid.UUID = project_id,
            sid: uuid.UUID | None = item["sid"],
            ctext: str = item["ctext"],
            cstatus: str = item["cstatus"],
            cquote: str | None = item["cquote"],
            cqv: bool = item["cqv"],
            cloc: str | None = item["cloc"],
            ccalc: dict[str, Any] | None = item["calc"],
        ) -> dict[str, Any]:
            conn.execute(
                text(
                    """
                    INSERT INTO claim (
                        id, project_id, source_id, text, status, quote,
                        quote_verified, locator, created_at
                    )
                    VALUES (
                        :id, :pid, :sid, :text, :status, :quote,
                        :qv, :loc, :now
                    )
                    ON CONFLICT (id) DO NOTHING
                    """
                ),
                {
                    "id": cid,
                    "pid": pid,
                    "sid": sid,
                    "text": ctext,
                    "status": cstatus,
                    "quote": cquote,
                    "qv": cqv,
                    "loc": cloc,
                    "now": utcnow(),
                },
            )
            out_row: dict[str, Any] = {
                "id": str(cid),
                "text": ctext,
                "status": cstatus,
                "quote": cquote,
                "quote_verified": cqv,
                "locator": cloc,
                "source_id": str(sid) if sid else None,
            }
            if ccalc is not None:
                out_row["calculation"] = ccalc
            return out_row

        stored = run_idempotent_effect(database_url, f"claim:{run_id}:{idx}", _insert_claim)
        verified_rows.append(stored)

    ledger_id = det_uuid(f"claim_ledger:{run_id}")
    save_artifact(
        database_url,
        effect_key=f"claim_ledger:{run_id}",
        artifact_id=ledger_id,
        project_id=project_id,
        run_id=run_id,
        task_id=None,
        kind="claim_ledger",
        title="Claim ledger",
        content={"claims": verified_rows},
        search_text=json.dumps(verified_rows),
    )
    return verified_rows
