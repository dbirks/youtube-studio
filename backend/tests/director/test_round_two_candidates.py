"""Round two on a project makes new videos instead of renaming the old ones.

Seen live 2026-12-19 ("Lookup tables in DeepSeek and Qwen models"): a second
research note overwrote the first round's candidates (ids keyed by project +
position only), Home showed the produced videos under the new treatments'
titles, and the handoff queued nothing for the new round. These tests pin the
fix: candidates belong to the research run that wrote them, one note produces
at most four new videos across its sibling runs, the handoff waits for the
siblings, a restarted sweep never duplicates, and migration 0012 repairs the
seeded broken state.
"""

from __future__ import annotations

import importlib.util
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import text
from tests.production_creative.helpers import utcnow

from studio.config import Settings
from studio.director.db import det_uuid, get_sync_engine
from studio.director.explore_steps import (
    set_runtime_settings,
    step_persist_explore_outputs,
)
from studio.director.policy import plain_style
from studio.director.production_intake import (
    PRODUCING_LINE,
    READY_LINE,
    WAITING_LINE,
    _candidate_idea,
    sweep_research_handoffs,
)

MENTAL_OBJECT = {
    "summary": "A lookup table feeds selected layers.",
    "mechanism": "Keys hash into rows; rows gate into chosen layers.",
    "picture": "A layer stack with side shelves fed by hashed packets.",
    "maps_to": ["order -> shard family"],
    "breaks_at": ["collisions reuse rows"],
    "viewer_can_predict": ["which layer reads which row"],
}


def _treatments(prefix: str, count: int = 4) -> list[dict]:
    return [
        {
            "title": f"{prefix} {i}",
            "mental_model": f"{prefix} model {i}",
            "spatial_representation": f"{prefix} picture {i}",
            "what_moves_and_why": f"{prefix} movement {i}",
            "where_it_breaks": f"{prefix} breakdown {i}",
            "viewer_can_predict": f"{prefix} prediction {i}",
        }
        for i in range(count)
    ]


def _synth(treatments: list[dict]) -> str:
    brief = {
        "claims": [{"text": "The table reads rows for selected layers."}],
        "mental_object": MENTAL_OBJECT,
        "treatments": treatments,
        "summary_reply": "Four ways to picture the lookup.",
    }
    return json.dumps({"brief": brief, "treatments": treatments, "judge_history": []})


def _seed_project(
    database_url: str, *, state: str = "researching", status_line: str = "Starting research"
) -> uuid.UUID:
    pid = uuid.uuid4()
    now = utcnow()
    with get_sync_engine(database_url).begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project (id, slug, title, goal, state, status_line, "
                "created_at, updated_at) VALUES (:id, :slug, 'Lookup tables', 'Explain them', "
                ":state, :line, :now, :now)"
            ),
            {
                "id": pid,
                "slug": f"round2-{pid.hex[:8]}",
                "state": state,
                "line": status_line,
                "now": now,
            },
        )
    return pid


def _seed_run(
    database_url: str,
    pid: uuid.UUID,
    *,
    kind: str,
    state: str,
    note: str,
    minutes_ago: int,
) -> uuid.UUID:
    rid = uuid.uuid4()
    now = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    with get_sync_engine(database_url).begin() as conn:
        conn.execute(
            text(
                "INSERT INTO run (id, project_id, kind, state, note, created_at, updated_at) "
                "VALUES (:id, :pid, :kind, :state, :note, :now, :now)"
            ),
            {"id": rid, "pid": pid, "kind": kind, "state": state, "note": note, "now": now},
        )
    return rid


def _rows(database_url: str, sql: str, **params):
    with get_sync_engine(database_url).connect() as conn:
        return [dict(row) for row in conn.execute(text(sql), params).mappings().all()]


def _candidates(database_url: str, pid: uuid.UUID) -> list[dict]:
    return _rows(
        database_url,
        "SELECT id, title, idea, position FROM candidate WHERE project_id = :pid "
        "ORDER BY position ASC, created_at ASC",
        pid=pid,
    )


def _seed_revision(database_url: str, pid: uuid.UUID, cid: uuid.UUID, title: str) -> None:
    now = utcnow()
    with get_sync_engine(database_url).begin() as conn:
        conn.execute(
            text(
                "INSERT INTO revision (id, candidate_id, project_id, number, parent_ids, "
                "branch, state, progress, detail, title, created_at, updated_at) "
                "VALUES (:id, :cid, :pid, 1, '[]'::jsonb, false, 'ready', 1.0, '', :title, "
                ":now, :now)"
            ),
            {
                "id": det_uuid(f"produce-rev:{cid}:1"),
                "cid": cid,
                "pid": pid,
                "title": title,
                "now": now,
            },
        )


