"""Claim support check: does the cited passage actually SHOW the claim?

A quote standing in the source only says the quote is there, not that it
shows the claim. This module runs BEFORE the explanation and the treatments
are written: every sourced claim gets one small support call (statement,
the cited source's url/title/model, and the passage around its quote),
which reports the parts the passage does not show and the statement reduced
to what it does show. It is also asked about scope: does the statement's
subject, unit and scope match what the cited source covers? A mismatch makes
the claim disputed, never sourced, with the reason. Missing parts are hunted
once in the stored sources with ranked excerpts; a claim may then carry
several quotes (evidence), one for each side of a comparison. What is still
not shown reduces the claim to its proven part, or demotes it to assumed
with a reason. Claims are never dropped silently; every change is logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

from dbos import DBOS
from pydantic import BaseModel, Field

from studio.director.claims import (
    _claim_acknowledges_tag,
    _extract_source_identity_tags,
    _format_locator,
    verify_quote_against_source,
)
from studio.director.explain import _failure_ctx, _run_struct
from studio.director.schemas import ClaimEvidence
from studio.director.tools import _excerpt_matching_lines

logger = logging.getLogger("studio.director.claim_support")

#: At most this many concurrent model calls; the model service answers 429
#: above it, so the retry-with-wait in _run_struct carries the rest.
MAX_CONCURRENT_SUPPORT_CALLS = 3

#: Budget for the whole check over a ledger (seconds); logged when exceeded.
SUPPORT_TIME_BUDGET_S = 60.0

SUPPORT_SYSTEM_PROMPT = (
    "You check evidence. You get one statement, the source it cites (its url, "
    "title, and the model or document that source is of), and the passage of "
    "that source around the quoted line, nothing else.\n"
    "Go through the statement part by part: every thing it says about every "
    "subject it names. Is that part written in the passage, or does it follow "
    "from it directly? What you know yourself does not count, and a passage "
    "about one subject proves nothing about another.\n"
    "A part counts as shown when the passage states it, even in different "
    "words; wording alone (a synonym, 'reveal' for 'report') is not missing. "
    "The cited source's own identity (which model or document the file "
    "belongs to) is known from its url, title, and model, and needs no proof "
    "from the passage.\n"
    "A statement that compares two subjects ('X does it this way, while Y does "
    "it that way', 'unlike', 'not') is shown only where the passage covers "
    "each side; a side the passage does not cover is missing.\n"
    "Check the scope too: the statement records the exact subject it is about "
    "(a model, version, paper or document, or 'unscoped' when none is "
    "recorded) and the unit of its numbers. Does the statement attach every "
    "fact to the subject the passage actually covers, in the unit the passage "
    "actually uses? A passage about one specific release proves nothing about "
    "the whole family the statement might name instead; rows are not "
    "parameters, and a one-based layer number is not a zero-based one.\n"
    "missing: the parts that the passage does not show, each in a few words, "
    "naming the subject the part is about (empty if none).\n"
    "proven: the statement reduced to what the passage shows, in plain words, "
    "each subject kept with only what is shown for it; empty if nothing is "
    "left.\n"
    "scope_mismatch: a short reason when the statement's subject, unit or "
    "scope does not match what the cited source covers (empty when they "
    "match)."
)

EVIDENCE_SYSTEM_PROMPT = (
    "You find one exact quote for one missing part of a claim.\n"
    "You get the missing part and ranked excerpts (with line numbers) from the "
    "stored sources of the project, the most promising first.\n"
    "Pick a verbatim quote from one excerpt that shows the missing part, and "
    "say which source it comes from. The quote must be the sentence, table "
    "row, or config line that states the missing part itself; a heading, a "
    "title, or an intro line does not show it. The quote must be copied "
    "character for character from the excerpt, never paraphrased, and it must "
    "be about the subject the missing part names. If no excerpt shows the "
    "part, set found=false and leave the quote empty.\n"
    "Never quote a passage about another subject."
)


class SupportOut(BaseModel):
    """One support check: what the passage does not show, and what it does."""

    missing: list[str] = Field(default_factory=list)
    proven: str = ""
    #: Reason the statement's subject, unit or scope does not match what the
    #: cited source covers; empty when they match. A non-empty value makes
    #: the claim disputed, never sourced.
    scope_mismatch: str = ""


class EvidenceOut(BaseModel):
    """One hunt result: an exact quote showing a missing part, or none."""

    found: bool = False
    source_url: str = ""
    quote: str = ""


def _find_source(sources: list[dict[str, Any]], url: str | None) -> dict[str, Any] | None:
    if not url:
        return None
    target = str(url).strip().rstrip("/")
    for src in sources:
        if str(src.get("url") or "").strip().rstrip("/") == target:
            return src
    return None


def _passage_for(content_text: str, quote: str, context: int = 500) -> str:
    """The quote with about *context* characters around it."""
    body = content_text or ""
    head = quote[:60]
    idx = body.find(head) if head else -1
    if idx < 0:
        return quote
    return body[max(0, idx - context) : idx + len(quote) + context]


def _dedupe_evidence(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per (source, quote): a quote never rides twice, and a
    shorter quote contained in an already-kept one from the same source is
    dropped in favour of the longer span.
    """
    out: list[dict[str, Any]] = []
    for entry in entries:
        quote = str(entry.get("quote") or "")
        url = str(entry.get("source_url") or "")
        if not quote:
            continue
        if any(
            url == str(kept.get("source_url") or "")
            and (quote in str(kept.get("quote") or "") or str(kept.get("quote") or "") in quote)
            for kept in out
        ):
            continue
        out.append(entry)
    return out


