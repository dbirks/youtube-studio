"""Learning durable guidance proposals from repeated owner remarks (ADR 0010).

After new remarks are stored, the director looks for the same wish in three or
more remarks from two or more different projects, or a direct instruction
("always", "never again", "from now on" - one remark suffices), or a
pronunciation correction. A model groups the remarks by meaning; the code
verifies the counts and that every evidence quote really appears in the stored
remark text before writing a proposal.

Exactly-once: every learning run is wrapped in ``run_idempotent_effect`` keyed
by the triggering message, proposal ids are deterministic, a transaction-scoped
advisory lock serializes concurrent runs, and an open-proposal cap bounds the
owner's queue - so SIGKILL and two racing workers cannot produce duplicate
proposals. Nothing is applied to guidance until the owner accepts it.
"""

from __future__ import annotations

import asyncio
import difflib
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from dbos import DBOS
from sqlalchemy import text
from sqlalchemy.engine import Connection

from studio.director import hooks
from studio.director.config import load_runtime_config
from studio.director.db import det_uuid, get_sync_engine, run_idempotent_effect, utcnow
from studio.director.explore_steps import get_runtime_settings
from studio.director.policy import depersonalize_owner, plain_style
from studio.director.schemas import GuidanceGrouping, GuidanceWishGroup

logger = logging.getLogger("studio.director.guidance_learning")

#: Transaction-scoped advisory lock serializing guidance-learning writes.
GUIDANCE_LEARN_LOCK_ID = 7312026
#: A wish must repeat this many times, spread over this many projects.
MIN_REPEAT_REMARKS = 3
MIN_DISTINCT_PROJECTS = 2
#: A rejected wish only comes back with this many newer remarks.
REJECT_RESURFACE_REMARKS = 3
#: At most this many proposals may be open for the owner at one time.
MAX_OPEN_PROPOSALS = 2
#: How many remarks the model groups at once, newest first.
MAX_REMARKS_GROUPED = 80
#: How many evidence items one proposal stores.
MAX_EVIDENCE_ITEMS = 6
#: Direct instructions: one remark suffices when the model marks a standing
#: instruction AND these words appear in the remark. "no more than" describes
#: a quantity, not an instruction.
DIRECTIVE_RE = re.compile(
    r"\balways\b|\bnever again\b|\bfrom now on\b|\bdon't ever\b|\bdo not ever\b"
    r"|\bno more\b(?!\s+than)",
    re.IGNORECASE,
)
#: Pronunciation corrections go to the glossary; one remark suffices.
PRONUNCIATION_RE = re.compile(
    r"it'?s said|pronounc|sounds like|say it like|how do you say|is said|is pronounced",
    re.IGNORECASE,
)


def _norm(text_: str) -> str:
    """Normalize for verbatim-quote checks: casefold, collapse whitespace."""
    return " ".join((text_ or "").casefold().split())


@dataclass
class RemarkRow:
    """One stored remark joined to its revision and project."""

    id: str
    revision_id: str
    project_id: str
    at_ms: int
    text: str
    created_at: datetime


def _load_remarks(database_url: str) -> list[RemarkRow]:
    """Newest stored remarks, newest first, capped for the grouping prompt."""
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT r.id, r.revision_id, r.at_ms, r.text, r.created_at, rev.project_id "
                "FROM remark r JOIN revision rev ON rev.id = r.revision_id "
                "ORDER BY r.created_at DESC, r.id LIMIT :lim"
            ),
            {"lim": MAX_REMARKS_GROUPED},
        ).mappings()
        return [
            RemarkRow(
                id=str(row["id"]),
                revision_id=str(row["revision_id"]),
                project_id=str(row["project_id"]),
                at_ms=int(row["at_ms"]),
                text=str(row["text"]),
                created_at=row["created_at"],
            )
            for row in rows
        ]