def _effect_result(database_url: str, key: str) -> dict | None:
    rows = _rows(database_url, "SELECT result FROM director_effect WHERE key = :k", k=key)
    return dict(rows[0]["result"]) if rows else None


async def test_round_two_writes_new_candidates_and_keeps_round_one(
    database_url: str, director_settings: Settings
) -> None:
    """Round 1 then round 2 on one project: 4 + 4 candidates, the old titles
    unchanged, the new candidates scoped to their run and positioned after."""
    set_runtime_settings(director_settings)
    pid = _seed_project(database_url, state="researching", status_line="Starting research")
    r1 = _seed_run(
        database_url, pid, kind="explore", state="running", note="First note", minutes_ago=60
    )
    await step_persist_explore_outputs(str(pid), str(r1), None, _synth(_treatments("First")), "[]")

    rows = _candidates(database_url, pid)
    assert [r["position"] for r in rows] == [0, 1, 2, 3]
    # The project's first research run keeps the legacy id scheme.
    assert [str(r["id"]) for r in rows] == [
        str(det_uuid(f"candidate:{pid}:{pos}")) for pos in range(4)
    ]
    assert [r["title"] for r in rows] == [f"First {i}" for i in range(4)]
    old_ideas = [r["idea"] for r in rows]
    # Round one was produced: every candidate carries its video.
    for row in rows:
        _seed_revision(database_url, pid, row["id"], str(row["title"]))

    r2 = _seed_run(
        database_url,
        pid,
        kind="more",
        state="running",
        note="Second, deeper pass please",
        minutes_ago=10,
    )
    await step_persist_explore_outputs(str(pid), str(r2), None, _synth(_treatments("Second")), "[]")

    rows = _candidates(database_url, pid)
    assert len(rows) == 8
    kept = [row for row in rows if row["position"] < 4]
    assert [row["title"] for row in kept] == [f"First {i}" for i in range(4)]
    assert [row["idea"] for row in kept] == old_ideas
    new = [row for row in rows if row["position"] >= 4]
    assert [row["position"] for row in new] == [4, 5, 6, 7]
    assert [str(row["id"]) for row in new] == [
        str(det_uuid(f"candidate:{pid}:{r2}:{pos}")) for pos in range(4)
    ]
    assert [row["title"] for row in new] == [f"Second {i}" for i in range(4)]
    # The run's candidate ids are stored for the handoff to read.
    stored = _effect_result(database_url, f"candidates:{r2}")
    assert stored is not None
    assert stored["candidate_ids"] == [str(row["id"]) for row in new]
    assert stored["positions"] == [4, 5, 6, 7]
    # Round one's candidates still carry exactly their one revision.
    for pos in range(4):
        cid = det_uuid(f"candidate:{pid}:{pos}")
        revs = _rows(database_url, "SELECT id FROM revision WHERE candidate_id = :cid", cid=cid)
        assert len(revs) == 1


NOTE = "A second, deeper pass on the lookup tables"


def _count(database_url: str, sql: str, **params) -> int:
    with get_sync_engine(database_url).connect() as conn:
        return int(conn.execute(text(sql), params).scalar_one())


R2_TITLES = [
    "Deeper pass: the stack",
    "Deeper pass: the conveyor",
    "Deeper pass: the routing",
    "Deeper pass: the blocks",
]
R3_TITLES = [
    "deeper pass: THE STACK ",  # near-duplicate of R2's first title
    "Deeper pass: the conveyor, closer",
    "Deeper pass: the routing, closer",
    "Deeper pass: the blocks, closer",
]


def _treatments_with_titles(titles: list[str]) -> list[dict]:
    treatments = _treatments("x")
    for treatment, title in zip(treatments, titles, strict=True):
        treatment["title"] = title
    return treatments