def _useful_proven(proven: str) -> bool:
    """A proven reduction is useful when it carries real words."""
    return len([w for w in proven.split() if len(w) > 2]) >= 4


def _rank_sources_for_part(part: str, sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rank stored sources for hunting *part*: the subject's sources first."""
    part_low = part.casefold()
    tokens = [t for t in re.findall(r"[a-z0-9_.-]{3,}", part_low) if len(t) >= 3]
    scored: list[tuple[bool, int, int, dict[str, Any]]] = []
    for i, src in enumerate(sources):
        url = str(src.get("url") or "")
        title = str(src.get("title") or "")
        tags, _ = _extract_source_identity_tags(title or None, url)
        subject_first = any(_claim_acknowledges_tag(part, t) for t in tags)
        blob = f"{title} {url} {str(src.get('content_text') or '')[:20000]}".casefold()
        # A word in the name of the file ("config") says more than one inside a long text.
        name = f"{title} {url}".casefold()
        overlap = sum(1 for t in tokens if t in blob) + 3 * sum(1 for t in tokens if t in name)
        scored.append((not subject_first, -overlap, i, src))
    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in scored]


async def _hunt_missing_part(
    part: str,
    sources: list[dict[str, Any]],
    *,
    usages: list[dict[str, Any]],
    failure_ctx: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """One call over ranked excerpts picks an exact quote, or says none."""
    ranked = _rank_sources_for_part(part, sources)[:3]
    blocks: list[str] = []
    for src in ranked:
        excerpt = _excerpt_matching_lines(str(src.get("content_text") or ""), part, max_chars=2200)
        blocks.append(f"Source: {src.get('url')}\nTitle: {src.get('title')}\n{excerpt}")
    if not blocks:
        return None
    user_prompt = f"Missing part:\n{part}\n\nStored source excerpts:\n\n" + "\n\n".join(blocks)
    out, usage = await _run_struct(
        agent_name="claim_evidence",
        role_hint="claim_evidence",
        system_prompt=EVIDENCE_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        schema=EvidenceOut,
        effort="none",
        temperature=0.2,
        max_tokens=1500,
        timeout_s=90.0,
        failure_ctx=failure_ctx,
    )
    usages.append(usage)
    if not out.found or not out.quote.strip():
        return None
    src = _find_source(sources, out.source_url)
    if src is None:
        src = _rank_sources_for_part(part, sources)[0] if sources else None
    if src is None:
        return None
    loc = verify_quote_against_source(str(src.get("content_text") or ""), out.quote)
    if loc is None or loc.negation_before:
        logger.info("claim evidence quote failed verification for part %r", part[:80])
        return None
    return {
        "source_url": str(src.get("url") or ""),
        "quote": loc.quote,
        "locator": _format_locator(loc),
        "source_id": str(src["id"]) if src.get("id") else None,
    }


async def _ask_support(
    statement: str,
    evidence: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    *,
    usages: list[dict[str, Any]],
    failure_ctx: dict[str, Any] | None,
    subject: str = "",
    unit: str = "",
) -> tuple[list[str], str, str]:
    """What the cited passages do not show, the statement reduced to what they
    show, and the reason its subject/unit/scope does not match the source."""
    blocks: list[str] = []
    for item in evidence:
        url = str(item.get("source_url") or "")
        src = _find_source(sources, url) or {}
        title = str(src.get("title") or "")
        tags, _ = _extract_source_identity_tags(title or None, url)
        blocks.append(
            f"Cited source: {url}\nTitle: {title}\n"
            + (f"Source is of: {', '.join(tags)}\n" if tags else "")
            + "Cited passage:\n"
            + _passage_for(str(src.get("content_text") or ""), str(item.get("quote") or ""))
        )
    out, usage = await _run_struct(
        agent_name="claim_support",
        role_hint="claim_support",
        system_prompt=SUPPORT_SYSTEM_PROMPT,
        user_prompt=(
            f"Statement:\n{statement}\n"
            f"Recorded subject: {subject or '(unscoped - the statement names no exact subject)'}\n"
            f"Recorded unit: {unit or '(none recorded)'}\n\n" + "\n\n".join(blocks)
        ),
        schema=SupportOut,
        effort="none",
        temperature=0.2,
        max_tokens=3000,
        timeout_s=90.0,
        failure_ctx=failure_ctx,
    )
    usages.append(usage)
    return (
        [m.strip() for m in out.missing if m.strip()][:4],
        out.proven.strip(),
        out.scope_mismatch.strip(),
    )


async def _check_one_claim(
    fact: dict[str, Any],
    sources: list[dict[str, Any]],
    *,
    usages: list[dict[str, Any]],
    failure_ctx: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """One sourced claim through support check, hunt, and reduction.

    Returns the corrected fact and a log entry describing before/after.
    """
    t0 = time.monotonic()
    text_ = str(fact.get("text") or "")
    quote = str(fact.get("quote") or "")
    src_url = str(fact.get("source_url") or "")
    subject = str(fact.get("subject") or "")
    unit = str(fact.get("unit") or "")
    src = _find_source(sources, src_url)
    evidence: list[dict[str, Any]] = [
        {
            "source_url": src_url,
            "quote": quote,
            "locator": str(fact.get("locator") or ""),
            "source_id": fact.get("source_id"),
        }
    ]
    log: dict[str, Any] = {
        "id": fact.get("id"),
        "before_text": text_,
        "before_status": fact.get("status"),
    }
    if not quote or src is None:
        log["after_text"] = text_
        log["after_status"] = fact.get("status")
        log["outcome"] = "untouched"
        log["reason"] = "no quote or no stored source; nothing to check"
        log["seconds"] = round(time.monotonic() - t0, 1)
        return dict(fact), log

    def disputed(reason: str) -> tuple[dict[str, Any], dict[str, Any]]:
        """The claim attaches a fact to the wrong subject, unit or scope: it
        is disputed (never sourced) with the reason, and the repair fixes it.
        The quote stays: it is real, the claim text is what misuses it."""
        corrected = dict(fact)
        corrected["status"] = "disputed"
        corrected["support_reason"] = reason
        corrected["evidence"] = evidence
        log["after_text"] = text_
        log["after_status"] = "disputed"
        log["outcome"] = "disputed"
        log["reason"] = reason
        log["seconds"] = round(time.monotonic() - t0, 1)
        return corrected, log

    missing, proven, scope_mismatch = await _ask_support(
        text_,
        evidence,
        sources,
        usages=usages,
        failure_ctx=failure_ctx,
        subject=subject,
        unit=unit,
    )
    log["missing"] = missing
    log["proven"] = proven
    if scope_mismatch:
        log["scope_mismatch"] = scope_mismatch
        return disputed(scope_mismatch)

    if not missing:
        log["after_text"] = text_
        log["after_status"] = fact.get("status")
        log["outcome"] = "untouched"
        log["reason"] = "the cited passage shows every part"
        log["seconds"] = round(time.monotonic() - t0, 1)
        return dict(fact), log

    # Hunt the missing parts once in the stored sources.
    found_quotes: list[dict[str, Any]] = []
    for part in missing:
        found = await _hunt_missing_part(part, sources, usages=usages, failure_ctx=failure_ctx)
        if found is not None:
            found_quotes.append(found)
    log["evidence_found"] = [f["quote"][:120] for f in found_quotes]

    # Ask again with every quote together: a found quote must really show its part, and what it
    # shows may stay in the claim even when another part was not found.
    evidence = _dedupe_evidence(evidence + found_quotes)
    if found_quotes:
        missing, proven, scope_mismatch = await _ask_support(
            text_,
            evidence,
            sources,
            usages=usages,
            failure_ctx=failure_ctx,
            subject=subject,
            unit=unit,
        )
        log["missing_after_hunt"] = missing
        log["proven"] = proven
        if scope_mismatch:
            log["scope_mismatch"] = scope_mismatch
            return disputed(scope_mismatch)
        if not missing:
            corrected = dict(fact)
            corrected["evidence"] = evidence
            log["after_text"] = text_
            log["after_status"] = fact.get("status")
            log["outcome"] = "untouched"
            log["reason"] = "shown by several quotes together"
            log["seconds"] = round(time.monotonic() - t0, 1)
            return corrected, log

    # What is still not shown goes. If nothing useful is left, the claim becomes assumed with the
    # reason. Nothing is dropped.
    if _useful_proven(proven):
        corrected = dict(fact)
        corrected["text"] = proven
        corrected["evidence"] = evidence
        log["after_text"] = proven
        log["after_status"] = fact.get("status")
        log["outcome"] = "reduced"
        log["reason"] = "still not shown: " + "; ".join(missing)
        log["seconds"] = round(time.monotonic() - t0, 1)
        return corrected, log

    corrected = dict(fact)
    corrected["status"] = "assumed"
    corrected["support_reason"] = "the cited passage does not show a useful part of this claim"
    corrected["evidence"] = evidence
    log["after_text"] = text_
    log["after_status"] = "assumed"
    log["outcome"] = "assumed"
    log["reason"] = corrected["support_reason"]
    log["seconds"] = round(time.monotonic() - t0, 1)
    return corrected, log


async def run_claim_support_check(
    *,
    facts: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    failure_ctx: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], float]:
    """Correct *facts* whose cited quote does not show them.

    Returns (corrected_facts, log_entries, usages, elapsed_s). A claim that
    could not be checked becomes assumed, never sourced; nothing is dropped.
    """
    t0 = time.monotonic()
    targets = [f for f in facts if f.get("status") == "sourced" and f.get("quote")]
    if not targets:
        return list(facts), [], [], round(time.monotonic() - t0, 1)
    usages: list[dict[str, Any]] = []
    logs: list[dict[str, Any]] = []
    sem = asyncio.Semaphore(MAX_CONCURRENT_SUPPORT_CALLS)

    async def guarded(fact: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        async with sem:
            try:
                return await _check_one_claim(fact, sources, usages=usages, failure_ctx=failure_ctx)
            except Exception as exc:
                logger.warning(
                    "support check failed for claim %s (%s); the claim becomes assumed",
                    fact.get("id"),
                    str(exc)[:160],
                )
                reason = "nobody could check whether the quote shows this claim"
                return {**fact, "status": "assumed", "support_reason": reason}, {
                    "id": fact.get("id"),
                    "before_text": fact.get("text"),
                    "before_status": fact.get("status"),
                    "after_text": fact.get("text"),
                    "after_status": "assumed",
                    "outcome": "assumed",
                    "reason": f"support check failed: {str(exc)[:160]}",
                }

    results = await asyncio.gather(*(guarded(f) for f in targets))
    corrected_by_id = {str(c.get("id")): c for c, _ in results}
    corrected_facts: list[dict[str, Any]] = []
    for fact in facts:
        fid = str(fact.get("id"))
        corrected_facts.append(corrected_by_id.get(fid, fact))
    logs = [log for _, log in results]
    elapsed = time.monotonic() - t0
    if elapsed > SUPPORT_TIME_BUDGET_S:
        logger.warning(
            "claim support check took %.1fs for %d claims (budget %.0fs)",
            elapsed,
            len(targets),
            SUPPORT_TIME_BUDGET_S,
        )
    logger.info("claim support check: %d claims checked in %.1fs", len(targets), elapsed)
    return corrected_facts, logs, usages, round(elapsed, 1)


_CLAIM_ID_RE = re.compile(r"C(\d+)")


def apply_support_corrections(corrections: list[dict[str, Any]], proposals: list[Any]) -> None:
    """Apply ledger corrections (ids like 'C3') onto ClaimProposal objects.

    The corrected text, the evidence list, a demotion to assumed (which
    clears the quote so stored verification agrees), and a scope dispute
    (subject/unit/scope not matching the cited source, which lands as
    ``scope_dispute`` so stored verification marks the claim disputed) land
    on the proposals, so the stored claims and pages keep working with their
    present fields.
    """
    from studio.director.schemas import ClaimProposal

    if not corrections:
        return
    by_idx: dict[int, dict[str, Any]] = {}
    for fact in corrections:
        m = _CLAIM_ID_RE.fullmatch(str(fact.get("id") or ""))
        if m:
            by_idx[int(m.group(1)) - 1] = fact
    for idx, prop in enumerate(proposals):
        fact = by_idx.get(idx)
        if fact is None or not isinstance(prop, ClaimProposal):
            continue
        new_text = str(fact.get("text") or "")
        if new_text and new_text != prop.text:
            prop.text = new_text
        evidence = fact.get("evidence")
        if evidence:
            prop.evidence = [ClaimEvidence.model_validate(e) for e in evidence]
        if fact.get("status") == "assumed" and fact.get("support_reason"):
            prop.quote = None
            prop.source_url = None
            prop.support_note = str(fact["support_reason"])
        elif fact.get("status") == "disputed" and fact.get("support_reason"):
            # A scope dispute keeps the quote and the source (both are real):
            # the claim text is what attaches the fact to the wrong subject,
            # unit or scope. Stored verification marks the claim disputed.
            prop.scope_dispute = str(fact["support_reason"])
            prop.support_note = str(fact["support_reason"])


@DBOS.step(name="director.explore.claim_support", preemptible=True)
async def step_claim_support(payload_json: str) -> str:
    """DBOS step: the whole support check is one unit, so a crash repeats it."""
    p = json.loads(payload_json)
    failure_ctx = None
    run_id = str(p.get("run_id") or "")
    project_id = str(p.get("project_id") or "")
    if run_id:
        failure_ctx = _failure_ctx(run_id, project_id)
    corrected, logs, usages, seconds = await run_claim_support_check(
        facts=p["ledger"],
        sources=p["sources"],
        failure_ctx=failure_ctx,
    )
    return json.dumps({"ledger": corrected, "log": logs, "usages": usages, "seconds": seconds})
