"""Durable writes for a review session: remarks, one revise job per candidate.

Everything the review workflow persists goes through one idempotent effect
(``review:apply:<capture_id>``) in a single transaction, with deterministic
entity ids, so a SIGKILL at any point and two workers racing still give exactly
one set of remarks and jobs. The director reply message is a separate
idempotent effect with its own deterministic id.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from studio.director.db import (
    det_uuid,
    get_sync_engine,
    run_idempotent_effect,
    utcnow,
)
from studio.director.db_ops import create_director_message
from studio.director.policy import clamp_short_remark, plain_style, quote_in_transcript
from studio.director.review.schemas import PinnedItem, ReviewApplyResult, SentenceMoment


def _load_revisions(
    conn: Connection, revision_ids: set[str], candidate_ids: set[str]
) -> dict[str, dict[str, Any]]:
    """Revision rows for the pinned revisions plus every revision of the candidates."""
    info: dict[str, dict[str, Any]] = {}
    rids = [uuid.UUID(r) for r in revision_ids if r]
    cids = [uuid.UUID(c) for c in candidate_ids if c]
    if not rids and not cids:
        return info
    clauses = []
    params: dict[str, Any] = {}
    if rids:
        clauses.append("id = ANY(CAST(:rids AS uuid[]))")
        params["rids"] = rids
    if cids:
        clauses.append("candidate_id = ANY(CAST(:cids AS uuid[]))")
        params["cids"] = cids
    rows = conn.execute(
        text(
            "SELECT id, candidate_id, project_id, number, state, scenes, duration_ms "
            f"FROM revision WHERE {' OR '.join(clauses)}"
        ),
        params,
    ).mappings()
    for row in rows:
        info[str(row["id"])] = {
            "id": str(row["id"]),
            "candidate_id": str(row["candidate_id"]),
            "project_id": str(row["project_id"]),
            "number": int(row["number"]),
            "state": str(row["state"]),
            "scenes": list(row["scenes"] or []),
            "duration_ms": int(row["duration_ms"]) if row["duration_ms"] is not None else None,
        }
    return info


def _candidate_target_revision(
    candidate_id: str, revisions: dict[str, dict[str, Any]]
) -> str | None:
    """The revision a note-path item revises: latest ready, else the highest number."""
    cands = [r for r in revisions.values() if r["candidate_id"] == candidate_id]
    pool = [r for r in cands if r["state"] == "ready"] or cands
    if not pool:
        return None
    return max(pool, key=lambda r: r["number"])["id"]


def _revision_length_ms(rev: dict[str, Any]) -> int | None:
    """Video length of a revision: its duration, else the last scene's end."""
    if rev.get("duration_ms"):
        return int(rev["duration_ms"])
    ends = []
    for sc in rev.get("scenes") or []:
        try:
            ends.append(int(sc.get("end_ms", 0)))
        except (TypeError, ValueError):
            continue
    return max(ends) if ends else None


def _remark_at_ms(p: PinnedItem, rev: dict[str, Any]) -> int:
    """The remark's video time, valid for the chosen revision.

    A time that belongs to another candidate (``video_time_valid=False``) means
    no time: the remark is about the whole video (at_ms 0). Otherwise the time
    is clamped to the revision's length.
    """
    if not p.video_time_valid or p.video_at_ms is None:
        return 0
    at = max(0, int(p.video_at_ms))
    length = _revision_length_ms(rev)
    if length:
        at = min(at, length)
    return at


