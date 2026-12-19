"""Code-enforced claim verification: sourced, assumed, disputed, measured, or derived."""

from __future__ import annotations

import json
import math
import re
import uuid
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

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


_IGNORE_MODEL_TAGS = frozenset(
    {
        "fp4",
        "fp8",
        "fp16",
        "fp32",
        "bf16",
        "bfloat16",
        "int4",
        "int8",
        "int16",
        "int32",
        "int64",
        "uint8",
        "uint16",
        "uint32",
        "uint64",
        "float16",
        "float32",
        "float64",
        "w8a8",
        "w4a16",
        "nvfp4",
        "e4m3",
        "e8m0",
        "utf8",
        "utf-8",
        "utf16",
        "utf-16",
        "utf32",
        "utf-32",
        "sha256",
        "sha-256",
        "http1",
        "http-1",
        "http2",
        "http-2",
        "1d",
        "2d",
        "3d",
        "4d",
        "o1",
        "h800",
        "h100",
        "a100",
        "b200",
        "gb200",
        "l40s",
        "16bit",
        "32bit",
        "8bit",
        "4bit",
    }
)
_STRUCTURAL_PREFIX_RE = re.compile(
    r"^(?:layer|layers|step|steps|round|rounds|table|fig|figure|eq|equation|"
    r"section|part|phase|chapter|appendix|tier|stage|block|blocks)\b",
    re.I,
)
_DEMO_FILE_RE = re.compile(r"\b(?:demo|toy|mock|example|prototype|sample)\b", re.I)
_MODEL_TAG_TOKEN_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9]*(?:[._-][A-Za-z0-9]+)*)\b")
_SPACED_MODEL_VER_RE = re.compile(r"\b([A-Z][A-Za-z]{2,})\s+(v?\d+(?:\.\d+)?[A-Za-z]?)\b")
_GENERIC_FILENAMES = frozenset(
    {
        "config.json",
        "configuration.json",
        "generation_config.json",
        "tokenizer_config.json",
        "model.safetensors.index.json",
        "readme.md",
        "readme",
        "model.py",
        "modeling.py",
        "configuration.py",
        "config.py",
        "index.html",
        "main.py",
    }
)


def _extract_model_tags_from_text(raw: str) -> list[str]:
    """Extract model/version identifiers (e.g. 'Qwen3.8-Flash-Next', 'Gemma 3n', 'v4.1')."""
    if not raw:
        return []
    cleaned = re.sub(r"^#+\s*", "", raw.strip())
    # Drop leading section numbers such as '2.4.2 ' or '1. '.
    cleaned = re.sub(r"^(?:§\s*)?\d+(?:\.\d+)*\.?\s+", "", cleaned).strip()
    if not cleaned or cleaned.lower() == "json":
        return []

    tags: list[str] = []
    seen: set[str] = set()

    def _add(tag: str) -> None:
        t = tag.strip(".,;:!?\"'()[]{}")
        low = t.casefold()
        if not t or low in seen or low in _IGNORE_MODEL_TAGS:
            return
        if _STRUCTURAL_PREFIX_RE.match(t):
            return
        # Ignore bare parameter sizes (e.g., 20B, 35B, 128k) or pure years/hex.
        if re.fullmatch(r"\d+(?:\.\d+)?[kKmMbBtT]?", t):
            return
        seen.add(low)
        tags.append(t)

    for m in _SPACED_MODEL_VER_RE.finditer(cleaned):
        word, ver = m.group(1), m.group(2)
        if _STRUCTURAL_PREFIX_RE.match(word):
            continue
        _add(f"{word} {ver}")

    for m in _MODEL_TAG_TOKEN_RE.finditer(cleaned):
        tok = m.group(1)
        if any(ch.isdigit() for ch in tok) and any(ch.isalpha() for ch in tok):
            # Ignore things like "2601.07372v2" arXiv IDs or "UTF-8"/"sha-256".
            norm_tok = re.sub(r"[-_]", "", tok.lower())
            if (
                re.fullmatch(r"\d{4}\.\d+(?:v\d+)?", tok, re.I)
                or tok.lower() in _IGNORE_MODEL_TAGS
                or norm_tok in _IGNORE_MODEL_TAGS
            ):
                continue
            _add(tok)
    return tags