async def test_three_sibling_runs_one_handoff_of_four(
    database_url: str, director_settings: Settings
) -> None:
    """One note started three research runs (one failed): the handoff takes
    the finished siblings' treatments round-robin and queues at most four
    videos, dropping the near-duplicate title."""
    set_runtime_settings(director_settings)
    pid = _seed_project(database_url, state="idle", status_line=READY_LINE)
    r1 = _seed_run(database_url, pid, kind="more", state="failed", note=NOTE, minutes_ago=30)
    r2 = _seed_run(database_url, pid, kind="more", state="running", note=NOTE, minutes_ago=20)
    r3 = _seed_run(database_url, pid, kind="more", state="running", note=NOTE, minutes_ago=10)
    await step_persist_explore_outputs(
        str(pid), str(r2), None, _synth(_treatments_with_titles(R2_TITLES)), "[]"
    )
    await step_persist_explore_outputs(
        str(pid), str(r3), None, _synth(_treatments_with_titles(R3_TITLES)), "[]"
    )

    assert sweep_research_handoffs(database_url) == 1

    # Round-robin in run creation order, the duplicate title dropped: the
    # picks are r2[0], r2[1], r3[1], r2[2] - never more than four.
    expected = {
        str(det_uuid(f"candidate:{pid}:{r2}:0")),
        str(det_uuid(f"candidate:{pid}:{r2}:1")),
        str(det_uuid(f"candidate:{pid}:{r3}:1")),
        str(det_uuid(f"candidate:{pid}:{r2}:2")),
    }
    rev_rows = _rows(
        database_url,
        "SELECT candidate_id, title FROM revision WHERE project_id = :pid",
        pid=pid,
    )
    assert {str(row["candidate_id"]) for row in rev_rows} == expected
    assert {row["title"] for row in rev_rows} == {
        R2_TITLES[0],
        R2_TITLES[1],
        R3_TITLES[1],
        R2_TITLES[2],
    }
    assert (
        _count(
            database_url,
            "SELECT count(*) FROM job_outbox WHERE job_type = 'start_produce'",
        )
        == 4
    )
    # Every candidate of both runs still exists; only the picks got videos.
    assert (
        _count(database_url, "SELECT count(*) FROM candidate WHERE project_id = :pid", pid=pid) == 8
    )
    # The failed sibling is never handed off; the second finished run finds
    # its picks already queued and queues nothing.
    assert _effect_result(database_url, f"produce_handoff:{r2}") is not None
    assert _effect_result(database_url, f"produce_handoff:{r2}")["created"] == 4
    assert _effect_result(database_url, f"produce_handoff:{r3}")["created"] == 0
    assert _effect_result(database_url, f"produce_handoff:{r1}") is None
    project = _rows(database_url, "SELECT state, status_line FROM project WHERE id = :pid", pid=pid)
    assert project[0]["state"] == "producing"
    assert project[0]["status_line"] == PRODUCING_LINE
    # A second sweep changes nothing.
    assert sweep_research_handoffs(database_url) == 0
    assert (
        _count(
            database_url,
            "SELECT count(*) FROM job_outbox WHERE job_type = 'start_produce'",
        )
        == 4
    )


async def test_handoff_waits_for_the_other_research_on_this_note(
    database_url: str, director_settings: Settings
) -> None:
    """While a sibling run of the same note is still going, nothing is
    queued and the project says it is waiting for the other research."""
    set_runtime_settings(director_settings)
    pid = _seed_project(database_url, state="idle", status_line=READY_LINE)
    r1 = _seed_run(database_url, pid, kind="explore", state="running", note=NOTE, minutes_ago=30)
    r2 = _seed_run(database_url, pid, kind="more", state="running", note=NOTE, minutes_ago=10)
    await step_persist_explore_outputs(
        str(pid),
        str(r1),
        None,
        _synth(_treatments_with_titles([f"Round one {i}" for i in range(4)])),
        "[]",
    )

    assert sweep_research_handoffs(database_url) == 0
    assert _effect_result(database_url, f"produce_handoff:{r1}") is None
    project = _rows(database_url, "SELECT status_line FROM project WHERE id = :pid", pid=pid)
    assert project[0]["status_line"] == WAITING_LINE

    await step_persist_explore_outputs(
        str(pid),
        str(r2),
        None,
        _synth(_treatments_with_titles([f"Round two {i}" for i in range(4)])),
        "[]",
    )
    assert sweep_research_handoffs(database_url) == 1
    # Two treatments from each finished sibling, in run creation order.
    expected = {str(det_uuid(f"candidate:{pid}:{pos}")) for pos in range(2)} | {
        str(det_uuid(f"candidate:{pid}:{r2}:0")),
        str(det_uuid(f"candidate:{pid}:{r2}:1")),
    }
    rev_rows = _rows(
        database_url, "SELECT candidate_id FROM revision WHERE project_id = :pid", pid=pid
    )
    assert {str(row["candidate_id"]) for row in rev_rows} == expected
    project = _rows(database_url, "SELECT state, status_line FROM project WHERE id = :pid", pid=pid)
    assert project[0]["state"] == "producing"
    assert project[0]["status_line"] == PRODUCING_LINE


