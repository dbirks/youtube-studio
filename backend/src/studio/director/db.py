"""Sync DB helpers, idempotent side-effect ledger, and gapless event appends."""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import Connection

from studio.core.events import EVENT_CHANNEL, EVENT_SEQ_LOCK_ID
from studio.core.models import EVENT_NAMES
from studio.director.config import sqlalchemy_sync_url

#: Fixed UUIDv5 namespace for deterministic director entity IDs.
DIRECTOR_NS = uuid.UUID("7f3b6a2c-9c41-4e7b-9d8a-1b4c2e5f8012")

_ENGINE_LOCK = threading.Lock()
_ENGINES: dict[str, Engine] = {}
_INIT_DONE: set[str] = set()


def det_uuid(label: str) -> uuid.UUID:
    """Deterministic UUIDv5 from a stable readable key."""
    return uuid.uuid5(DIRECTOR_NS, label)


def utcnow() -> datetime:
    return datetime.now(UTC)


def get_sync_engine(database_url: str) -> Engine:
    url = sqlalchemy_sync_url(database_url)
    with _ENGINE_LOCK:
        eng = _ENGINES.get(url)
        if eng is None:
            eng = create_engine(url, pool_pre_ping=True, pool_size=8, max_overflow=8)
            _ENGINES[url] = eng
        return eng


def dispose_engines() -> None:
    """Dispose cached sync engines (used in test teardown)."""
    with _ENGINE_LOCK:
        for eng in _ENGINES.values():
            eng.dispose()
        _ENGINES.clear()
        _INIT_DONE.clear()


def ensure_director_tables(database_url: str) -> None:
    """Ensure director_effect idempotency table exists."""
    url = sqlalchemy_sync_url(database_url)
    if url in _INIT_DONE:
        return
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS director_effect (
                    key TEXT PRIMARY KEY,
                    result JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
        )
    _INIT_DONE.add(url)


def append_event_sync(
    conn: Connection,
    name: str,
    project_id: uuid.UUID | None,
    entity_id: uuid.UUID,
) -> int:
    """Append an event in *conn*'s transaction with gapless monotonic seq."""
    if name not in EVENT_NAMES:
        raise ValueError(f"unsupported event name: {name}")
    conn.execute(
        text("SELECT pg_advisory_xact_lock(:lock_id)"),
        {"lock_id": EVENT_SEQ_LOCK_ID},
    )
    max_seq = conn.execute(text("SELECT COALESCE(MAX(seq), 0) FROM event")).scalar_one()
    next_seq = int(max_seq) + 1
    conn.execute(
        text(
            """
            INSERT INTO event (seq, name, project_id, entity_id, created_at)
            VALUES (:seq, :name, :project_id, :entity_id, :created_at)
            """
        ),
        {
            "seq": next_seq,
            "name": name,
            "project_id": project_id,
            "entity_id": entity_id,
            "created_at": utcnow(),
        },
    )
    conn.execute(
        text("SELECT pg_notify(:channel, :payload)"),
        {"channel": EVENT_CHANNEL, "payload": str(next_seq)},
    )
    return next_seq


def run_idempotent_effect(
    database_url: str,
    effect_key: str,
    fn: Callable[[Connection], dict[str, Any]],
) -> dict[str, Any]:
    """Run *fn* inside a single transaction at most once for *effect_key*."""
    ensure_director_tables(database_url)
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        inserted = conn.execute(
            text(
                """
                INSERT INTO director_effect (key, result)
                VALUES (:k, '{}'::jsonb)
                ON CONFLICT (key) DO NOTHING
                RETURNING key
                """
            ),
            {"k": effect_key},
        ).scalar_one_or_none()
        if inserted is None:
            row = conn.execute(
                text("SELECT result FROM director_effect WHERE key = :k"),
                {"k": effect_key},
            ).scalar_one()
            return dict(row or {})
        result = fn(conn)
        conn.execute(
            text("UPDATE director_effect SET result = CAST(:res AS jsonb) WHERE key = :k"),
            {"k": effect_key, "res": json.dumps(result)},
        )
        return result
