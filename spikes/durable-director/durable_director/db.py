"""App-side tables (separate from DBOS system tables): runs, tasks, artifacts, events."""

from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .config import DB_URL
from .contracts import ChildTaskSpec


@contextmanager
def db_conn(*, autocommit: bool = True) -> Iterator[psycopg.Connection]:
    with psycopg.connect(DB_URL, autocommit=autocommit, row_factory=dict_row) as conn:
        yield conn


APP_TABLES = (
    "dd_events",
    "dd_artifacts",
    "dd_questions",
    "dd_tasks",
    "dd_model_attempts",
    "dd_step_attempts",
    "dd_markers",
    "dd_effects_naive",
    "dd_effects_safe",
    "dd_effect_intents",
    "dd_runs",
)


def init_app_tables() -> None:
    """Drop and recreate our public-schema app tables and append-only guard."""
    with db_conn() as conn:
        conn.execute("DROP TRIGGER IF EXISTS dd_events_no_mutate ON dd_events")
        conn.execute("DROP FUNCTION IF EXISTS dd_events_append_only() CASCADE")
        for name in APP_TABLES:
            conn.execute(f"DROP TABLE IF EXISTS {name} CASCADE")
        conn.execute(
            """
            CREATE TABLE dd_runs (
                run_id text PRIMARY KEY,
                method text NOT NULL,
                parent_capabilities jsonb NOT NULL,
                next_event_seq integer NOT NULL DEFAULT 0,
                status text NOT NULL DEFAULT 'created',
                director_workflow_id text,
                app_version text,
                error text,
                created_at timestamptz DEFAULT now(),
                updated_at timestamptz DEFAULT now()
            );
            CREATE TABLE dd_tasks (
                task_id text PRIMARY KEY,
                run_id text NOT NULL,
                kind text NOT NULL,
                goal text NOT NULL,
                capabilities jsonb NOT NULL,
                deadline_ms integer NOT NULL,
                expected_artifact text NOT NULL,
                status text NOT NULL DEFAULT 'proposed',
                parent_task_id text,
                depth integer NOT NULL DEFAULT 1,
                method text,
                workflow_id text UNIQUE,
                start_ts timestamptz,
                end_ts timestamptz,
                duration_ms double precision,
                error text,
                result jsonb
            );
            CREATE TABLE dd_artifacts (
                artifact_id text PRIMARY KEY,
                run_id text NOT NULL,
                task_id text NOT NULL,
                kind text NOT NULL,
                content_hash text NOT NULL,
                content text NOT NULL,
                created_at timestamptz DEFAULT now()
            );
            CREATE TABLE dd_events (
                run_id text NOT NULL,
                seq integer NOT NULL,
                event_key text NOT NULL,
                kind text NOT NULL,
                payload jsonb NOT NULL,
                created_at timestamptz DEFAULT now(),
                PRIMARY KEY (run_id, seq),
                UNIQUE (run_id, event_key)
            );
            CREATE TABLE dd_questions (
                question_id text PRIMARY KEY,
                run_id text NOT NULL,
                task_id text,
                header text NOT NULL,
                question text NOT NULL,
                options jsonb NOT NULL,
                assumption text NOT NULL,
                status text NOT NULL DEFAULT 'pending',
                token text,
                topic text,
                workflow_id text,
                answer jsonb,
                created_at timestamptz DEFAULT now(),
                answered_at timestamptz
            );
            CREATE TABLE dd_step_attempts (
                id bigserial PRIMARY KEY,
                run_id text NOT NULL,
                workflow_id text,
                task_id text,
                step_name text NOT NULL,
                created_at timestamptz DEFAULT now()
            );
            CREATE TABLE dd_model_attempts (
                id bigserial PRIMARY KEY,
                run_id text NOT NULL,
                role text NOT NULL,
                task_kind text,
                status text NOT NULL DEFAULT 'started',
                started_at timestamptz DEFAULT now(),
                ended_at timestamptz
            );
            CREATE TABLE dd_markers (
                run_id text NOT NULL,
                name text NOT NULL,
                value jsonb,
                created_at timestamptz DEFAULT now(),
                PRIMARY KEY (run_id, name)
            );
            CREATE TABLE dd_effects_naive (
                id bigserial PRIMARY KEY,
                run_id text NOT NULL,
                task_id text,
                symbol text NOT NULL,
                attempt integer NOT NULL,
                created_at timestamptz DEFAULT now()
            );
            CREATE TABLE dd_effects_safe (
                op_key text PRIMARY KEY,
                run_id text NOT NULL,
                task_id text,
                symbol text NOT NULL,
                payload jsonb,
                created_at timestamptz DEFAULT now()
            );
            CREATE TABLE dd_effect_intents (
                op_key text PRIMARY KEY,
                run_id text NOT NULL,
                task_id text,
                symbol text NOT NULL,
                status text NOT NULL DEFAULT 'pending',
                created_at timestamptz DEFAULT now(),
                updated_at timestamptz DEFAULT now()
            );
            """
        )
        conn.execute(
            """
            CREATE FUNCTION dd_events_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'dd_events is append-only'; END $$;
            CREATE TRIGGER dd_events_no_mutate BEFORE UPDATE OR DELETE ON dd_events
            FOR EACH ROW EXECUTE FUNCTION dd_events_append_only();
            """
        )