def _load_guidance_context(database_url: str) -> dict[str, Any]:
    """Current guidance text and existing proposals, for the grouping prompt."""
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        version = (
            conn.execute(
                text(
                    "SELECT version, teaching_guide, visual_guide, pronunciation_glossary "
                    "FROM guidance_version ORDER BY version DESC LIMIT 1"
                )
            )
            .mappings()
            .first()
        )
        proposals = (
            conn.execute(
                text(
                    "SELECT id, kind, title, state, proposed_content FROM guidance_proposal "
                    "ORDER BY created_at"
                )
            )
            .mappings()
            .all()
        )
    return {
        "teaching_guide": (version or {}).get("teaching_guide") or "",
        "visual_guide": (version or {}).get("visual_guide") or "",
        "pronunciation_glossary": (version or {}).get("pronunciation_glossary") or {},
        "proposals": [
            {
                "id": str(row["id"]),
                "kind": str(row["kind"]),
                "state": str(row["state"]),
                "title": str(row["title"]),
                "remark_ids": _proposal_remark_ids(row["proposed_content"]),
            }
            for row in proposals
        ],
    }


def _proposal_remark_ids(proposed_content: Any) -> list[str]:
    """Remark ids stored in a proposal's proposed_content (older rows: empty)."""
    if isinstance(proposed_content, dict):
        raw = proposed_content.get("remark_ids")
        if isinstance(raw, list):
            return [str(item) for item in raw if isinstance(item, str)]
    return []


def _grouping_prompt(remarks: list[RemarkRow], context: dict[str, Any]) -> str:
    lines = [
        json.dumps(
            {
                "id": rem.id,
                "project_id": rem.project_id,
                "at_ms": rem.at_ms,
                "text": rem.text,
            }
        )
        for rem in remarks
    ]
    proposal_lines = [
        json.dumps(
            {
                "id": proposal["id"],
                "kind": proposal["kind"],
                "state": proposal["state"],
                "wish": proposal["title"],
                "remark_ids": proposal["remark_ids"],
            }
        )
        for proposal in context["proposals"]
    ]
    parts = [
        "Current guidance (do not propose what it already says):",
        f"teaching_guide: {context['teaching_guide'] or '(empty)'}",
        f"visual_guide: {context['visual_guide'] or '(empty)'}",
        f"pronunciation_glossary: {json.dumps(context['pronunciation_glossary'])}",
        "Earlier proposals (JSON lines). If your group is the same wish as one "
        "of these, set same_as to its id:",
        *(proposal_lines or ["(none)"]),
        "",
        "Remarks (JSON lines):",
        *lines,
    ]
    return "\n".join(parts)


@dataclass
class CheckedGroup:
    """A model-proposed group after code verification of counts and quotes."""

    group: GuidanceWishGroup
    wish_key: str
    rows: list[RemarkRow]
    evidence: list[dict[str, Any]]
    n_remarks: int
    n_projects: int
    direct: bool
    pronunciation: bool
    qualifies: bool
    skip_reason: str


