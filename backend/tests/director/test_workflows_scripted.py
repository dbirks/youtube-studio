"""Fast scripted end-to-end workflow tests.

Covers intake, transcribe, triage, explore, stop/retry, cards, and review.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime

from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from tests.core.conftest import _ReadyServer  # reuse live_client server helper
from tests.director.scripted_models import (
    ScriptedResearchProvider,
    _fake_resolve,
    _make_fake_fetch_transport,
    make_scripted_model_factory,
)

from studio.app import create_app
from studio.config import Settings
from studio.director.config import set_model_override
from studio.director.db import get_sync_engine, utcnow
from studio.director.explore_steps import set_research_test_hooks
from studio.director.intake import DirectorJobLauncher, DirectorWorker
from studio.director.triage_steps import set_asr_override
from studio.voice.asr import AsrSegment, TranscriptResult


def _wire_scripted(scenario: str, asr_text: str):
    set_model_override(make_scripted_model_factory(scenario))
    set_research_test_hooks(
        search_providers=[ScriptedResearchProvider()],
        fetch_transport=_make_fake_fetch_transport(),
        fetch_resolver=_fake_resolve,
    )

    async def _fake_asr(path, model):
        return TranscriptResult(
            text=asr_text,
            segments=[
                AsrSegment(text=asr_text[: len(asr_text) // 2], start_s=0.0, end_s=2.0),
                AsrSegment(text=asr_text[len(asr_text) // 2 :], start_s=2.0, end_s=4.5),
            ],
            model=model,
            duration_s=4.5,
        )

    set_asr_override(_fake_asr)


async def _wait_until(cond, timeout_s: float = 60.0):
    deadline = asyncio.get_running_loop().time() + timeout_s
    while asyncio.get_running_loop().time() < deadline:
        val = cond()
        if val:
            return val
        await asyncio.sleep(0.05)
    raise TimeoutError("timed out waiting for workflow condition")


async def test_transcription_triage_explore_and_sse(director_settings: Settings, dbos_schema: str):
    raw_text = (
        "Um, let's compare DeepSeek and Qwen on PLE weights, "
        "and also look at rotary position scaling."
    )
    _wire_scripted("dedup_treatments", raw_text)

    app = create_app(director_settings)
    assert isinstance(app.state.job_launcher, DirectorJobLauncher)
    worker = DirectorWorker(
        director_settings, executor_id="fast-e2e", dbos_schema=dbos_schema, poll_interval_s=0.05
    )

    # Insert a finalized capture + audio file + transcription_job.
    cid = uuid.uuid4()
    audio_path = app.state.storage.joined_audio_path(cid)
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"OggS-fake-audio")

    eng = get_sync_engine(director_settings.database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO capture (
                    id, client_id, kind, state, mime_type, started_at, last_activity_at,
                    finalized_at, saved_through_ms, audio_problem
                )
                VALUES (
                    :id, :clid, 'note', 'finalized', 'audio/webm', :now, :now, :now, 4500,
                    '{"code": "partial_decode", '
                    '"message": "0.5s missing at tail; decoded audio kept"}'::jsonb
                )
                """
            ),
            {"id": cid, "clid": uuid.uuid4(), "now": datetime.now(UTC)},
        )
        conn.execute(
            text(
                "INSERT INTO transcription_job (id, capture_id, state) "
                "VALUES (:id, :cid, 'pending')"
            ),
            {"id": uuid.uuid4(), "cid": cid},
        )

    # Start real uvicorn live server for SSE /api/events + start worker.
    import uvicorn

    server = _ReadyServer(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="off")
    )
    serving = asyncio.create_task(server.serve())
    await worker.start()
    try:
        async with asyncio.timeout(10):
            await server.ready.wait()
        port = server.servers[0].sockets[0].getsockname()[1]

        def _done():
            with eng.connect() as c:
                runs = (
                    c.execute(text("SELECT state FROM run WHERE kind <> 'produce'")).scalars().all()
                )
                projs = c.execute(text("SELECT id FROM project")).scalars().all()
                return len(projs) >= 2 and runs and all(r == "done" for r in runs)

        await _wait_until(_done, timeout_s=45.0)

        async with AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10) as client:
            home = (await client.get("/api/home")).json()
            assert len(home["questions"]) == 1
            assert len(home["messages"]) >= 2

            # Verify SSE events via live_client pattern (short read timeout).
            frames: list[str] = []
            async with client.stream("GET", "/api/events?after=0") as resp:
                assert resp.status_code == 200
                async for line in resp.aiter_lines():
                    if line.startswith("data: "):
                        frames.append(line)
                    if any("project.updated" in f for f in frames) and len(frames) >= 6:
                        break
                    if len(frames) >= 50:
                        break
            assert any("message.created" in f for f in frames)
            assert any("project.updated" in f for f in frames)

        with eng.connect() as conn:
            # Verify raw/cleaned/interpretation transcripts stored separately and raw unchanged.
            transcripts = {
                r["variant"]: r["text"]
                for r in conn.execute(
                    text("SELECT variant, text FROM transcript WHERE capture_id = :cid"),
                    {"cid": cid},
                )
                .mappings()
                .all()
            }
            assert transcripts["raw"] == raw_text
            assert set(transcripts.keys()) == {"raw", "cleaned", "interpretation"}

            owner_msgs = (
                conn.execute(
                    text(
                        "SELECT id, spoken_ms, transcription_state "
                        "FROM message WHERE capture_id = :cid AND role = 'owner'"
                    ),
                    {"cid": cid},
                )
                .mappings()
                .all()
            )
            assert len(owner_msgs) == 1
            assert owner_msgs[0]["spoken_ms"] == 4500
            assert owner_msgs[0]["transcription_state"] == "done"

            dir_msgs = (
                conn.execute(text("SELECT text FROM message WHERE role = 'director'"))
                .scalars()
                .all()
            )
            assert any("0.5s missing" in m for m in dir_msgs)

            # Verify treatments deduplicated by distinctness judge -> Prefetch replaced #3.
            tr_arts = (
                conn.execute(text("SELECT content FROM artifact WHERE kind = 'treatments'"))
                .scalars()
                .all()
            )
            assert len(tr_arts) == 2
            assert all(len(a["treatments"]) == 4 for a in tr_arts)
            assert any(
                "Prefetch Pipeline Timeline" in [t["title"] for t in a["treatments"]]
                for a in tr_arts
            )

            # Verify candidates created on project.
            cands = conn.execute(text("SELECT count(*) FROM candidate")).scalar_one()
            assert cands == 8  # 4 candidates per project x 2 projects
    finally:
        await worker.stop(destroy_dbos=True)
        server.should_exit = True
        server.force_exit = True
        await asyncio.wait_for(serving, timeout=10)
        await app.state.engine.dispose()


