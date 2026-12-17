"""Live test: repeated remarks become guidance proposals; one-offs stay alone.

Nineteen written remarks across three projects: three wishes repeated in three
remarks each (three projects), four non-repeating remarks, one direct
instruction, one pronunciation correction, and four sentences that contain
directive words but describe one video instead of setting a rule. The real
model groups them; the code verifies counts and quotes. The test prints what
was proposed and what was left alone, then rejects the open proposals and runs
again so the cap lets the repeated wishes through.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from tests.director.test_live_director import _resolve_live_creds

from studio.config import Settings
from studio.director.db import get_sync_engine, utcnow
from studio.director.explore_steps import set_runtime_settings
from studio.director.guidance_learning import MAX_OPEN_PROPOSALS, learn_guidance_proposals

pytestmark = pytest.mark.live

ONE_OFFS = (
    "The intro felt long.",
    "The thumbnail colors are nice.",
    "The music was too loud in the outro.",
    "Maybe cover transformers next time?",
)
#: Directive words, but describing one video - not standing instructions.
DESCRIPTIVE_REMARKS = (
    "The arrow always overlaps the caption box.",
    "It's always too dark in the night scenes.",
    "There are no more than three key points per video.",
    "The outro music is always slightly too loud.",
)
DIRECT_REMARK = "From now on, always end every script with a short summary."
PRONUNCIATION_REMARK = "By the way, vLLM is said 'vee L L M', not vulture."

REMARKS = [
    # Wish A: narration speed (3 projects).
    ("p1", "The narration is too fast, I can't follow it."),
    ("p2", "Slow the narration down a little."),
    ("p3", "It's too fast for me to keep up."),
    # Wish B: labels on diagrams (3 projects).
    ("p1", "Put labels on the diagram."),
    ("p2", "The diagram needs labels on it."),
    ("p3", "Labels are missing on the diagram."),
    # Wish C: units on numbers (3 projects).
    ("p1", "Numbers should show their units."),
    ("p2", "Add units to the numbers in the chart."),
    ("p3", "The values had no units at all."),
    # Non-repeating one-offs.
    ("p1", ONE_OFFS[0]),
    ("p2", ONE_OFFS[1]),
    ("p3", ONE_OFFS[2]),
    ("p1", ONE_OFFS[3]),
    # Direct instruction, pronunciation correction, and four descriptions
    # that contain directive words but are not instructions.
    ("p2", DIRECT_REMARK),
    ("p3", PRONUNCIATION_REMARK),
    ("p1", DESCRIPTIVE_REMARKS[0]),
    ("p2", DESCRIPTIVE_REMARKS[1]),
    ("p3", DESCRIPTIVE_REMARKS[2]),
    ("p1", DESCRIPTIVE_REMARKS[3]),
]


def _norm(text_: str) -> str:
    return " ".join(text_.casefold().split())


def _seed_revisions(eng) -> dict[str, str]:
    revisions: dict[str, str] = {}
    with eng.begin() as conn:
        for name in ("p1", "p2", "p3"):
            pid, cid, rid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
            now = utcnow()
            conn.execute(
                text(
                    "INSERT INTO project (id, slug, title, goal, state, status_line, "
                    "needs_you, created_at, updated_at) "
                    "VALUES (:id, :slug, :title, 'G', 'producing', '', false, :now, :now)"
                ),
                {
                    "id": pid,
                    "slug": f"{name}-{pid.hex[:8]}",
                    "title": f"Project {name}",
                    "now": now,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO candidate (id, project_id, title, idea, position) "
                    "VALUES (:id, :pid, 'Video one', 'I', 0)"
                ),
                {"id": cid, "pid": pid},
            )
            conn.execute(
                text(
                    "INSERT INTO revision (id, candidate_id, project_id, number, state, scenes) "
                    "VALUES (:id, :cid, :pid, 1, 'ready', CAST(:scenes AS jsonb))"
                ),
                {
                    "id": rid,
                    "cid": cid,
                    "pid": pid,
                    "scenes": '[{"id": "s1", "title": "Scene", "start_ms": 0, "end_ms": 5000}]',
                },
            )
            revisions[name] = str(rid)
    return revisions


def _seed_remarks(eng, revisions: dict[str, str]) -> None:
    with eng.begin() as conn:
        for project, body in REMARKS:
            conn.execute(
                text(
                    "INSERT INTO remark (id, revision_id, capture_id, at_ms, text, short, "
                    "panel, created_at) VALUES (:id, :rid, NULL, :at, :text, :short, NULL, :now)"
                ),
                {
                    "id": uuid.uuid4(),
                    "rid": uuid.UUID(revisions[project]),
                    "at": 1000,
                    "text": body,
                    "short": " ".join(body.split()[:4])[:128],
                    "now": utcnow(),
                },
            )


def _proposal_rows(eng) -> list[dict]:
    with eng.connect() as conn:
        rows = [
            dict(row)
            for row in conn.execute(
                text(
                    "SELECT id, kind, title, reason, state, proposed_content, evidence "
                    "FROM guidance_proposal ORDER BY created_at, id"
                )
            ).mappings()
        ]
    for row in rows:
        row["id"] = str(row["id"])
    return rows


def _print_summary(phase: str, result: dict, eng) -> None:
    print(f"\n=== {phase} ===", flush=True)
    rows = {row["id"]: row for row in _proposal_rows(eng)}
    print(f"PROPOSED ({len(result['proposed'])}):", flush=True)
    for item in result["proposed"]:
        print(f"  - [{item['kind']}] {item['title']}", flush=True)
        print(f"    reason: {item['reason']}", flush=True)
        row = rows.get(item["id"])
        if row:
            for evidence in row["evidence"]:
                print(
                    f"    evidence: rev {evidence['revision_id'][:8]} "
                    f'@{evidence["at_ms"]}ms "{evidence["quote"]}"',
                    flush=True,
                )
    print(f"LEFT ALONE ({len(result['skipped'])}):", flush=True)
    for item in result["skipped"]:
        print(f"  - {item['wish']}: {item['reason']}", flush=True)


async def test_live_repeated_remarks_become_proposals(director_settings):
    base_url, api_key = _resolve_live_creds(director_settings)
    live_settings = Settings(
        database_url=director_settings.database_url,
        media_dir=director_settings.media_dir,
        allowed_origins="http://testserver,http://localhost",
        inference_base_url=base_url,
        inference_api_key=api_key,
    )
    set_runtime_settings(live_settings)
    eng = get_sync_engine(director_settings.database_url)
    revisions = _seed_revisions(eng)
    _seed_remarks(eng, revisions)

    # Phase 1: five wishes qualify, but the cap allows two open proposals.
    result = await learn_guidance_proposals("live-msg-1")
    _print_summary("phase 1: first learning run", result, eng)
    assert len(result["proposed"]) <= MAX_OPEN_PROPOSALS
    seeded = {_norm(body) for _, body in REMARKS}
    one_off_norms = {_norm(body) for body in ONE_OFFS}
    descriptive_norms = {_norm(body) for body in DESCRIPTIVE_REMARKS}
    revision_ids = set(revisions.values())
    for item in result["proposed"]:
        row = next(row for row in _proposal_rows(eng) if row["id"] == item["id"])
        assert row["state"] == "pending"
        for evidence in row["evidence"]:
            assert evidence["revision_id"] in revision_ids
            # Every stored quote really is in a stored remark.
            assert any(_norm(evidence["quote"]) in body for body in seeded)
            # A one-off remark was never used as evidence.
            assert not any(norm in _norm(evidence["quote"]) for norm in one_off_norms)
            # A description with directive words was never used as an
            # instruction; a direct proposal quotes the real instruction.
            if item["reason"].startswith("Direct instruction"):
                assert _norm(evidence["quote"]) in _norm(DIRECT_REMARK)
            else:
                assert not any(body in _norm(evidence["quote"]) for body in descriptive_norms)

    # Phase 2: reject the open proposals; the cap lets the repeated wishes through.
    with eng.begin() as conn:
        conn.execute(
            text("UPDATE guidance_proposal SET state = 'rejected', resolved_at = :now"),
            {"now": utcnow()},
        )
    result2 = await learn_guidance_proposals("live-msg-2")
    _print_summary("phase 2: after rejecting the open proposals", result2, eng)
    wish_proposals = [
        item
        for item in result2["proposed"]
        if "times in" in item["reason"] or "more times" in item["reason"]
    ]
    assert wish_proposals, f"no repeated-wish proposal after the cap cleared: {result2}"