def _check_group(group: GuidanceWishGroup, remarks_by_id: dict[str, RemarkRow]) -> CheckedGroup:
    """Verify one group: known remark ids, verbatim quotes, counts, content."""
    seen: dict[str, RemarkRow] = {}
    for item in group.evidence:
        rem = remarks_by_id.get(item.remark_id)
        if rem is None:
            continue
        if _norm(item.quote) not in _norm(rem.text):
            continue  # quote is not really in the stored remark: drop the item
        seen[rem.id] = rem
    rows = sorted(seen.values(), key=lambda r: r.created_at)
    evidence = [
        {
            "remark_id": row.id,
            "revision_id": row.revision_id,
            "at_ms": row.at_ms,
            "quote": next(item.quote for item in group.evidence if item.remark_id == row.id),
        }
        for row in rows
    ]
    n_projects = len({row.project_id for row in seen.values()})
    # A standing instruction needs BOTH the model's marking and the words:
    # "the label always overlaps the arrow" describes one video, not a rule.
    direct = group.standing_instruction and any(
        DIRECTIVE_RE.search(row.text) for row in seen.values()
    )
    pronunciation = group.kind == "pronunciation_glossary" and any(
        PRONUNCIATION_RE.search(row.text) for row in seen.values()
    )
    if group.kind == "pronunciation_glossary":
        has_content = bool(group.term.strip() and group.pronunciation.strip())
    else:
        has_content = bool(group.text.strip())
    skip_reason = ""
    if not has_content:
        qualifies = False
        skip_reason = "the proposal is missing its guide text or pronunciation"
    elif direct or pronunciation:
        qualifies = bool(seen)
        skip_reason = "" if seen else "no remark could be verified"
    else:
        qualifies = len(seen) >= MIN_REPEAT_REMARKS and n_projects >= MIN_DISTINCT_PROJECTS
        if not qualifies:
            skip_reason = (
                f"only {len(seen)} remark(s) from {n_projects} project(s); "
                f"needs {MIN_REPEAT_REMARKS} from {MIN_DISTINCT_PROJECTS} "
                "projects, or a direct instruction"
            )
    return CheckedGroup(
        group=group,
        wish_key=_norm(f"{group.kind}|{group.wish}"),
        rows=rows,
        evidence=evidence[:MAX_EVIDENCE_ITEMS],
        n_remarks=len(seen),
        n_projects=n_projects,
        direct=direct,
        pronunciation=pronunciation,
        qualifies=qualifies,
        skip_reason=skip_reason,
    )


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _proposal_term(proposed_content: Any) -> str:
    """The glossary term a proposal adds (its ``term`` or first ``entries`` key)."""
    if isinstance(proposed_content, dict):
        term = proposed_content.get("term")
        if isinstance(term, str) and term.strip():
            return term.strip()
        entries = proposed_content.get("entries")
        if isinstance(entries, dict) and entries:
            return str(next(iter(entries)))
    return ""


def _find_twins(
    c: CheckedGroup, existing: list[dict[str, Any]], same_as_id: str
) -> list[dict[str, Any]]:
    """Existing proposals of the same kind whose wish this group repeats.

    A twin shares the normalized wish phrase, at least one verified remark id,
    the glossary term (case-insensitive), or the model's ``same_as`` id - the
    id is accepted only when it really exists among the stored proposals.
    """
    remark_ids = {row.id for row in c.rows}
    term = c.group.term.strip().casefold() if c.group.kind == "pronunciation_glossary" else ""
    twins: list[dict[str, Any]] = []
    for row in existing:
        if row["kind"] != c.group.kind:
            continue
        if same_as_id and row["id"] == same_as_id:
            twins.append(row)
        elif row["wish_key"] and row["wish_key"] == c.wish_key:
            twins.append(row)
        elif remark_ids & set(row["remark_ids"]):
            twins.append(row)
        elif term and term == row["term_casefold"]:
            twins.append(row)
    return twins


def _diff_text(
    kind: str,
    current_text: str,
    glossary: dict[str, Any],
    proposed_content: dict[str, Any],
) -> str:
    """A small diff for the proposal card: '-'/'+' lines only, no headers."""
    if kind == "pronunciation_glossary":
        term = str(proposed_content.get("term") or "")
        pron = str(proposed_content.get("pronunciation") or "")
        lines: list[str] = []
        old = str(glossary.get(term) or "")
        if old and old != pron:
            lines.append(f"- {term}: {old}")
        lines.append(f"+ {term}: {pron}")
        return "\n".join(lines)
    addition = str(proposed_content.get("text") or "").strip()
    if not current_text.strip():
        return "\n".join(f"+ {line}" for line in addition.splitlines())
    new_text = f"{current_text}\n{addition}".strip()
    return "\n".join(
        line
        for line in difflib.unified_diff(
            current_text.splitlines(), new_text.splitlines(), lineterm="", n=1
        )
        if not line.startswith(("---", "+++"))
    )