async def test_restarted_sweep_never_duplicates_the_handoff(
    database_url: str, director_settings: Settings
) -> None:
    """A worker killed mid-handoff leaves at most the committed transaction;
    a restarted sweep re-runs the handoffs and still queues each video once."""
    set_runtime_settings(director_settings)
    pid = _seed_project(database_url, state="idle", status_line=READY_LINE)
    r1 = _seed_run(database_url, pid, kind="more", state="running", note=NOTE, minutes_ago=20)
    r2 = _seed_run(database_url, pid, kind="more", state="running", note=NOTE, minutes_ago=10)
    await step_persist_explore_outputs(
        str(pid),
        str(r1),
        None,
        _synth(_treatments_with_titles([f"Round one {i}" for i in range(4)])),
        "[]",
    )
    await step_persist_explore_outputs(
        str(pid),
        str(r2),
        None,
        _synth(_treatments_with_titles([f"Round two {i}" for i in range(4)])),
        "[]",
    )
    assert sweep_research_handoffs(database_url) == 1
    # Simulate a restart that lost the handoff markers: the sweep runs the
    # handoffs again and converges on the same deterministic ids.
    with get_sync_engine(database_url).begin() as conn:
        conn.execute(text("DELETE FROM director_effect WHERE key LIKE 'produce_handoff:%'"))
    assert sweep_research_handoffs(database_url) == 0
    assert (
        _count(database_url, "SELECT count(*) FROM revision WHERE project_id = :pid", pid=pid) == 4
    )
    assert (
        _count(
            database_url,
            "SELECT count(*) FROM job_outbox WHERE job_type = 'start_produce'",
        )
        == 4
    )
    doubled = _count(
        database_url,
        "SELECT count(*) FROM (SELECT candidate_id FROM revision WHERE project_id = :pid "
        "GROUP BY candidate_id HAVING count(*) > 1) t",
        pid=pid,
    )
    assert doubled == 0


MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "migrations"
    / "versions"
    / "0012_round_two_candidate_repair.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_0012", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_repair(database_url: str) -> None:
    """Run the migration's upgrade against the test database (its op proxy
    only needs get_bind, the same pattern the 0010 repair test uses)."""
    module = _load_migration()
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        module.op = SimpleNamespace(get_bind=lambda: conn)
        module.upgrade()


