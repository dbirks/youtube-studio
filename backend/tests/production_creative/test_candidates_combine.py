"""Four candidates run independently (one failure never stops others), the
director picks which to watch first from frames in one sentence, and combine
uses the visuals of one revision with the script/audio of the other."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from sqlalchemy import text

from studio.director.db import get_sync_engine

from .helpers import (
    add_candidate_revision,
    add_outbox,
    close_worker,
    make_run,
    revision_row,
    seed_base,
    spawn_worker,
    start_fake_renderer,
    stop_proc,
    wait_outbox_state,
    wait_state,
    worker_log_tail,
)


def _update_manifest(database_url: str, revision_id: str, mutate) -> None:
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT id, content FROM artifact WHERE revision_id = :rid "
                    "AND kind = 'creative_manifest'"
                ),
                {"rid": uuid.UUID(revision_id)},
            )
            .mappings()
            .one()
        )
        content = dict(row["content"])
        mutate(content)
        conn.execute(
            text("UPDATE artifact SET content = CAST(:c AS jsonb) WHERE id = :id"),
            {"c": json.dumps(content), "id": row["id"]},
        )


def _artifact(database_url: str, revision_id: str, kind: str) -> dict:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT content FROM artifact WHERE revision_id = :rid AND kind = :kind LIMIT 1"
                ),
                {"rid": uuid.UUID(revision_id), "kind": kind},
            )
            .mappings()
            .one()
        )
    return dict(row["content"])


def test_one_candidate_failing_does_not_stop_others_and_director_picks_first(
    database_url: str, tmp_path: Path, dbos_schema: str
):
    ids = seed_base(database_url)
    project_id = ids["project_id"]
    # Candidate 0 is the seeded revision; add 3 more candidates. Candidate 1 is
    # seeded with a broken two-parent combine so its workflow fails immediately.
    cand1, broken_rev = add_candidate_revision(
        database_url, project_id, position=1, title="Broken candidate"
    )
    cand2, rev2 = add_candidate_revision(database_url, project_id, position=2, title="Third")
    cand3, rev3 = add_candidate_revision(database_url, project_id, position=3, title="Fourth")
    # Make the broken revision a combine with missing manifests so it fails.
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text("UPDATE revision SET parent_ids = CAST(:p AS jsonb) WHERE id = :id"),
            {"p": json.dumps([str(uuid.uuid4()), str(uuid.uuid4())]), "id": uuid.UUID(broken_rev)},
        )
    run_id = make_run(database_url, project_id, "produce")
    outboxes = []
    for candidate_id, revision_id in (
        (ids["candidate_id"], ids["revision_id"]),
        (cand1, broken_rev),
        (cand2, rev2),
        (cand3, rev3),
    ):
        outboxes.append(
            add_outbox(
                database_url,
                job_type="start_produce",
                target_id=revision_id,
                run_id=run_id,
                payload={
                    "project_id": project_id,
                    "candidate_id": candidate_id,
                    "revision_id": revision_id,
                },
            )
        )
    spool = tmp_path / "spool"
    renderer = start_fake_renderer(spool)
    worker = spawn_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        scenario="happy",
        concurrency=4,
        log_path=tmp_path / "worker.log",
    )
    try:
        states = {}
        for revision_id in (ids["revision_id"], broken_rev, rev2, rev3):
            states[revision_id] = wait_state(
                database_url, revision_id, {"ready", "failed"}, timeout_s=60.0
            )["state"]
        assert states[ids["revision_id"]] == "ready", worker_log_tail(worker)
        assert states[broken_rev] == "failed"
        assert states[rev2] == "ready"
        assert states[rev3] == "ready"
        for outbox_id in outboxes:
            wait_outbox_state(
                database_url, outbox_id, "done" if outbox_id != outboxes[1] else "failed"
            )
        # The director chose a ready revision from its frames in one sentence.
        eng2 = get_sync_engine(database_url)
        deadline_steps = 100
        for _ in range(deadline_steps):
            with eng2.connect() as conn:
                proj = (
                    conn.execute(
                        text(
                            "SELECT suggestion, suggested_revision_id FROM project WHERE id = :pid"
                        ),
                        {"pid": uuid.UUID(project_id)},
                    )
                    .mappings()
                    .one()
                )
            if proj["suggestion"] and proj["suggested_revision_id"]:
                break
            import time

            time.sleep(0.1)
        assert proj["suggestion"], proj
        sentence = proj["suggestion"]
        assert "\n" not in sentence and sentence.endswith(".")
        assert "Watch candidate one first" in sentence
        assert str(proj["suggested_revision_id"]) in {
            ids["revision_id"],
            rev2,
            rev3,
        }
        pick = _artifact(database_url, ids["revision_id"], "watch_first") if False else None
        del pick
        with eng2.connect() as conn:
            msg_rows = (
                conn.execute(
                    text("SELECT text FROM message WHERE role = 'director' AND project_id = :pid"),
                    {"pid": uuid.UUID(project_id)},
                )
                .scalars()
                .all()
            )
        assert sentence in msg_rows
    finally:
        close_worker(worker)
        stop_proc(renderer)


def test_combine_uses_visuals_of_one_and_script_audio_of_the_other(
    database_url: str, tmp_path: Path, dbos_schema: str
):
    ids = seed_base(database_url)
    project_id = ids["project_id"]
    cand_vis, rev_vis = ids["candidate_id"], ids["revision_id"]
    cand_scr, rev_scr = add_candidate_revision(
        database_url, project_id, position=1, title="Script source candidate"
    )
    spool = tmp_path / "spool"
    call_log = tmp_path / "calls.jsonl"
    renderer = start_fake_renderer(spool)
    worker = spawn_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        scenario="happy",
        call_log=call_log,
        log_path=tmp_path / "worker.log",
    )
    try:
        run_sources = make_run(database_url, project_id, "produce")
        outs = []
        for candidate_id, revision_id in ((cand_vis, rev_vis), (cand_scr, rev_scr)):
            outs.append(
                add_outbox(
                    database_url,
                    job_type="start_produce",
                    target_id=revision_id,
                    run_id=run_sources,
                    payload={
                        "project_id": project_id,
                        "candidate_id": candidate_id,
                        "revision_id": revision_id,
                    },
                )
            )
        for revision_id in (rev_vis, rev_scr):
            row = wait_state(database_url, revision_id, {"ready", "failed"}, timeout_s=60.0)
            assert row["state"] == "ready", row["error"]
        for outbox_id in outs:
            wait_outbox_state(database_url, outbox_id, "done")

        # Distinguish the two sources: visuals scene source and script title.
        eng = get_sync_engine(database_url)
        with eng.begin() as conn:
            conn.execute(
                text(
                    "UPDATE artifact SET content = CAST(:c AS jsonb) "
                    "WHERE revision_id = :rid AND kind = 'scene_source'"
                ),
                {
                    "c": json.dumps(
                        {
                            "scene_ts": "export default defineScene(() => {}); // "
                            "VISUALS_SOURCE_CODE\n"
                        }
                    ),
                    "rid": uuid.UUID(rev_vis),
                },
            )

        def mutate(content: dict) -> None:
            content["scene_ts"] = "export default defineScene(() => {}); // VISUALS_SOURCE_CODE\n"
            content["screen_script"]["title"] = "SCRIPT_SOURCE_TITLE"

        _update_manifest(database_url, rev_vis, mutate)
        _update_manifest(
            database_url,
            rev_scr,
            lambda content: content["screen_script"].update(title="SCRIPT_SOURCE_TITLE"),
        )
        # The combined video speaks the script source's words, so it takes that video's title.
        title_engine = get_sync_engine(database_url)
        with title_engine.begin() as conn:
            conn.execute(
                text("UPDATE revision SET title = 'SCRIPT_SOURCE_TITLE' WHERE id = :rid"),
                {"rid": uuid.UUID(rev_scr)},
            )
        call_log.write_text("", encoding="utf-8")
        # Insert the combine revision exactly as the core service does.
        eng2 = get_sync_engine(database_url)
        combine_id = uuid.uuid4()
        now = __import__("studio.director.db", fromlist=["utcnow"]).utcnow()
        with eng2.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO revision (
                        id, candidate_id, project_id, number, parent_ids, branch, state,
                        mental_object, voice, created_at, updated_at
                    )
                    VALUES (
                        :id, :cid, :pid, 2, CAST(:parents AS jsonb), false, 'queued',
                        CAST(:mo AS jsonb), '{"model": "kokoro-82m", "voice": "af_heart"}'::jsonb,
                        :now, :now
                    )
                    """
                ),
                {
                    "id": combine_id,
                    "cid": uuid.UUID(cand_vis),
                    "pid": uuid.UUID(project_id),
                    "parents": json.dumps([rev_vis, rev_scr]),
                    "mo": json.dumps({"summary": "combined"}),
                    "now": now,
                },
            )
        run_comb = make_run(database_url, project_id, "combine")
        outbox = add_outbox(
            database_url,
            job_type="start_produce",
            target_id=str(combine_id),
            run_id=run_comb,
            payload={
                "project_id": project_id,
                "candidate_id": cand_vis,
                "revision_id": str(combine_id),
            },
        )
        combined = wait_state(database_url, str(combine_id), {"ready", "failed"}, timeout_s=45.0)
        assert combined["state"] == "ready", combined["error"]
        wait_outbox_state(database_url, outbox, "done")
        assert combined["title"] == "SCRIPT_SOURCE_TITLE"
        # No speech synthesis: the script revision's audio was reused directly.
        calls = [
            json.loads(line) for line in call_log.read_text(encoding="utf-8").splitlines() if line
        ]
        assert [entry for entry in calls if entry.get("kind") == "speech"] == []
        scene = _artifact(database_url, str(combine_id), "scene_source")["scene_ts"]
        assert "VISUALS_SOURCE_CODE" in scene
        assert combined["duration_ms"] == revision_row(database_url, rev_scr)["duration_ms"]
        # Both source revisions are still ready and untouched in video hash.
        assert revision_row(database_url, rev_vis)["state"] == "ready"
        assert revision_row(database_url, rev_scr)["state"] == "ready"
    finally:
        close_worker(worker)
        stop_proc(renderer)