def _learn_sync(database_url: str, *, trigger: str, grouping: GuidanceGrouping) -> dict[str, Any]:
    """Verify groups and write proposals, exactly once for *trigger*."""

    def _do(conn: Connection) -> dict[str, Any]:
        # Serialize concurrent learning runs (two workers, two notes at once).
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": GUIDANCE_LEARN_LOCK_ID})
        hooks.maybe_pause("guidance.before_write")
        remarks = {row.id: row for row in _load_remarks(database_url)}
        existing = (
            conn.execute(
                text(
                    "SELECT id, kind, title, state, resolved_at, created_at, "
                    "proposed_content FROM guidance_proposal"
                )
            )
            .mappings()
            .all()
        )
        existing_rows: list[dict[str, Any]] = []
        for row in existing:
            content = row["proposed_content"] if isinstance(row["proposed_content"], dict) else {}
            existing_rows.append(
                {
                    "id": str(row["id"]),
                    "kind": str(row["kind"]),
                    "state": str(row["state"]),
                    "resolved_at": row["resolved_at"],
                    "created_at": row["created_at"],
                    "wish_key": content.get("wish_key") or None,
                    "remark_ids": _proposal_remark_ids(content),
                    "term_casefold": _proposal_term(content).casefold(),
                }
            )
        open_count = sum(1 for row in existing_rows if row["state"] == "pending")
        current = (
            conn.execute(
                text(
                    "SELECT id, version, teaching_guide, visual_guide, pronunciation_glossary "
                    "FROM guidance_version ORDER BY version DESC LIMIT 1"
                )
            )
            .mappings()
            .first()
        )
        current_text = {
            "teaching_guide": (current or {}).get("teaching_guide") or "",
            "visual_guide": (current or {}).get("visual_guide") or "",
        }
        glossary = (current or {}).get("pronunciation_glossary") or {}
        base_version_id = str(current["id"]) if current else None

        checked = [_check_group(group, remarks) for group in grouping.groups]
        # Direct instructions and pronunciation corrections first (most urgent),
        # then the strongest repetition.
        checked.sort(
            key=lambda c: (
                not (c.direct or c.pronunciation),
                -c.n_remarks,
                -c.n_projects,
                c.wish_key,
            )
        )
        proposed: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        for c in checked:
            if not c.qualifies:
                skipped.append({"wish": c.group.wish, "reason": c.skip_reason})
                continue
            twins = _find_twins(c, existing_rows, c.group.same_as.strip())
            if any(row["state"] == "pending" for row in twins):
                skipped.append(
                    {"wish": c.group.wish, "reason": "there is already an open proposal for this"}
                )
                continue
            if any(row["state"] == "accepted" for row in twins):
                skipped.append(
                    {"wish": c.group.wish, "reason": "this wish is already in the guidance"}
                )
                continue
            newer = 0
            resolved_twin = None
            for row in twins:
                if row["state"] in ("rejected", "project_only"):
                    resolved_at = row["resolved_at"] or row["created_at"]
                    if resolved_twin is None or resolved_at > (
                        resolved_twin["resolved_at"] or resolved_twin["created_at"]
                    ):
                        resolved_twin = row
            if resolved_twin is not None:
                resolved_at = resolved_twin["resolved_at"] or resolved_twin["created_at"]
                newer = sum(1 for row in c.rows if row.created_at > resolved_at)
                if newer < REJECT_RESURFACE_REMARKS:
                    skipped.append(
                        {
                            "wish": c.group.wish,
                            "reason": (
                                f"this was {resolved_twin['state']} before and needs "
                                f"{REJECT_RESURFACE_REMARKS} newer remarks "
                                f"(it has {newer})"
                            ),
                        }
                    )
                    continue
            if open_count >= MAX_OPEN_PROPOSALS:
                skipped.append(
                    {
                        "wish": c.group.wish,
                        "reason": f"at most {MAX_OPEN_PROPOSALS} open proposals; this waits",
                    }
                )
                continue

            quote = c.evidence[0]["quote"] if c.evidence else c.group.wish
            # An instruction or correction is quoted whole: it is the remark.
            whole = c.rows[0].text if c.rows else quote
            if c.direct:
                reason = f"Direct instruction you gave: '{whole}'"
            elif c.pronunciation:
                reason = f"Pronunciation correction you gave: '{whole}'"
            else:
                reason = (
                    f"You asked for this {c.n_remarks} times "
                    f"in {_plural(c.n_projects, 'project')}, for example: '{quote}'"
                )
            if resolved_twin is not None:
                prefix = (
                    "You rejected this before; since then you've asked "
                    if resolved_twin["state"] == "rejected"
                    else "You applied this to one project only; since then it came up "
                )
                reason = f"{prefix}{newer} more times. {reason}"
            reason = depersonalize_owner(plain_style(reason))
            title = (
                plain_style(depersonalize_owner(c.group.title or c.group.wish), max_len=255)
                or c.group.wish[:255]
            )
            if c.group.kind == "pronunciation_glossary":
                proposed_content: dict[str, Any] = {
                    "term": c.group.term.strip(),
                    "pronunciation": c.group.pronunciation.strip(),
                    "wish_key": c.wish_key,
                    "remark_ids": [row.id for row in c.rows],
                }
            else:
                proposed_content = {
                    "text": c.group.text.strip(),
                    "wish_key": c.wish_key,
                    "remark_ids": [row.id for row in c.rows],
                }
            diff = _diff_text(
                c.group.kind, current_text.get(c.group.kind, ""), glossary, proposed_content
            )
            proposal_id = det_uuid(f"guidance_proposal:{c.wish_key}:{len(twins)}")
            inserted = conn.execute(
                text(
                    """
                    INSERT INTO guidance_proposal (
                        id, base_version_id, kind, title, reason, diff_text,
                        proposed_content, evidence, state, created_at
                    )
                    VALUES (
                        :id, :base, :kind, :title, :reason, :diff,
                        CAST(:content AS jsonb), CAST(:evidence AS jsonb),
                        'pending', :now
                    )
                    ON CONFLICT (id) DO NOTHING
                    RETURNING id
                    """
                ),
                {
                    "id": proposal_id,
                    "base": base_version_id,
                    "kind": c.group.kind,
                    "title": title,
                    "reason": reason,
                    "diff": diff,
                    "content": json.dumps(proposed_content),
                    "evidence": json.dumps(
                        [
                            {key: value for key, value in item.items() if key != "remark_id"}
                            for item in c.evidence
                        ]
                    ),
                    "now": utcnow(),
                },
            ).scalar_one_or_none()
            if inserted is None:
                skipped.append(
                    {"wish": c.group.wish, "reason": "an identical proposal already exists"}
                )
                continue
            open_count += 1
            proposed.append(
                {
                    "id": str(inserted),
                    "kind": c.group.kind,
                    "title": title,
                    "reason": reason,
                }
            )
        return {"ok": True, "trigger": trigger, "proposed": proposed, "skipped": skipped}

    return run_idempotent_effect(database_url, f"guidance:learn:{trigger}", _do)