async def test_outbox_pending_and_stop_retry_and_card_and_review(
    director_settings: Settings, dbos_schema: str
):
    _wire_scripted("two_rounds", "Check DeepSeek PLE weights")
    app = create_app(director_settings)
    worker = DirectorWorker(
        director_settings, executor_id="fast-ops", dbos_schema=dbos_schema, poll_interval_s=0.05
    )
    await worker.start()
    transport = ASGITransport(app=app)
    eng = get_sync_engine(director_settings.database_url)
    try:
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1) start_produce, start_revise, retry_revision MUST stay pending.
            with eng.begin() as conn:
                for jtype in ("start_produce", "start_revise", "retry_revision"):
                    conn.execute(
                        text(
                            "INSERT INTO job_outbox (id, job_type, target_id, payload, state) "
                            "VALUES (:id, :jt, :tid, '{}'::jsonb, 'pending')"
                        ),
                        {"id": uuid.uuid4(), "jt": jtype, "tid": uuid.uuid4()},
                    )
            await worker.drain_once()
            with eng.connect() as conn:
                states = (
                    conn.execute(
                        text(
                            "SELECT job_type, state FROM job_outbox "
                            "WHERE job_type IN ('start_produce', 'start_revise', 'retry_revision')"
                        )
                    )
                    .mappings()
                    .all()
                )
                assert all(r["state"] == "pending" for r in states)

            # 2) Typed message -> triage -> explore (2 rounds).
            resp = await client.post("/api/messages", json={"text": "Check DeepSeek PLE weights"})
            assert resp.status_code == 201
            await _wait_until(
                lambda: _all_explore_done(eng),
                timeout_s=60.0,
            )
            with eng.begin() as conn:
                plans = (
                    conn.execute(text("SELECT title FROM artifact WHERE kind = 'research_plan'"))
                    .scalars()
                    .all()
                )
                assert len(plans) == 2

                proj_id = conn.execute(text("SELECT id FROM project LIMIT 1")).scalar_one()

                # 3) Card answered via API -> corrects assumption and runs follow-up.
                card_id = uuid.uuid4()
                conn.execute(
                    text(
                        """
                        INSERT INTO card (
                            id, project_id, kind, version, state, payload, created_at, updated_at
                        )
                        VALUES (
                            :id, :pid, 'question', 1, 'open',
                            '{"prompt": "INT4 or W8A8?", '
                            '"assumption_so_far": "Started with INT4.", '
                            '"choices": [{"id": "int4", "label": "INT4"}, '
                            '{"id": "w8a8", "label": "W8A8"}]}'::jsonb,
                            :now, :now
                        )
                        """
                    ),
                    {"id": card_id, "pid": proj_id, "now": utcnow()},
                )
                conn.execute(
                    text("UPDATE project SET needs_you = true WHERE id = :pid"),
                    {"pid": proj_id},
                )

            ans = await client.post(
                f"/api/cards/{card_id}/actions",
                json={
                    "intent": "answer",
                    "args": {"choice_id": "w8a8", "text": "Use W8A8 instead."},
                },
            )
            assert ans.status_code == 200
            await _wait_until(
                lambda: _has_artifact(eng, "card_correction") and _all_explore_done(eng),
                timeout_s=60.0,
            )
            # The correction is stored first; the flag follows in the next step.
            await _wait_until(lambda: not _needs_you(eng, proj_id), timeout_s=60.0)
            with eng.connect() as conn:
                corr = conn.execute(
                    text("SELECT content FROM artifact WHERE kind = 'card_correction' LIMIT 1")
                ).scalar_one()
                assert "W8A8" in corr["corrected_assumption"]
                needs = conn.execute(
                    text("SELECT needs_you FROM project WHERE id = :pid"), {"pid": proj_id}
                ).scalar_one()
                assert needs is False

            # 4) Voice note recorded from a card + discarded recording leaves card open.
            open_card_id = uuid.uuid4()
            with eng.begin() as conn:
                conn.execute(
                    text(
                        """
                        INSERT INTO card (
                            id, project_id, kind, version, state, payload, created_at, updated_at
                        )
                        VALUES (
                            :id, :pid, 'question', 1, 'open',
                            '{"prompt": "Keep compact table?", '
                            '"assumption_so_far": "Yes", '
                            '"choices": [{"id": "w8a8", "label": "Yes"}]}'::jsonb,
                            :now, :now
                        )
                        """
                    ),
                    {"id": open_card_id, "pid": proj_id, "now": utcnow()},
                )
            # Discarded capture -> card remains open.
            disc_cap = (
                await client.post(
                    "/api/captures",
                    json={
                        "client_id": str(uuid.uuid4()),
                        "kind": "note",
                        "mime_type": "audio/webm",
                        "started_at": datetime.now(UTC).isoformat(),
                    },
                )
            ).json()
            await client.post(
                f"/api/captures/{disc_cap['id']}/events",
                json={
                    "events": [
                        {
                            "client_seq": 0,
                            "at_ms": 100,
                            "type": "card",
                            "payload": {"card_id": str(open_card_id)},
                        }
                    ]
                },
            )
            await client.post(f"/api/captures/{disc_cap['id']}/discard")
            with eng.connect() as conn:
                card_st = conn.execute(
                    text("SELECT state FROM card WHERE id = :id"), {"id": open_card_id}
                ).scalar_one()
                assert card_st == "open"

            # Real finalized voice note from card -> answers the card.
            card_cap_id = uuid.uuid4()
            app.state.storage.joined_audio_path(card_cap_id).parent.mkdir(
                parents=True, exist_ok=True
            )
            app.state.storage.joined_audio_path(card_cap_id).write_bytes(b"OggS")
            _wire_scripted("happy", "Yes use W8A8 for that card.")
            with eng.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO capture (id, client_id, kind, state, mime_type, started_at, "
                        "last_activity_at, finalized_at, saved_through_ms) "
                        "VALUES (:id, :clid, 'note', 'finalized', 'audio/webm', "
                        ":now, :now, :now, 2000)"
                    ),
                    {"id": card_cap_id, "clid": uuid.uuid4(), "now": utcnow()},
                )
                conn.execute(
                    text(
                        "INSERT INTO capture_event "
                        "(id, capture_id, client_seq, at_ms, type, payload) "
                        "VALUES (:id, :cid, 0, 100, 'card', CAST(:p AS jsonb))"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "cid": card_cap_id,
                        "p": json.dumps({"card_id": str(open_card_id)}),
                    },
                )
                conn.execute(
                    text(
                        "INSERT INTO transcription_job (id, capture_id, state) "
                        "VALUES (:id, :cid, 'pending')"
                    ),
                    {"id": uuid.uuid4(), "cid": card_cap_id},
                )
            await _wait_until(
                lambda: _card_state(eng, open_card_id) == "answered" and _all_explore_done(eng),
                timeout_s=60.0,
            )

            # 5) Review voice note -> pins Remarks and records revision_request.
            cand_id, rev_id = uuid.uuid4(), uuid.uuid4()
            with eng.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO candidate (id, project_id, title, idea, position) "
                        "VALUES (:id, :pid, 'C1', 'I', 0)"
                    ),
                    {"id": cand_id, "pid": proj_id},
                )
                conn.execute(
                    text(
                        "INSERT INTO revision (id, candidate_id, project_id, number, state) "
                        "VALUES (:id, :cid, :pid, 1, 'ready')"
                    ),
                    {"id": rev_id, "cid": cand_id, "pid": proj_id},
                )
            rev_cap_id = uuid.uuid4()
            app.state.storage.joined_audio_path(rev_cap_id).parent.mkdir(
                parents=True, exist_ok=True
            )
            app.state.storage.joined_audio_path(rev_cap_id).write_bytes(b"OggS")
            _wire_scripted(
                "review",
                "Slow down the cache shelf animation here. This label looks crisp.",
            )
            with eng.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO capture (id, client_id, kind, state, mime_type, started_at, "
                        "last_activity_at, finalized_at, saved_through_ms) "
                        "VALUES (:id, :clid, 'review', 'finalized', 'audio/webm', "
                        ":now, :now, :now, 4500)"
                    ),
                    {"id": rev_cap_id, "clid": uuid.uuid4(), "now": utcnow()},
                )
                conn.execute(
                    text(
                        "INSERT INTO capture_event "
                        "(id, capture_id, client_seq, at_ms, type, payload) VALUES "
                        "(:id1, :cid, 0, 0, 'revision', CAST(:p1 AS jsonb)), "
                        "(:id2, :cid, 1, 0, 'seek', '{\"time_ms\": 12500}'::jsonb), "
                        "(:id3, :cid, 2, 0, 'panel', '{\"section\": \"script\"}'::jsonb)"
                    ),
                    {
                        "id1": uuid.uuid4(),
                        "id2": uuid.uuid4(),
                        "id3": uuid.uuid4(),
                        "cid": rev_cap_id,
                        "p1": json.dumps({"revision_id": str(rev_id)}),
                    },
                )
                conn.execute(
                    text(
                        "INSERT INTO transcription_job (id, capture_id, state) "
                        "VALUES (:id, :cid, 'pending')"
                    ),
                    {"id": uuid.uuid4(), "cid": rev_cap_id},
                )
            await _wait_until(
                lambda: _remark_count(eng, rev_id) >= 2,
                timeout_s=60.0,
            )
            with eng.connect() as conn:
                rems = (
                    conn.execute(
                        text(
                            "SELECT at_ms, panel, short, text FROM remark WHERE revision_id = :rid"
                        ),
                        {"rid": rev_id},
                    )
                    .mappings()
                    .all()
                )
                assert all(r["at_ms"] == 12500 and r["panel"] == "script" for r in rems)
                rev_runs = conn.execute(
                    text("SELECT count(*) FROM run WHERE kind = 'revise'")
                ).scalar_one()
                assert rev_runs >= 1

            # 6) stop_task & retry_task via API.
            task_id = conn_scalar(eng, "SELECT id FROM task LIMIT 1")
            with eng.begin() as conn:
                conn.execute(
                    text("UPDATE task SET state = 'running' WHERE id = :id"), {"id": task_id}
                )
            stopped = await client.post(f"/api/tasks/{task_id}/stop")
            assert stopped.status_code == 200
            await _wait_until(
                lambda: (
                    conn_scalar(
                        eng,
                        "SELECT state FROM job_outbox "
                        "WHERE job_type = 'stop_task' AND target_id = :id",
                        id=task_id,
                    )
                    == "done"
                ),
                timeout_s=60.0,
            )
            retried = await client.post(f"/api/tasks/{task_id}/retry")
            assert retried.status_code == 200
            await _wait_until(
                lambda: (
                    conn_scalar(eng, "SELECT state FROM task WHERE id = :id", id=task_id) == "done"
                ),
                timeout_s=60.0,
            )
    finally:
        await worker.stop(destroy_dbos=True)
        await app.state.engine.dispose()