def apply_review(
    database_url: str,
    *,
    capture_id: uuid.UUID,
    message_id: uuid.UUID,
    moments: list[SentenceMoment],
    pinned: list[PinnedItem],
    transcripts: list[str],
    audio_problem: dict[str, Any] | None,
    reply_text: str,
    withdrawals: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Store one reviewed plan: remarks, per-candidate jobs, runs, artifact, reply."""
    reply_msg_id = det_uuid(f"review:reply_msg:{capture_id}")

    def _do(conn: Connection) -> dict[str, Any]:
        # Code re-checks every quote at write time; an item whose words are not
        # in the transcripts is never pinned (it stays transcript-only). The
        # artifact keeps withdrawn items too, flagged, so the session shows what
        # happened; remarks and jobs only ever use the active ones.
        verified = [p for p in pinned if quote_in_transcript(p.quote, transcripts)]
        items = [p for p in verified if not p.withdrawn]
        revision_ids = {m.revision_id for m in moments if m.revision_id}
        revision_ids |= {p.revision_id for p in items if p.revision_id}
        candidate_ids = {m.candidate_id for m in moments if m.candidate_id}
        candidate_ids |= {p.candidate_id for p in items if p.candidate_id}
        revisions = _load_revisions(conn, revision_ids, candidate_ids)

        remark_ids_by_cand: dict[str, list[str]] = {}
        remark_rows: list[dict[str, Any]] = []
        unclear: list[str] = []
        now = utcnow()
        for idx, p in enumerate(items):
            if p.kind == "chatter":
                continue
            target_rev = p.revision_id if p.revision_id in revisions else None
            if target_rev is None and p.candidate_id:
                target_rev = _candidate_target_revision(p.candidate_id, revisions)
            if target_rev is None:
                unclear.append(p.quote)
                continue
            rev = revisions[target_rev]
            remark_id = det_uuid(f"review:remark:{capture_id}:{idx}")
            conn.execute(
                text(
                    """
                    INSERT INTO remark (
                        id, revision_id, capture_id, at_ms, text, short, panel, created_at
                    )
                    VALUES (:id, :rid, :cid, :at_ms, :text, :short, :panel, :now)
                    ON CONFLICT (id) DO NOTHING
                    """
                ),
                {
                    "id": remark_id,
                    "rid": uuid.UUID(target_rev),
                    "cid": capture_id,
                    "at_ms": _remark_at_ms(p, rev),
                    "text": plain_style(p.quote),
                    "short": clamp_short_remark(p.short or p.quote),
                    "panel": (p.panel[:64] if p.panel else None),
                    "now": now,
                },
            )
            p.revision_id = target_rev
            p.revision_number = rev["number"]
            p.project_id = rev["project_id"]
            p.candidate_id = rev["candidate_id"] or p.candidate_id
            p.scene = p.scene or _scene_for(rev["scenes"], p.video_at_ms or 0)
            if p.candidate_id:
                remark_ids_by_cand.setdefault(p.candidate_id, []).append(str(remark_id))
            remark_rows.append(
                {
                    "remark_id": str(remark_id),
                    "revision_id": target_rev,
                    "kind": p.kind,
                    "quote": p.quote,
                }
            )

        # One start_revise job per candidate with change requests, with its remarks.
        groups: dict[str, list[PinnedItem]] = {}
        for p in items:
            if p.kind == "change_request" and p.candidate_id:
                groups.setdefault(p.candidate_id, []).append(p)
        jobs: list[dict[str, Any]] = []
        runs: list[dict[str, Any]] = []
        for cand_id, cand_items in sorted(groups.items()):
            pinned_revs = [
                revisions[i.revision_id] for i in cand_items if i.revision_id in revisions
            ]
            target = (
                max(pinned_revs, key=lambda r: r["number"])["id"]
                if pinned_revs
                else _candidate_target_revision(cand_id, revisions)
            )
            if target is None:
                continue
            rev = revisions[target]
            change_quotes = [i.quote for i in cand_items]
            keep_quotes = [
                i.quote for i in items if i.kind == "praise" and i.candidate_id == cand_id
            ]
            overall = any(i.scope == "overall" and i.candidate_id == cand_id for i in items)
            note_parts = ["Change requests: " + "; ".join(f"'{q}'" for q in change_quotes) + "."]
            if keep_quotes:
                note_parts.append(
                    "Keep as they are: " + "; ".join(f"'{q}'" for q in keep_quotes) + "."
                )
            if overall:
                note_parts.append("The owner is talking about the whole video, not one spot.")
            note = " ".join(note_parts)
            run_id = det_uuid(f"review:run:{capture_id}:{cand_id}")
            conn.execute(
                text(
                    """
                    INSERT INTO run (
                        id, project_id, kind, state, note, workflow_id, created_at, updated_at
                    )
                    VALUES (:id, :pid, 'revise', 'queued', :note, NULL, :now, :now)
                    ON CONFLICT (id) DO NOTHING
                    """
                ),
                {
                    "id": run_id,
                    "pid": uuid.UUID(rev["project_id"]),
                    "note": plain_style(note, max_len=2000),
                    "now": now,
                },
            )
            payload = {
                "project_id": rev["project_id"],
                "candidate_id": cand_id,
                "revision_id": target,
                "capture_id": str(capture_id),
                "message_id": str(message_id),
                "run_id": str(run_id),
                "remark_ids": remark_ids_by_cand.get(cand_id, []),
                "note": note,
                "keep_quotes": keep_quotes,
            }
            conn.execute(
                text(
                    """
                    INSERT INTO job_outbox (id, job_type, target_id, run_id, payload, state)
                    VALUES (:id, 'start_revise', :tid, :rid, CAST(:payload AS jsonb), 'pending')
                    ON CONFLICT (id) DO NOTHING
                    """
                ),
                {
                    "id": det_uuid(f"review:job:{capture_id}:{cand_id}"),
                    "tid": uuid.UUID(target),
                    "rid": run_id,
                    "payload": json.dumps(payload),
                },
            )
            jobs.append(payload)
            runs.append({"run_id": str(run_id), "candidate_id": cand_id, "note": note})

        primary_pid: str | None = None
        primary_rev: str | None = None
        for p in items:
            if p.project_id:
                primary_pid = p.project_id
                primary_rev = p.revision_id
                break

        result = ReviewApplyResult(
            capture_id=str(capture_id),
            mode="review",
            moments=moments,
            items=verified,
            withdrawn=withdrawals or [],
            remark_ids=[r["remark_id"] for r in remark_rows],
            jobs=jobs,
            runs=runs,
            reply_message_id=str(reply_msg_id),
            unclear_quotes=unclear,
        )
        content = result.model_dump(mode="json")
        conn.execute(
            text(
                """
                INSERT INTO artifact (
                    id, project_id, run_id, task_id, revision_id, kind, title,
                    mime_type, content, search_text, created_at
                )
                VALUES (
                    :id, :pid, NULL, NULL, :rvid, 'review_moments', 'Review session remarks',
                    'application/json', CAST(:content AS jsonb), :search_text, :now
                )
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": det_uuid(f"review:artifact:{capture_id}"),
                "pid": uuid.UUID(primary_pid) if primary_pid else None,
                "rvid": uuid.UUID(primary_rev) if primary_rev else None,
                "content": json.dumps(content),
                "search_text": plain_style(" ".join(p.quote for p in items), max_len=4000) or None,
                "now": now,
            },
        )
        conn.execute(
            text("UPDATE transcription_job SET state = 'done' WHERE capture_id = :cid"),
            {"cid": capture_id},
        )
        return content

    stored = run_idempotent_effect(database_url, f"review:apply:{capture_id}", _do)

    # The reply must not differ from the jobs: the code builds the facts from the
    # stored items, the model may only phrase them, and a phrasing that drops a
    # change or a candidate is replaced by the plain version the code writes.
    facts = _build_reply_facts(stored, database_url)
    clean_reply = (
        plain_style(reply_text)
        if _model_reply_consistent(facts, reply_text)
        else _render_plain_reply(facts)
    )
    if audio_problem and audio_problem.get("message"):
        prob = plain_style(str(audio_problem["message"]))
        if prob.lower() not in clean_reply.lower():
            clean_reply = f"{clean_reply} Note on audio: {prob}"
    project_id: uuid.UUID | None = None
    for item in stored.get("items", []):
        if item.get("project_id"):
            project_id = uuid.UUID(item["project_id"])
            break
    create_director_message(
        database_url,
        effect_key=f"review:reply:{capture_id}",
        message_id=reply_msg_id,
        project_id=project_id,
        body_text=clean_reply,
        # The dock reads the reply back per capture (GET /api/captures/{id}
        # "reply"): a review session's answer belongs to the recording.
        capture_id=capture_id,
    )
    stored["reply_text"] = clean_reply
    stored["reply_facts"] = facts
    return stored