def _extract_source_identity_tags(
    heading: str | None, source_url: str | None
) -> tuple[list[str], bool]:
    """Return (model_or_version_tags, is_demo_file) from *heading* and *source_url*."""
    tags: list[str] = []
    is_demo = False
    heading_tags = _extract_model_tags_from_text(heading) if heading else []
    tags.extend(heading_tags)
    if heading and _DEMO_FILE_RE.search(heading.replace("_", " ").replace("-", " ")):
        is_demo = True

    if source_url:
        parts = urlsplit(source_url)
        segments = [seg for seg in parts.path.split("/") if seg]
        if segments:
            filename = segments[-1]
            fname_low = filename.lower()
            if _DEMO_FILE_RE.search(fname_low.replace("_", " ").replace("-", " ")):
                is_demo = True
            is_repo_root = len(segments) <= 2 and any(
                h in parts.netloc.lower() for h in ("github.com", "huggingface.co")
            )
            if not is_repo_root and fname_low not in _GENERIC_FILENAMES:
                stem = re.sub(r"\.[A-Za-z0-9]+$", "", filename)
                tags.extend(_extract_model_tags_from_text(stem))
            # Check enclosing model directory in code repos (e.g. models/qwen4_moe/modeling.py).
            if len(segments) >= 4:
                parent_dir = segments[-2]
                if parent_dir.lower() not in ("main", "master", "raw", "blob", "tree", "src"):
                    tags.extend(_extract_model_tags_from_text(parent_dir))
            # When heading names no model/version, check repo name (e.g. org/model).
            if not heading_tags and len(segments) >= 2:
                if "huggingface.co" in parts.netloc.lower() and segments[0] not in (
                    "api",
                    "datasets",
                    "spaces",
                    "papers",
                    "docs",
                ):
                    tags.extend(_extract_model_tags_from_text(segments[1]))
                elif is_repo_root and "github.com" in parts.netloc.lower():
                    tags.extend(_extract_model_tags_from_text(segments[1]))

    deduped: list[str] = []
    seen: set[str] = set()
    for t in tags:
        k = t.casefold()
        if k not in seen:
            seen.add(k)
            deduped.append(t)
    return deduped, is_demo


def _split_family_and_version(tag: str) -> tuple[str | None, str | None]:
    """Extract (alpha_family, numeric_version) from a model/version tag when present."""
    norm = re.sub(r"^(?:modeling|configuration|config|test|run|eval)[_-]+", "", tag, flags=re.I)
    m = re.match(r"([A-Za-z]+)[._\s-]*v?(\d+(?:\.\d+)?[A-Za-z]?)", norm, re.I)
    if not m:
        return None, None
    return m.group(1).lower(), m.group(2).lower()


def _claim_acknowledges_tag(claim_text: str, tag: str) -> bool:
    """True when *claim_text* explicitly names *tag* or matches its family+version."""
    claim_low = claim_text.casefold()
    claim_norm = re.sub(r"[_-]+", " ", claim_low)
    tag_norm = re.sub(r"[_-]+", " ", tag.casefold()).strip()
    if tag.casefold() in claim_low or tag_norm in claim_norm:
        return True

    fam, ver = _split_family_and_version(tag)
    if fam and ver:
        # Check if the claim mentions this family with a *different* version or omits the version.
        if re.search(rf"\b{re.escape(fam)}[\s_-]*v?{re.escape(ver)}\b", claim_norm):
            return True
        # e.g. 'DeepSeek's ... V4 family' matches 'deepseek_v4'
        if fam in claim_norm and re.search(rf"\bv?{re.escape(ver)}\b", claim_norm):
            return True
        # Allow a more specific point release in the claim (e.g. V4.1) to cite its family's
        # shared V4 modeling file (deepseek_v4 -> major '4' matches '4.1'), provided the claim
        # does not mis-credit a different major version or a different specific model variant.
        major = ver.split(".")[0].rstrip("abcdefghijklmnopqrstuvwxyz")
        if major and fam in claim_norm:
            if "." not in ver and re.search(rf"\bv?{re.escape(major)}\.\d+", claim_norm):
                return True
        return False

    # Tag without clear family+version (e.g. 'v1'): require it in claim_norm if alphanumeric.
    return bool(re.search(rf"\b{re.escape(tag_norm)}\b", claim_norm))