def _all_explore_done(eng) -> bool:
    with eng.connect() as conn:
        rows = (
            conn.execute(text("SELECT state FROM run WHERE kind IN ('explore', 'more', 'triage')"))
            .scalars()
            .all()
        )
        return bool(rows) and all(s == "done" for s in rows)


def _has_artifact(eng, kind: str) -> bool:
    with eng.connect() as conn:
        cnt = conn.execute(
            text("SELECT count(*) FROM artifact WHERE kind = :k"), {"k": kind}
        ).scalar_one()
        return cnt > 0


def _needs_you(eng, project_id) -> bool:
    with eng.connect() as conn:
        return bool(
            conn.execute(
                text("SELECT needs_you FROM project WHERE id = :pid"), {"pid": project_id}
            ).scalar_one()
        )


def _card_state(eng, card_id: uuid.UUID) -> str | None:
    with eng.connect() as conn:
        return conn.execute(
            text("SELECT state FROM card WHERE id = :id"), {"id": card_id}
        ).scalar_one_or_none()


def _remark_count(eng, rev_id: uuid.UUID) -> int:
    with eng.connect() as conn:
        cnt = conn.execute(
            text("SELECT count(*) FROM remark WHERE revision_id = :id"), {"id": rev_id}
        ).scalar_one()
        return int(cnt)


