"""Event ledger concurrency, gapless cursor replay, SSE, and append-only tests."""

import asyncio
import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from studio.core import events
from studio.db import make_engine, make_session_factory


async def test_concurrent_20_writers_and_cursor_reconnect(database_url, live_client):
    engine = make_engine(database_url)
    factory = make_session_factory(engine)
    total_writers = 20
    observed_seqs: list[int] = []
    writer_done = asyncio.Event()

    async def writer(idx: int) -> int:
        async with factory() as session:
            async with session.begin():
                ev = await events.append(
                    session,
                    "task.updated",
                    None,
                    uuid.UUID(int=idx + 1),
                )
                return ev.seq

    async def reader() -> None:
        cursor = 0
        # Reconnect in batches until all 20 events are read via cursor
        while len(observed_seqs) < total_writers:
            async with live_client.stream("GET", f"/api/events?after={cursor}") as resp:
                assert resp.status_code == 200
                async for line in resp.aiter_lines():
                    if line.startswith("data: "):
                        payload = json.loads(line.removeprefix("data: "))
                        assert payload["type"] == "CUSTOM"
                        seq = payload["value"]["seq"]
                        # Never a gap or repeat
                        assert seq == (observed_seqs[-1] + 1 if observed_seqs else 1)
                        observed_seqs.append(seq)
                        cursor = seq
                        # Force a reconnect mid-stream after 7 events
                        if len(observed_seqs) in (7, 14) or len(observed_seqs) >= total_writers:
                            break
            if writer_done.is_set() and len(observed_seqs) >= total_writers:
                break

    try:
        reader_task = asyncio.create_task(reader())
        results = await asyncio.gather(*(writer(i) for i in range(total_writers)))
        writer_done.set()
        await asyncio.wait_for(reader_task, timeout=10.0)
        assert sorted(results) == list(range(1, total_writers + 1))
        assert observed_seqs == list(range(1, total_writers + 1))
    finally:
        await engine.dispose()


async def test_sse_last_event_id_and_heartbeat(database_url, live_client):
    engine = make_engine(database_url)
    factory = make_session_factory(engine)
    try:
        async with factory() as session:
            async with session.begin():
                await events.append(session, "message.created", None, uuid.uuid4())
                await events.append(session, "project.updated", None, uuid.uuid4())
                await events.append(session, "card.updated", None, uuid.uuid4())

        seen_ids: list[int] = []
        seen_heartbeat = False
        async with live_client.stream(
            "GET",
            "/api/events?after=0",
            headers={"Last-Event-ID": "1"},
        ) as resp:
            assert resp.status_code == 200
            async for line in resp.aiter_lines():
                if line.startswith("id: "):
                    seen_ids.append(int(line.removeprefix("id: ")))
                elif line == ": heartbeat":
                    seen_heartbeat = True
                    break

        assert seen_ids == [2, 3]
        assert seen_heartbeat is True
    finally:
        await engine.dispose()


async def test_event_invalid_cursor_and_append_only_trigger(core_client, db_session):
    bad = await core_client.get("/api/events", headers={"Last-Event-ID": "abc"})
    assert bad.status_code == 422

    ev = await events.append(db_session, "capture.updated", None, uuid.uuid4())
    seq = ev.seq
    await db_session.commit()

    with pytest.raises(DBAPIError):
        await db_session.execute(
            text("UPDATE event SET name = 'task.updated' WHERE seq = :s"), {"s": seq}
        )
    await db_session.rollback()

    with pytest.raises(DBAPIError):
        await db_session.execute(text("DELETE FROM event WHERE seq = :s"), {"s": seq})
    await db_session.rollback()