def create_run(run_id: str, method: str, parent_caps: set[str] | frozenset[str]) -> None:
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO dd_runs(run_id, method, parent_capabilities) VALUES (%s,%s,%s)",
            (run_id, method, Jsonb(sorted(parent_caps))),
        )


def set_run_status(run_id: str, status: str, **fields: Any) -> None:
    allowed = {"error", "director_workflow_id", "app_version"}
    updates = ["status = %s", "updated_at = now()"]
    params: list[Any] = [status]
    for key, value in fields.items():
        if key not in allowed:
            raise KeyError(key)
        updates.append(f"{key} = %s")
        params.append(Jsonb(value) if isinstance(value, (dict, list)) else value)
    params.append(run_id)
    with db_conn() as conn:
        conn.execute(f"UPDATE dd_runs SET {', '.join(updates)} WHERE run_id=%s", params)


def get_run(run_id: str) -> dict[str, Any] | None:
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM dd_runs WHERE run_id=%s", (run_id,)).fetchone()
    return row


def set_marker(run_id: str, name: str, value: Any = True) -> None:
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO dd_markers(run_id,name,value) VALUES(%s,%s,%s) "
            "ON CONFLICT(run_id,name) DO UPDATE SET value=EXCLUDED.value",
            (run_id, name, Jsonb(value)),
        )


def get_marker(run_id: str, name: str) -> Any | None:
    with db_conn() as conn:
        row = conn.execute(
            "SELECT value FROM dd_markers WHERE run_id=%s AND name=%s", (run_id, name)
        ).fetchone()
    return row["value"] if row else None


def insert_task(
    run_id: str,
    spec: ChildTaskSpec,
    *,
    method: str,
    workflow_id: str | None = None,
    parent_task_id: str | None = None,
    depth: int = 1,
    status: str = "proposed",
) -> None:
    with db_conn() as conn:
        conn.execute(
            """
            INSERT INTO dd_tasks(task_id, run_id, kind, goal, capabilities, deadline_ms,
                expected_artifact, status, parent_task_id, depth, method, workflow_id)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(task_id) DO NOTHING
            """,
            (
                spec.task_id,
                run_id,
                spec.kind,
                spec.goal,
                Jsonb(spec.capabilities),
                spec.deadline_ms,
                spec.expected_artifact,
                status,
                parent_task_id,
                depth,
                method,
                workflow_id,
            ),
        )


def update_task(task_id: str, **fields: Any) -> None:
    allowed = {"status", "start_ts", "end_ts", "duration_ms", "error", "result", "workflow_id"}
    for key in fields:
        if key not in allowed:
            raise KeyError(key)
    if not fields:
        return
    cols = []
    params: list[Any] = []
    for key, value in fields.items():
        cols.append(f"{key}=%s")
        params.append(Jsonb(value) if key == "result" else value)
    params.append(task_id)
    with db_conn() as conn:
        conn.execute(f"UPDATE dd_tasks SET {', '.join(cols)} WHERE task_id=%s", params)


def list_tasks(run_id: str) -> list[dict[str, Any]]:
    with db_conn() as conn:
        return list(
            conn.execute(
                "SELECT * FROM dd_tasks WHERE run_id=%s ORDER BY task_id", (run_id,)
            ).fetchall()
        )


def get_task(task_id: str) -> dict[str, Any] | None:
    with db_conn() as conn:
        return conn.execute("SELECT * FROM dd_tasks WHERE task_id=%s", (task_id,)).fetchone()