def _scene_for(scenes: list[dict[str, Any]], video_at_ms: int) -> str | None:
    for sc in scenes:
        try:
            start = int(sc.get("start_ms", 0))
            end = int(sc.get("end_ms", 0))
        except (TypeError, ValueError):
            continue
        if start <= video_at_ms < end:
            title = str(sc.get("title") or "").strip()
            return title or None
    return None


def _load_candidate_titles(database_url: str, candidate_ids: list[str]) -> dict[str, str]:
    if not candidate_ids:
        return {}
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rows = conn.execute(
            text("SELECT id, title FROM candidate WHERE id = ANY(CAST(:ids AS uuid[]))"),
            {"ids": [uuid.UUID(c) for c in candidate_ids]},
        ).mappings()
        return {str(r["id"]): str(r["title"]) for r in rows}


def _build_reply_facts(stored: dict[str, Any], database_url: str) -> dict[str, Any]:
    """The facts of the reply, built from the STORED items and jobs (not the model).

    Per candidate with a job: its changes and what it keeps. Plus the items whose
    video could not be resolved (ask which video was meant) and the questions with
    their grounded answers.
    """
    items = stored.get("items", [])
    jobs = stored.get("jobs", [])
    job_cand_ids = [str(j.get("candidate_id")) for j in jobs if j.get("candidate_id")]
    titles = _load_candidate_titles(database_url, job_cand_ids)
    active = [it for it in items if not it.get("withdrawn")]
    candidates: list[dict[str, Any]] = []
    for job in jobs:
        cand = str(job.get("candidate_id"))
        changes = [
            it["quote"]
            for it in active
            if it.get("kind") == "change_request" and it.get("candidate_id") == cand
        ]
        kept = [
            it["quote"]
            for it in active
            if it.get("kind") == "praise" and it.get("candidate_id") == cand
        ]
        candidates.append(
            {
                "candidate_id": cand,
                "title": titles.get(cand) or "that video",
                "changes": changes,
                "kept": kept,
            }
        )
    which_video = [
        it["quote"]
        for it in active
        if it.get("kind") == "change_request" and not it.get("candidate_id")
    ]
    questions = [
        {"quote": it["quote"], "answer": it.get("answer", "")}
        for it in active
        if it.get("kind") == "question"
    ]
    return {"candidates": candidates, "which_video": which_video, "questions": questions}


