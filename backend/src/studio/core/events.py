"""Append-only event ledger with gapless seq and LISTEN/NOTIFY SSE streaming."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import psycopg
from fastapi import Request
from sqlalchemy import Connection, Engine, insert, select, text
from sqlalchemy import event as sa_event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from studio.core.models import EVENT_NAMES, Event

#: Fixed 64-bit key for pg_advisory_xact_lock serializing seq assignment.
EVENT_SEQ_LOCK_ID = 748291038472910

#: Postgres LISTEN/NOTIFY channel waking SSE readers on commit.
EVENT_CHANNEL = "studio_events"

_BATCH_SIZE = 500


_PENDING = "studio_pending_events"


def record(conn: Connection, name: str, project_id: uuid.UUID | None, entity_id: uuid.UUID) -> None:
    """Report *name* when *conn*'s transaction commits; a rollback reports nothing.

    Numbering takes one lock shared by all writers. Taken in the middle of a transaction it
    deadlocks with rows another writer holds, so events are numbered last, just before commit.
    """
    if name not in EVENT_NAMES:
        raise ValueError(f"unsupported event name: {name}")
    conn.info.setdefault(_PENDING, []).append(
        {
            "name": name,
            "project_id": project_id,
            "entity_id": entity_id,
            "created_at": datetime.now(UTC),
        }
    )


@sa_event.listens_for(Engine, "commit")
def _write_pending(conn: Connection) -> None:
    """Give the transaction's events gapless numbers: a higher one is never visible first."""
    pending = conn.info.pop(_PENDING, None)
    if not pending:
        return
    conn.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": EVENT_SEQ_LOCK_ID})
    last = int(conn.execute(text("SELECT COALESCE(MAX(seq), 0) FROM event")).scalar_one())
    rows = [{"seq": last + n, **row} for n, row in enumerate(pending, start=1)]
    conn.execute(insert(Event), rows)
    conn.execute(
        text("SELECT pg_notify(:channel, :payload)"),
        {"channel": EVENT_CHANNEL, "payload": str(rows[-1]["seq"])},
    )


@sa_event.listens_for(Engine, "rollback")
def _drop_pending(conn: Connection) -> None:
    conn.info.pop(_PENDING, None)


async def append(
    session: AsyncSession,
    name: str,
    project_id: uuid.UUID | None,
    entity_id: uuid.UUID,
) -> None:
    """Report an event with the caller's transaction (see :func:`record`)."""
    conn = (await session.connection()).sync_connection
    assert conn is not None
    record(conn, name, project_id, entity_id)


def format_sse_event(ev: Event) -> str:
    """Format an Event row as an AG-UI CUSTOM SSE frame."""
    payload = {
        "type": "CUSTOM",
        "name": ev.name,
        "value": {
            "seq": ev.seq,
            "project_id": str(ev.project_id) if ev.project_id is not None else None,
            "id": str(ev.entity_id),
        },
    }
    return f"id: {ev.seq}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"


def _psycopg_dsn(database_url: str) -> str:
    if database_url.startswith("postgresql+psycopg://"):
        return "postgresql://" + database_url.removeprefix("postgresql+psycopg://")
    return database_url


async def stream_events(
    request: Request,
    session_factory: async_sessionmaker[AsyncSession],
    database_url: str,
    after_seq: int,
    heartbeat_s: float = 15.0,
) -> AsyncIterator[str]:
    """Yield SSE frames starting strictly after after_seq, waking via LISTEN/NOTIFY."""
    cursor = max(0, after_seq)
    dsn = _psycopg_dsn(database_url)
    conn = await psycopg.AsyncConnection.connect(dsn, autocommit=True)
    try:
        await conn.execute(f"LISTEN {EVENT_CHANNEL}")
        while True:
            async with session_factory() as session:
                rows = (
                    (
                        await session.execute(
                            select(Event)
                            .where(Event.seq > cursor)
                            .order_by(Event.seq.asc())
                            .limit(_BATCH_SIZE)
                        )
                    )
                    .scalars()
                    .all()
                )
            if rows:
                for row in rows:
                    cursor = row.seq
                    yield format_sse_event(row)
                if len(rows) == _BATCH_SIZE:
                    continue

            if await request.is_disconnected():
                break

            got_notify = False
            async for _ in conn.notifies(timeout=heartbeat_s, stop_after=1):
                got_notify = True
            if await request.is_disconnected():
                break
            if not got_notify:
                yield ": heartbeat\n\n"
    except asyncio.CancelledError:
        return
    finally:
        try:
            await conn.close()
        except Exception:  # noqa: BLE001 - clean disconnect even if socket closed
            pass