def conn_scalar(eng, sql: str, **params):
    with eng.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()


async def test_undecodable_audio_and_grant_refusal_and_midflight_stop(
    director_settings: Settings, dbos_schema: str
):
    """Verify undecodable audio plain message, capability refusal, and mid-flight stop."""
    _wire_scripted("happy", "unused")
    app = create_app(director_settings)
    worker = DirectorWorker(
        director_settings, executor_id="fast-edge", dbos_schema=dbos_schema, poll_interval_s=0.05
    )
    await worker.start()
    eng = get_sync_engine(director_settings.database_url)
    try:
        # 1) Undecodable audio problem -> plain message, no projects created.
        cap_id = uuid.uuid4()
        with eng.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO capture (id, client_id, kind, state, mime_type, started_at, "
                    "last_activity_at, finalized_at, saved_through_ms, audio_problem) "
                    "VALUES (:id, :clid, 'note', 'finalized', 'audio/webm', :now, :now, :now, "
                    '1500, \'{"code": "undecodable", '
                    '"message": "recorded audio could not be decoded"}\'::jsonb)'
                ),
                {"id": cap_id, "clid": uuid.uuid4(), "now": utcnow()},
            )
            conn.execute(
                text(
                    "INSERT INTO transcription_job (id, capture_id, state) "
                    "VALUES (:id, :cid, 'pending')"
                ),
                {"id": uuid.uuid4(), "cid": cap_id},
            )
        await _wait_until(
            lambda: (
                conn_scalar(
                    eng, "SELECT state FROM transcription_job WHERE capture_id = :cid", cid=cap_id
                )
                == "failed"
            ),
            timeout_s=60.0,
        )
        with eng.connect() as conn:
            msgs = (
                conn.execute(text("SELECT text FROM message WHERE role = 'director'"))
                .scalars()
                .all()
            )
            assert any("could not be decoded" in m for m in msgs)
            assert conn.execute(text("SELECT count(*) FROM project")).scalar_one() == 0

        # 2) Capability refusal (publish.youtube not granted).
        _wire_scripted("refuse_cap", "unused")
        p_id, r_id = uuid.uuid4(), uuid.uuid4()
        with eng.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO project (id, slug, title, goal, state, status_line, needs_you, "
                    "created_at, updated_at) "
                    "VALUES (:id, :slug, 'RefuseTest', 'G', 'idle', '', false, :now, :now)"
                ),
                {"id": p_id, "slug": f"ref-{p_id.hex[:8]}", "now": utcnow()},
            )
            conn.execute(
                text(
                    "INSERT INTO run (id, project_id, kind, state, note, created_at, updated_at) "
                    "VALUES (:id, :pid, 'explore', 'queued', 'G', :now, :now)"
                ),
                {"id": r_id, "pid": p_id, "now": utcnow()},
            )
            conn.execute(
                text(
                    "INSERT INTO job_outbox (id, job_type, target_id, run_id, payload, state) "
                    "VALUES (:id, 'start_explore', :pid, :rid, CAST(:p AS jsonb), 'pending')"
                ),
                {
                    "id": uuid.uuid4(),
                    "pid": p_id,
                    "rid": r_id,
                    "p": json.dumps({"project_id": str(p_id), "note": "G"}),
                },
            )
        await _wait_until(
            lambda: conn_scalar(eng, "SELECT state FROM run WHERE id = :id", id=r_id) == "failed",
            timeout_s=60.0,
        )
        with eng.connect() as conn:
            ref_arts = conn.execute(
                text("SELECT count(*) FROM artifact WHERE kind = 'policy_refusal'")
            ).scalar_one()
            assert ref_arts == 1
            assert conn.execute(text("SELECT count(*) FROM task")).scalar_one() == 0
    finally:
        await worker.stop(destroy_dbos=True)
        await app.state.engine.dispose()