def check_claim_source_model_match(
    claim_text: str,
    heading: str | None,
    source_url: str | None,
) -> tuple[bool, str | None]:
    """Verify that model/version in *heading* or file name is acknowledged in *claim_text*."""
    tags, is_demo = _extract_source_identity_tags(heading, source_url)
    claim_low = claim_text.casefold()
    if is_demo and not any(
        tok in claim_low
        for tok in ("demo", "demonstration", "example", "prototype", "toy", "mock", "sample")
    ):
        # Allow if the exact filename/tag is named verbatim.
        if not any(t.casefold() in claim_low for t in tags):
            return False, "source is a demonstration/example file, not described as such in claim"

    if not tags:
        return True, None

    # Prefer checking heading tags first, then file/path tags.
    for tag in tags:
        if not _claim_acknowledges_tag(claim_text, tag):
            return (
                False,
                f"source heading/file names '{tag}', which is not credited in claim "
                f"(state 'described for {tag}' or cite a source for the claimed model)",
            )
    return True, None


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
                    matched_model, mismatch_reason = check_claim_source_model_match(
                        claim_text, loc.heading, str(cand.get("url") or "")
                    )
                    if matched_model:
                        source_id = cand["id"]
                        quote = loc.quote
                        quote_verified = True
                        locator = _format_locator(loc)
                        if not prop.scope_dispute:
                            status = "sourced"
                            sourced_pool.append(
                                {
                                    "id": str(claim_id),
                                    "text": claim_text,
                                    "quote": quote,
                                    "source_title": cand.get("title"),
                                    "source_url": cand.get("url"),
                                }
                            )
                    else:
                        source_id = cand["id"]
                        quote = loc.quote
                        quote_verified = False
                        locator = f"model_mismatch ({mismatch_reason}): {_format_locator(loc)}"[
                            :500
                        ]
                    break

        if prop.scope_dispute:
            # The support check found the claim's subject, unit or scope does
            # not match what the cited source covers: disputed, never sourced,
            # with the reason recorded. The quote stays on the claim so the
            # repair can see what the source actually says.
            status = "disputed"
            reason = f"scope_dispute ({prop.scope_dispute})"[:460]
            locator = f"{reason} | quote at {locator}"[:500] if locator else reason

        prepared[idx] = {
            "cid": claim_id,
            "sid": source_id,
            "ctext": claim_text,
            "cstatus": status,
            "cquote": quote,
            "cqv": quote_verified,
            "cloc": locator,
            "csubject": prop.subject,
            "cunit": prop.unit,
            "calc": None,
            "evidence": [e.model_dump() for e in prop.evidence],
            "support_note": prop.support_note,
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

        if prop.scope_dispute:
            status = "disputed"
            reason = f"scope_dispute ({prop.scope_dispute})"[:460]
            locator = f"{reason} | {locator}"[:500] if locator else reason

        prepared[idx] = {
            "cid": claim_id,
            "sid": None,
            "ctext": claim_text,
            "cstatus": status,
            "cquote": None,
            "cqv": False,
            "cloc": locator,
            "csubject": prop.subject,
            "cunit": prop.unit,
            "calc": calc_payload,
            "evidence": [e.model_dump() for e in prop.evidence],
            "support_note": prop.support_note,
        }

    base_now = utcnow()
    verified_rows: list[dict[str, Any]] = []
    for idx, item in enumerate(prepared):
        assert item is not None
        claim_ts = base_now + timedelta(microseconds=idx * 1000)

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
            csubject: str = item["csubject"],
            cunit: str = item["cunit"],
            ccalc: dict[str, Any] | None = item["calc"],
            cev: list[dict[str, Any]] = item["evidence"] or [],
            cnote: str = item["support_note"] or "",
            cts: Any = claim_ts,
        ) -> dict[str, Any]:
            conn.execute(
                text(
                    """
                    INSERT INTO claim (
                        id, project_id, source_id, text, status, quote,
                        quote_verified, locator, subject, unit, created_at
                    )
                    VALUES (
                        :id, :pid, :sid, :text, :status, :quote,
                        :qv, :loc, :subject, :unit, :now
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
                    "subject": csubject or None,
                    "unit": cunit or None,
                    "now": cts,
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
                "subject": csubject,
                "unit": cunit,
            }
            if ccalc is not None:
                out_row["calculation"] = ccalc
            if cev:
                out_row["evidence"] = cev
            if cnote:
                out_row["support_note"] = cnote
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