def _seed_collision(database_url: str) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """The live state after the bug: round one produced four videos, round
    two overwrote their candidates' words, and the handoff queued nothing."""
    pid = uuid.uuid4()
    r1 = uuid.uuid4()
    r2 = uuid.uuid4()
    now = datetime.now(UTC)
    t1 = _treatments("First")
    t2 = _treatments("Second")
    legacy_ids = [str(det_uuid(f"candidate:{pid}:{pos}")) for pos in range(4)]
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project (id, slug, title, goal, state, status_line, "
                "created_at, updated_at) VALUES (:id, :slug, 'Lookup tables', 'Explain them', "
                "'producing', :line, :now, :now)"
            ),
            {"id": pid, "slug": f"collision-{pid.hex[:8]}", "line": PRODUCING_LINE, "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO run (id, project_id, kind, state, note, created_at, updated_at) "
                "VALUES (:id, :pid, 'explore', 'done', 'First note', :created, :created)"
            ),
            {"id": r1, "pid": pid, "created": now - timedelta(minutes=60)},
        )
        conn.execute(
            text(
                "INSERT INTO run (id, project_id, kind, state, note, created_at, updated_at) "
                "VALUES (:id, :pid, 'more', 'done', 'Second, deeper pass', :created, :created)"
            ),
            {"id": r2, "pid": pid, "created": now - timedelta(minutes=10)},
        )
        for rid, treatments, minutes in ((r1, t1, 59), (r2, t2, 9)):
            conn.execute(
                text(
                    "INSERT INTO artifact (id, project_id, run_id, kind, title, mime_type, "
                    "content, search_text, created_at) VALUES (:id, :pid, :rid, 'treatments', "
                    "'Four treatments', 'application/json', CAST(:content AS jsonb), '', :created)"
                ),
                {
                    "id": det_uuid(f"treatments:{rid}"),
                    "pid": pid,
                    "rid": rid,
                    "content": json.dumps({"treatments": treatments}),
                    "created": now - timedelta(minutes=minutes),
                },
            )
        for pos in range(4):
            cid = det_uuid(f"candidate:{pid}:{pos}")
            conn.execute(
                text(
                    "INSERT INTO candidate (id, project_id, title, idea, position, "
                    "created_at, updated_at) VALUES (:id, :pid, :title, :idea, :pos, :created, "
                    ":created)"
                ),
                {
                    "id": cid,
                    "pid": pid,
                    "title": t2[pos]["title"],  # overwritten by round two
                    "idea": plain_style(_candidate_idea(t2[pos])),
                    "pos": pos,
                    "created": now - timedelta(minutes=59),
                },
            )
            conn.execute(
                text(
                    "INSERT INTO revision (id, candidate_id, project_id, number, parent_ids, "
                    "branch, state, progress, detail, title, created_at, updated_at) "
                    "VALUES (:id, :cid, :pid, 1, '[]'::jsonb, false, 'ready', 1.0, '', :title, "
                    ":created, :created)"
                ),
                {
                    "id": det_uuid(f"produce-rev:{cid}:1"),
                    "cid": cid,
                    "pid": pid,
                    "title": t1[pos]["title"],  # the round-one video's own title
                    "created": now - timedelta(minutes=58),
                },
            )
        for key, result in (
            (f"candidates:{r1}", {"candidate_ids": legacy_ids}),
            (f"candidates:{r2}", {"candidate_ids": legacy_ids}),
            (f"produce_handoff:{r1}", {"created": 4, "run_id": str(r1), "project_id": str(pid)}),
            (f"produce_handoff:{r2}", {"created": 0, "run_id": str(r2), "project_id": str(pid)}),
        ):
            conn.execute(
                text("INSERT INTO director_effect (key, result) VALUES (:k, CAST(:res AS jsonb))"),
                {"k": key, "res": json.dumps(result)},
            )
    return pid, r1, r2


def test_migration_repairs_the_seeded_collision(
    database_url: str, director_settings: Settings
) -> None:
    """The 0012 repair: produced candidates get their round-one words back,
    the stalled handoffs are re-armed, and the sweep then produces the second
    round under the run-scoped rule. Idempotent."""
    pid, r1, r2 = _seed_collision(database_url)
    first_titles = [f"First {i}" for i in range(4)]
    second_titles = [f"Second {i}" for i in range(4)]

    _run_repair(database_url)
    rows = _candidates(database_url, pid)
    assert [row["title"] for row in rows] == first_titles
    for pos, row in enumerate(rows):
        assert row["idea"] == plain_style(_candidate_idea(_treatments("First")[pos]))
    assert _effect_result(database_url, f"produce_handoff:{r1}") == {
        "created": 4,
        "run_id": str(r1),
        "project_id": str(pid),
    }
    assert _effect_result(database_url, f"produce_handoff:{r2}") is None
    # The stale candidates results stay (the handoff ignores ids that
    # disagree with the deterministic scheme).
    assert _effect_result(database_url, f"candidates:{r2}") is not None

    # Idempotent: running the repair again changes nothing.
    _run_repair(database_url)
    rows = _candidates(database_url, pid)
    assert [row["title"] for row in rows] == first_titles
    assert (
        _count(database_url, "SELECT count(*) FROM revision WHERE project_id = :pid", pid=pid) == 4
    )

    # The sweep hands round two off under the new rule.
    set_runtime_settings(director_settings)
    assert sweep_research_handoffs(database_url) == 1
    rows = _candidates(database_url, pid)
    assert len(rows) == 8
    assert [row["title"] for row in rows[:4]] == first_titles  # round one untouched
    new = rows[4:]
    assert [row["position"] for row in new] == [4, 5, 6, 7]
    assert [str(row["id"]) for row in new] == [
        str(det_uuid(f"candidate:{pid}:{r2}:{pos}")) for pos in range(4)
    ]
    assert [row["title"] for row in new] == second_titles
    assert (
        _count(database_url, "SELECT count(*) FROM revision WHERE project_id = :pid", pid=pid) == 8
    )
    assert _effect_result(database_url, f"produce_handoff:{r2}")["created"] == 4
    # And nothing queues a second time.
    assert sweep_research_handoffs(database_url) == 0
    assert (
        _count(database_url, "SELECT count(*) FROM revision WHERE project_id = :pid", pid=pid) == 8
    )