def _quoted(quote: str) -> str:
    """The quote without its closing punctuation: the sentence adds one (seen: "stretch.'.")."""
    return "'" + quote.strip().rstrip(".!;,: ") + "'"


def _render_plain_reply(facts: dict[str, Any]) -> str:
    """The reply the code writes from the facts; always consistent with the jobs."""
    parts: list[str] = []
    for cand in facts["candidates"]:
        seg = f"For {cand['title']}: "
        if cand["changes"]:
            seg += "I will change " + "; ".join(_quoted(q) for q in cand["changes"]) + "."
        if cand["kept"]:
            seg += " I will keep " + "; ".join(_quoted(q) for q in cand["kept"]) + "."
        parts.append(seg)
    if facts["which_video"]:
        parts.append(
            "I could not tell which video you meant for "
            + "; ".join(f"'{q}'" for q in facts["which_video"])
            + ". Which video did you mean?"
        )
    for q in facts["questions"]:
        if q["answer"].strip():
            parts.append(q["answer"].strip())
        else:
            parts.append(f"On '{q['quote']}': the video's script and notes do not explain that.")
    if not parts:
        return "Recorded your review notes."
    return " ".join(parts)


def _model_reply_consistent(facts: dict[str, Any], model_reply: str) -> bool:
    """True when the model's phrasing names every change under its candidate.

    Each change must appear in the reply at or after its candidate's title (so it
    reads as belonging to that video), and every job candidate's title must
    appear. If anything is dropped or moved under the wrong video, the code's
    plain version is used instead.
    """
    if not model_reply.strip():
        return False
    lc = model_reply.casefold()
    title_positions: list[tuple[dict[str, Any], int]] = []
    for cand in facts["candidates"]:
        pos = lc.find(cand["title"].casefold())
        if pos < 0:
            return False
        title_positions.append((cand, pos))
    for cand, pos in title_positions:
        for q in cand["changes"]:
            qpos = lc.find(q.casefold())
            if qpos < 0:
                qpos = lc.find(q.casefold()[:40])
            if qpos < 0 or qpos < pos:
                return False
    if facts.get("which_video") and "which video" not in lc:
        return False
    return True