def close_task_window(task_id: str, status: str, result: Any = None) -> None:
    with db_conn() as conn:
        conn.execute(
            """
            UPDATE dd_tasks SET status=%s,
                end_ts = COALESCE(end_ts, now()),
                duration_ms = EXTRACT(EPOCH FROM (COALESCE(end_ts, now()) - start_ts)) * 1000,
                result = COALESCE(%s, result)
            WHERE task_id=%s
            """,
            (status, Jsonb(result) if result is not None else None, task_id),
        )


def mark_task_started(task_id: str) -> None:
    with db_conn() as conn:
        conn.execute(
            "UPDATE dd_tasks SET status='running', start_ts=COALESCE(start_ts, now()) WHERE task_id=%s",
            (task_id,),
        )


def record_step_attempt(run_id: str, workflow_id: str | None, task_id: str | None, step_name: str) -> None:
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO dd_step_attempts(run_id,workflow_id,task_id,step_name) VALUES(%s,%s,%s,%s)",
            (run_id, workflow_id, task_id, step_name),
        )


def step_attempt_count(run_id: str, task_id: str | None, step_name: str) -> int:
    with db_conn() as conn:
        row = conn.execute(
            "SELECT count(*) AS n FROM dd_step_attempts WHERE run_id=%s AND task_id IS NOT DISTINCT FROM %s AND step_name=%s",
            (run_id, task_id, step_name),
        ).fetchone()
    return int(row["n"])


def step_attempt_counts(run_id: str) -> dict[str, int]:
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT step_name, count(*) AS n FROM dd_step_attempts WHERE run_id=%s GROUP BY step_name",
            (run_id,),
        ).fetchall()
    return {row["step_name"]: int(row["n"]) for row in rows}


def start_model_attempt(run_id: str, role: str, task_kind: str | None) -> int:
    with db_conn() as conn:
        row = conn.execute(
            "INSERT INTO dd_model_attempts(run_id,role,task_kind) VALUES(%s,%s,%s) RETURNING id",
            (run_id, role, task_kind),
        ).fetchone()
    return int(row["id"])


def finish_model_attempt(attempt_id: int, status: str = "done") -> None:
    with db_conn() as conn:
        conn.execute(
            "UPDATE dd_model_attempts SET status=%s, ended_at=now() WHERE id=%s",
            (status, attempt_id),
        )


def list_model_attempts(run_id: str) -> list[dict[str, Any]]:
    with db_conn() as conn:
        return list(
            conn.execute(
                "SELECT * FROM dd_model_attempts WHERE run_id=%s ORDER BY id", (run_id,)
            ).fetchall()
        )


def append_event(
    run_id: str, event_key: str, kind: str, payload: dict[str, Any]
) -> int:
    """Idempotent append with monotonic per-run seq; transaction-serialized per run."""
    with psycopg.connect(DB_URL, autocommit=False, row_factory=dict_row) as conn:
        with conn.transaction():
            cur = conn.execute(
                "SELECT next_event_seq FROM dd_runs WHERE run_id=%s FOR UPDATE", (run_id,)
            )
            row = cur.fetchone()
            if row is None:
                raise KeyError(run_id)
            existing = conn.execute(
                "SELECT seq FROM dd_events WHERE run_id=%s AND event_key=%s",
                (run_id, event_key),
            ).fetchone()
            if existing is not None:
                return int(existing["seq"])
            seq = int(row["next_event_seq"]) + 1
            conn.execute(
                "UPDATE dd_runs SET next_event_seq=%s WHERE run_id=%s", (seq, run_id)
            )
            conn.execute(
                "INSERT INTO dd_events(run_id,seq,event_key,kind,payload) VALUES(%s,%s,%s,%s,%s)",
                (run_id, seq, event_key, kind, Jsonb(payload)),
            )
            return seq


def list_events(run_id: str, after_seq: int = 0, limit: int = 1000) -> list[dict[str, Any]]:
    with db_conn() as conn:
        return list(
            conn.execute(
                "SELECT seq,event_key,kind,payload FROM dd_events WHERE run_id=%s AND seq>%s "
                "ORDER BY seq LIMIT %s",
                (run_id, after_seq, limit),
            ).fetchall()
        )