async def learn_guidance_proposals(
    trigger: str,
    *,
    grouping: GuidanceGrouping | None = None,
) -> dict[str, Any]:
    """Group new remarks by repeated wish and propose guidance for what repeats.

    *trigger* is a stable id for the run (the triggering message id); the write
    is exactly-once for it. *grouping* overrides the model call (tests).
    """
    cfg = get_runtime_settings()
    remarks = await asyncio.to_thread(_load_remarks, cfg.database_url)
    if not remarks:
        return {
            "ok": True,
            "trigger": trigger,
            "proposed": [],
            "skipped": [],
            "note": "no remarks stored yet",
        }
    if grouping is None:
        # Imported lazily: the crash-test runner needs no model stack.
        from studio.director.agents import run_guidance_grouping

        models_cfg, _limits = load_runtime_config(cfg)
        context = await asyncio.to_thread(_load_guidance_context, cfg.database_url)
        grouping, _usage = await run_guidance_grouping(
            _grouping_prompt(remarks, context), models_cfg
        )
    return await asyncio.to_thread(
        _learn_sync, cfg.database_url, trigger=trigger, grouping=grouping
    )


@DBOS.step(name="director.guidance.learn")
async def step_learn_guidance(message_id_str: str) -> str:
    """Best-effort learning after new remarks are stored; never fails the pipeline."""
    try:
        return json.dumps(await learn_guidance_proposals(message_id_str))
    except Exception as exc:  # learning must not break the capture pipeline
        logger.warning("guidance learning skipped after an error: %s", exc)
        return json.dumps({"ok": False, "trigger": message_id_str, "error": str(exc)})
