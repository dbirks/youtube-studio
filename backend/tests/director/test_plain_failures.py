"""Failures read as one plain sentence everywhere the owner looks.

Home showed live failures as server text: the project status line said
"Research stopped: Could not grade mental-object comprehension. (model=…,
elapsed=…)" and a research question's error was "Status_code: 429,
model_name: …, body: {'message': 'backend at capacity', …}". failure_summary
maps known technical errors to plain words; the explore workflow writes it
into the project status line and the research question's error (the raw text
stays in the stored run error); migration 0011 gives stored "Research
stopped:" rows the same plain reading.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text

from studio.config import Settings
from studio.director import workflows_explore
from studio.director.db import get_sync_engine, utcnow
from studio.director.db_ops import exception_summary, failure_summary
from studio.director.explore_steps import set_runtime_settings

BACKEND_DIR = Path(__file__).resolve().parents[2]

#: The two live strings the owner saw on Home (real data, 2026-12).
LIVE_STATUS_LINE = (
    "Research stopped: Could not grade mental-object comprehension. "
    "(model=qwen4-35b-a3b, elapsed=40.08s)"
)
LIVE_REPAIR_ERROR = (
    "Could not grade mental-object comprehension. (model=qwen4-35b-a3b, elapsed=40.08s)"
)
LIVE_429_ERROR = (
    "status_code: 429, model_name: qwen4-35b-a3b, body: "
    "{'message': 'backend at capacity', 'type': 'server_error'}"
)

BUSY = "The model server was busy; try again in a few minutes."
TOKEN_LIMIT = "The model ran out of room to answer; try again."
TOO_LONG = "The model took too long to answer."
UNREACHABLE = "Couldn't reach the model server."
PROBLEM = "The model server had a problem; try again in a few minutes."

CASES: list[tuple[str, str]] = [
    # The live strings.
    (LIVE_REPAIR_ERROR, "Couldn't grade mental-object comprehension."),
    (LIVE_429_ERROR, BUSY),
    (
        "Status_code: 429, model_name: qwen4-35b-a3b, body: {'message': 'backend at capacity', 'ty",
        BUSY,
    ),
    # A busy or overloaded model server.
    ("backend at capacity", BUSY),
    ("Error code: 503 - service unavailable", BUSY),
    ("ModelRateLimitError: rate limit reached for this deployment", BUSY),
    ("The model provider is overloaded right now", BUSY),
    # The token limit.
    (
        "OutputTokenLimitExceeded: Model token limit (1500) exceeded "
        "before any response was generated.",
        TOKEN_LIMIT,
    ),
    ("Model token limit exceeded before any response was generated.", TOKEN_LIMIT),
    # Timeouts.
    ("ModelTimeoutError: The read operation timed out", TOO_LONG),
    ("The model call timed out after 240 seconds", TOO_LONG),
    # Connection errors.
    ("ModelConnectionError: [Errno 111] Connection refused", UNREACHABLE),
    ("httpx.ConnectError: Connection reset by peer", UNREACHABLE),
    ("ModelConnectionStalled while reading the response", UNREACHABLE),
    ("Network is unreachable", UNREACHABLE),
    # Model-repair failures: "Could not X" becomes "Couldn't X.".
    (
        "Could not build a valid research brief and 4 treatments after two repairs.",
        "Couldn't build a valid research brief and 4 treatments after two repairs.",
    ),
    (
        "Could not rewrite mental object (model=qwen4-35b-a3b, elapsed=12.34s)",
        "Couldn't rewrite mental object.",
    ),
    # Fallback: the first sentence, with server noise stripped.
    (
        "The search tool returned an error. The index was stale and every retry failed.",
        "The search tool returned an error.",
    ),
    (
        "capability 'web.search' is not granted to the parent",
        "capability 'web.search' is not granted to the parent",
    ),
    # A bare server error with nothing left but technical fields.
    (
        "status_code: 404, model_name: qwen4-35b-a3b, body: {'message': 'model not found'}",
        PROBLEM,
    ),
    # A decimal number is never a status code.
    (
        "The run ended after 429.55 seconds with an empty completion",
        "The run ended after 429.55 seconds with an empty completion",
    ),
    # A traceback keeps its exception line, not the trace.
    (
        'Traceback (most recent call last):\n  File "x.py", line 1\nValueError: bad thing',
        "ValueError: bad thing",
    ),
    ("", "The server could not finish the transcript."),
]


@pytest.mark.parametrize(("source", "plain"), CASES)
def test_failure_summary_maps_known_errors(source: str, plain: str) -> None:
    assert failure_summary(source) == plain


def test_failure_summary_live_strings_read_plain() -> None:
    # The exact live shapes from Home: the repair failure loses its
    # "(model=…, elapsed=…)" tail, the 429 becomes the busy sentence.
    assert failure_summary(LIVE_REPAIR_ERROR) == "Couldn't grade mental-object comprehension."
    assert failure_summary(LIVE_429_ERROR) == BUSY
    assert f"Research stopped: {failure_summary(LIVE_REPAIR_ERROR)}" == (
        "Research stopped: Couldn't grade mental-object comprehension."
    )


def test_failure_summary_is_stable_on_its_own_output() -> None:
    """Every plain sentence is a fixed point: migration 0011 may re-run."""
    for _, plain in CASES:
        assert failure_summary(plain) == plain


def test_failure_summary_keeps_no_server_noise() -> None:
    technical = (
        "status_code",
        "model_name",
        "model=",
        "elapsed=",
        "body:",
        "{",
        "}",
        "task:",
        "step:",
        "Traceback",
    )
    messy = [
        LIVE_REPAIR_ERROR,
        LIVE_429_ERROR,
        "task:Read the PLE paper (qwen4-35b-a3b) finished strangely "
        "after 40.08s: ValueError: empty completion",
        "status_code: 404, model_name: qwen4-35b-a3b, body: {'message': 'model not found'}",
        'Traceback (most recent call last):\n  File "x.py", line 1\nValueError: bad thing',
    ]
    for source in messy:
        result = failure_summary(source)
        assert result != ""
        for token in technical:
            assert token not in result, (source, result, token)


def test_failure_summary_caps_at_a_word_boundary() -> None:
    source = (
        "The research tool kept failing in a way nobody has diagnosed yet, and "
        "every retry from the director ran into the same wall before the run "
        "finally gave up and the project sat idle."
    )
    result = failure_summary(source)
    assert len(result) <= 120
    assert source.startswith(result)
    assert source[len(result)] == " "


def test_exception_summary_maps_known_errors() -> None:
    assert exception_summary(RuntimeError(LIVE_REPAIR_ERROR)) == (
        "Couldn't grade mental-object comprehension."
    )
    assert exception_summary(RuntimeError(LIVE_429_ERROR)) == BUSY
    assert exception_summary(RuntimeError()) == "RuntimeError"


def _alembic_config() -> Any:
    from alembic.config import Config

    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    return config


def _project_lines(database_url: str, ids: dict[str, uuid.UUID]) -> dict:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rows = conn.execute(
            text("SELECT id, status_line FROM project WHERE id = ANY(:ids)"),
            {"ids": list(ids.values())},
        ).all()
    return {str(row.id): str(row.status_line) for row in rows}


def test_migration_0011_gives_old_research_stopped_lines_a_plain_reading(
    database_url: str,
) -> None:
    from alembic import command

    config = _alembic_config()
    eng = get_sync_engine(database_url)
    stopped_id = uuid.uuid4()
    healthy_id = uuid.uuid4()
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project (id, slug, title, goal, state, status_line, "
                "created_at, updated_at) VALUES (:id, :slug, 'T', 'G', 'idle', "
                ":line, :now, :now)"
            ),
            {
                "id": stopped_id,
                "slug": f"plain-a-{stopped_id.hex[:8]}",
                "line": LIVE_STATUS_LINE,
                "now": utcnow(),
            },
        )
        conn.execute(
            text(
                "INSERT INTO project (id, slug, title, goal, state, status_line, "
                "created_at, updated_at) VALUES (:id, :slug, 'T', 'G', 'ready', "
                ":line, :now, :now)"
            ),
            {
                "id": healthy_id,
                "slug": f"plain-b-{healthy_id.hex[:8]}",
                "line": "Research brief and four treatments ready",
                "now": utcnow(),
            },
        )

    # Step back over 0011 and back on: the repair runs against stored rows.
    command.downgrade(config, "0010")
    command.upgrade(config, "head")
    lines = _project_lines(database_url, {"a": stopped_id, "b": healthy_id})
    assert lines[str(stopped_id)] == (
        "Research stopped: Couldn't grade mental-object comprehension."
    )
    assert lines[str(healthy_id)] == "Research brief and four treatments ready"

    # Idempotent: a second pass leaves the plain reading alone.
    command.downgrade(config, "0010")
    command.upgrade(config, "head")
    assert _project_lines(database_url, {"a": stopped_id, "b": healthy_id}) == lines


@pytest.fixture
def launched_dbos(database_url: str, dbos_schema: str) -> AsyncIterator[None]:
    """An in-process DBOS (like the API process) so a workflow can be called
    directly and its failure branch run for real."""
    from dbos import DBOS

    from studio.director.config import sync_dsn

    DBOS(
        config={
            "name": "plain-failures-test",
            "system_database_url": sync_dsn(database_url),
            "dbos_system_schema": dbos_schema,
            "executor_id": "plain-failures-test",
            "log_level": "ERROR",
            "console_log_level": "ERROR",
            "use_listen_notify": True,
            "notification_listener_polling_interval_sec": 0.05,
            "notification_coalesce_sec": 0.01,
            "scheduler_polling_interval_sec": 0.2,
        }
    )
    DBOS.launch()
    try:
        yield
    finally:
        DBOS.destroy(destroy_registry=False)


def _seed_project_and_run(database_url: str) -> tuple[uuid.UUID, uuid.UUID]:
    project_id = uuid.uuid4()
    run_id = uuid.uuid4()
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project (id, slug, title, goal, state, status_line, "
                "created_at, updated_at) VALUES (:id, :slug, 'T', 'G', 'idle', "
                "'Waiting', :now, :now)"
            ),
            {"id": project_id, "slug": f"plain-{project_id.hex[:8]}", "now": utcnow()},
        )
        conn.execute(
            text(
                "INSERT INTO run (id, project_id, kind, state, created_at, updated_at) "
                "VALUES (:id, :pid, 'explore', 'queued', :now, :now)"
            ),
            {"id": run_id, "pid": project_id, "now": utcnow()},
        )
    return project_id, run_id


async def test_failed_explore_run_status_line_is_the_plain_sentence(
    database_url: str,
    dbos_schema: str,
    director_settings: Settings,
    launched_dbos: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_runtime_settings(director_settings)
    project_id, run_id = _seed_project_and_run(database_url)

    async def _plan_explodes(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError(LIVE_429_ERROR)

    monkeypatch.setattr(workflows_explore, "step_plan_round", _plan_explodes)

    with pytest.raises(RuntimeError):
        await workflows_explore.explore_project_workflow(
            str(project_id), str(run_id), note="Learn about PLE"
        )

    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        state, status_line = conn.execute(
            text("SELECT state, status_line FROM project WHERE id = :id"),
            {"id": project_id},
        ).one()
        run_state, run_error = conn.execute(
            text("SELECT state, error FROM run WHERE id = :id"), {"id": run_id}
        ).one()
    assert state == "idle"
    assert status_line == f"Research stopped: {BUSY}"
    # The raw server text stays in the stored run error for debugging.
    assert run_state == "failed"
    assert "429" in (run_error or "")


async def test_failed_research_question_summary_is_the_plain_sentence(
    database_url: str,
    dbos_schema: str,
    director_settings: Settings,
    launched_dbos: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_runtime_settings(director_settings)
    project_id, run_id = _seed_project_and_run(database_url)
    task_id = uuid.uuid4()
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO task (id, run_id, project_id, parent_id, title, goal, "
                "capabilities, state, progress, detail, workflow_id, created_at, "
                "updated_at) VALUES (:id, :rid, :pid, NULL, 'T', 'G', '[]'::jsonb, "
                "'queued', 0.0, 'Queued', :wfid, :now, :now)"
            ),
            {
                "id": task_id,
                "rid": run_id,
                "pid": project_id,
                "wfid": f"explore-task-{task_id.hex[:8]}",
                "now": utcnow(),
            },
        )

    async def _child_explodes(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError(LIVE_429_ERROR)

    monkeypatch.setattr(workflows_explore, "step_run_child_task", _child_explodes)

    result = await workflows_explore.explore_child_task_workflow(
        str(run_id), str(project_id), str(task_id), "{}", "qwen4-35b-a3b", [], 1, 2
    )

    with eng.connect() as conn:
        state, error, detail = conn.execute(
            text("SELECT state, error, detail FROM task WHERE id = :id"),
            {"id": task_id},
        ).one()
    assert state == "failed"
    assert error == BUSY
    assert detail == "Task failed"
    # The outcome handed to synthesis keeps the raw error for the model.
    outcome = json.loads(result)
    assert outcome["status"] == "failed"
    assert "429" in outcome["error"]


@pytest.mark.parametrize(
    "raw",
    [
        "OutputTokenLimitExceeded: Exceeded the output token limit",
        "pydantic_ai.exceptions.OutputTokenLimitExceeded()",
        "the output token limit was reached",
    ],
)
def test_token_limit_failures_read_plainly(raw: str) -> None:
    from studio.director.db_ops import failure_summary

    assert failure_summary(raw) == "The model ran out of room to answer; try again."