def write_artifact_safe(
    artifact_id: str, run_id: str, task_id: str, kind: str, content_hash: str, content: str
) -> None:
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO dd_artifacts(artifact_id,run_id,task_id,kind,content_hash,content) "
            "VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT (artifact_id) DO NOTHING",
            (artifact_id, run_id, task_id, kind, content_hash, content),
        )


def write_artifact_naive(
    artifact_id: str, run_id: str, task_id: str, kind: str, content_hash: str, content: str
) -> None:
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO dd_artifacts(artifact_id,run_id,task_id,kind,content_hash,content) "
            "VALUES(%s,%s,%s,%s,%s,%s)",
            (artifact_id, run_id, task_id, kind, content_hash, content),
        )


def get_artifact_for_task(run_id: str, task_id: str) -> dict[str, Any] | None:
    with db_conn() as conn:
        return conn.execute(
            "SELECT * FROM dd_artifacts WHERE run_id=%s AND task_id=%s ORDER BY created_at LIMIT 1",
            (run_id, task_id),
        ).fetchone()


def artifacts_for(run_id: str) -> list[dict[str, Any]]:
    with db_conn() as conn:
        return list(
            conn.execute(
                "SELECT * FROM dd_artifacts WHERE run_id=%s ORDER BY task_id,created_at,artifact_id",
                (run_id,),
            ).fetchall()
        )


def create_question(
    question_id: str,
    run_id: str,
    *,
    task_id: str | None,
    header: str,
    question: str,
    options: list[str],
    assumption: str,
    token: str | None = None,
    topic: str | None = None,
    workflow_id: str | None = None,
) -> None:
    with db_conn() as conn:
        conn.execute(
            """
            INSERT INTO dd_questions(question_id,run_id,task_id,header,question,options,assumption,
                token,topic,workflow_id)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(question_id) DO UPDATE SET token=COALESCE(EXCLUDED.token,dd_questions.token)
            """,
            (question_id, run_id, task_id, header, question, Jsonb(options), assumption, token, topic, workflow_id),
        )


def get_pending_question(run_id: str) -> dict[str, Any] | None:
    with db_conn() as conn:
        return conn.execute(
            "SELECT * FROM dd_questions WHERE run_id=%s AND status='pending' ORDER BY created_at DESC",
            (run_id,),
        ).fetchone()


def answer_question(question_id: str, answer: dict[str, Any]) -> dict[str, Any]:
    with db_conn() as conn:
        row = conn.execute(
            "UPDATE dd_questions SET status='answered', answer=%s, answered_at=now() "
            "WHERE question_id=%s RETURNING *",
            (Jsonb(answer), question_id),
        ).fetchone()
    return row


def record_naive_effect(run_id: str, task_id: str | None, symbol: str, attempt: int) -> None:
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO dd_effects_naive(run_id,task_id,symbol,attempt) VALUES(%s,%s,%s,%s)",
            (run_id, task_id, symbol, attempt),
        )


def create_effect_intent(op_key: str, run_id: str, task_id: str | None, symbol: str) -> None:
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO dd_effect_intents(op_key,run_id,task_id,symbol,status) "
            "VALUES(%s,%s,%s,%s,'pending') ON CONFLICT(op_key) DO NOTHING",
            (op_key, run_id, task_id, symbol),
        )


def record_safe_effect(
    op_key: str, run_id: str, task_id: str | None, symbol: str, payload: dict[str, Any]
) -> None:
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO dd_effects_safe(op_key,run_id,task_id,symbol,payload) "
            "VALUES(%s,%s,%s,%s,%s) ON CONFLICT(op_key) DO NOTHING",
            (op_key, run_id, task_id, symbol, Jsonb(payload)),
        )


def finish_effect_intent(op_key: str) -> None:
    with db_conn() as conn:
        conn.execute(
            "UPDATE dd_effect_intents SET status='done', updated_at=now() WHERE op_key=%s",
            (op_key,),
        )


def raw_scalar(sql: str, params: tuple = ()) -> Any:
    with db_conn() as conn:
        row = conn.execute(sql, params).fetchone()
    return next(iter(row.values())) if row else None


def wait_for_marker(run_id: str, name: str, timeout: float = 20.0) -> Any:
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = get_marker(run_id, name)
        if value is not None:
            return value
        time.sleep(0.03)
    raise TimeoutError(f"marker {name!r} for {run_id} not seen in {timeout}s")
