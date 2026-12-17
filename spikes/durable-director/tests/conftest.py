"""Shared DB, worker subprocess, and measurement helpers for the spike tests."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest

from durable_director import db
from durable_director.config import DB_URL, DBOS_APP_NAME, DBOS_SCHEMA, QUEUE_CHILDREN, QUEUE_LIMITED
from durable_director.contracts import PARENT_CAPABILITIES

SPIKE_ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = SPIKE_ROOT / "out"
OUT_DIR.mkdir(exist_ok=True)


def new_run_id(label: str) -> str:
    return f"{label}-{uuid.uuid4().hex[:10]}"


def base_env() -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "PYTHONPATH": str(SPIKE_ROOT),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYDANTIC_AI_NO_BANNER": "1",
            "PYDANTIC_AI_NO_VERSION_CHECK": "1",
            "SPIKE_DB_URL": DB_URL,
        }
    )
    return env


@pytest.fixture(scope="session", autouse=True)
def reset_app_tables() -> None:
    # Start each pytest session with clean app tables and clean DBOS tables for this spike.
    with db.db_conn() as conn:
        conn.execute(f"DROP SCHEMA IF EXISTS {DBOS_SCHEMA} CASCADE")
    db.init_app_tables()


class SpikeHelper:
    def __init__(self) -> None:
        self._procs: list[subprocess.Popen[Any]] = []
        self._handles: list[Any] = []

    def create_run(self, run_id: str, method: str = "plain") -> None:
        db.create_run(run_id, method, PARENT_CAPABILITIES)

    def spawn(
        self,
        run_id: str,
        *,
        method: str,
        scenario: str,
        env_extra: dict[str, str] | None = None,
        executor_id: str | None = None,
        restart: bool = False,
    ) -> subprocess.Popen[Any]:
        env = base_env()
        env.update(
            {
                "SPIKE_RUN_ID": run_id,
                "SPIKE_METHOD": method,
                "SPIKE_SCENARIO": scenario,
                "SPIKE_EXECUTOR_ID": executor_id or f"{run_id}-worker",
                "SPIKE_RESTART": "1" if restart else "0",
                "SPIKE_CHILDREN_QUEUE": f"{QUEUE_CHILDREN}_{run_id}",
                "SPIKE_LIMITED_QUEUE": f"{QUEUE_LIMITED}_{run_id}",
            }
        )
        if env_extra:
            env.update(env_extra)
        log_path = OUT_DIR / f"{run_id}-{len(self._procs)}.log"
        fh = open(log_path, "wb")
        self._handles.append(fh)
        proc = subprocess.Popen(
            [sys.executable, "-m", "durable_director.worker"],
            cwd=SPIKE_ROOT,
            env=env,
            stdout=fh,
            stderr=subprocess.STDOUT,
            start_new_session=False,
        )
        proc._spike_log = log_path  # type: ignore[attr-defined]
        self._procs.append(proc)
        self.wait_ready(run_id, restart=restart, proc=proc)
        return proc

    def wait_ready(
        self,
        run_id: str,
        *,
        restart: bool = False,
        proc: subprocess.Popen[Any] | None = None,
        timeout: float = 25.0,
    ) -> None:
        want = "1" if restart else "0"
        deadline = time.time() + timeout
        while time.time() < deadline:
            val = db.get_marker(run_id, "worker_ready")
            if val is not None and str(val.get("restart", "0")) == want:
                if proc is not None and proc.poll() is not None:
                    raise RuntimeError(f"worker exited before ready: {self.log(proc)}")
                return
            time.sleep(0.03)
        raise TimeoutError(f"worker never became ready for {run_id} restart={want}")

    def spawn_version(
        self,
        run_id: str,
        *,
        variant: str,
        executor_id: str,
        queue_name: str,
        app_version: str | None = None,
        env_extra: dict[str, str] | None = None,
    ) -> subprocess.Popen[Any]:
        env = base_env()
        env.update(
            {
                "SPIKE_RUN_ID": run_id,
                "SPIKE_VERSION_VARIANT": variant,
                "SPIKE_EXECUTOR_ID": executor_id,
                "SPIKE_VERSION_QUEUE": queue_name,
            }
        )
        if app_version:
            env["SPIKE_APP_VERSION"] = app_version
        if env_extra:
            env.update(env_extra)
        log_path = OUT_DIR / f"{run_id}-v-{len(self._procs)}.log"
        fh = open(log_path, "wb")
        self._handles.append(fh)
        proc = subprocess.Popen(
            [sys.executable, "-m", "durable_director.version_worker"],
            cwd=SPIKE_ROOT,
            env=env,
            stdout=fh,
            stderr=subprocess.STDOUT,
        )
        proc._spike_log = log_path  # type: ignore[attr-defined]
        self._procs.append(proc)
        deadline = time.time() + 25
        while time.time() < deadline:
            val = db.get_marker(run_id, "worker_ready")
            if val is not None and val.get("variant") == variant:
                return proc
            time.sleep(0.03)
        raise TimeoutError(f"version worker {variant} never ready: {self.log(proc)}")

    def enqueue_version_flow(
        self, workflow_id: str, queue_name: str, kind: str, app_version: str
    ) -> None:
        async def go() -> None:
            from dbos import DBOSClient, EnqueueOptions
            from durable_director.config import DBOS_VERSION_APP_NAME

            client = DBOSClient(
                system_database_url=DB_URL,
                dbos_system_schema=DBOS_SCHEMA,
                application_name=DBOS_VERSION_APP_NAME,
                use_listen_notify=False,
            )
            try:
                await client.enqueue_async(
                    EnqueueOptions(
                        workflow_name="version_worker.flow",
                        queue_name=queue_name,
                        workflow_id=workflow_id,
                        app_version=app_version,
                    ),
                    kind,
                )
            finally:
                client.destroy()

        asyncio.run(go())

    def log(self, proc: subprocess.Popen[Any]) -> str:
        path = getattr(proc, "_spike_log", None)
        if path and path.exists():
            return path.read_text(errors="replace")[-4000:]
        return ""

    def kill(self, proc: subprocess.Popen[Any]) -> None:
        if proc.poll() is None:
            os.kill(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)

    def stop(self, proc: subprocess.Popen[Any], timeout: float = 15.0) -> None:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.kill(proc)

    def wait_status(self, run_id: str, statuses: set[str], timeout: float = 25.0) -> dict[str, Any]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            run = db.get_run(run_id)
            if run and run["status"] in statuses:
                return run
            time.sleep(0.03)
        raise TimeoutError(f"run {run_id} status not in {statuses}: {db.get_run(run_id)}")

    def wait_marker(self, run_id: str, name: str, timeout: float = 25.0) -> Any:
        return db.wait_for_marker(run_id, name, timeout)

    def cleanup(self) -> None:
        for proc in self._procs:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.kill(proc)
        for fh in self._handles:
            try:
                fh.close()
            except Exception:
                pass


@pytest.fixture
def spike() -> Iterator[SpikeHelper]:
    helper = SpikeHelper()
    try:
        yield helper
    finally:
        helper.cleanup()


def send_dbos_message(workflow_id: str, topic: str, message: Any) -> None:
    async def go() -> None:
        from dbos import DBOSClient

        client = DBOSClient(
            system_database_url=DB_URL,
            dbos_system_schema=DBOS_SCHEMA,
            application_name=DBOS_APP_NAME,
            use_listen_notify=True,
        )
        try:
            await client.send_async(workflow_id, message, topic, idempotency_key=topic)
        finally:
            client.destroy()

    asyncio.run(go())


def resolve_harness_event(token: str, payload: dict[str, Any]) -> None:
    async def go() -> None:
        from dbos import DBOSClient
        from pydantic_ai.durable_exec.dbos import resolve_external_event

        client = DBOSClient(
            system_database_url=DB_URL,
            dbos_system_schema=DBOS_SCHEMA,
            application_name=DBOS_APP_NAME,
            use_listen_notify=True,
        )
        try:
            await resolve_external_event(token, payload, client=client)
        finally:
            client.destroy()

    asyncio.run(go())


def overlap_seconds(intervals: list[tuple[Any, Any]]) -> tuple[float, float, int]:
    """Return (union span, max simultaneous, count with any overlap)."""
    spans = []
    for start, end in intervals:
        spans.append((start.timestamp(), end.timestamp()))
    if not spans:
        return 0.0, 0, 0
    t0 = min(s for s, _ in spans)
    t1 = max(e for _, e in spans)
    events: list[tuple[float, int]] = []
    for s, e in spans:
        events.append((s, 1))
        events.append((e, -1))
    events.sort(key=lambda x: (x[0], x[1]))
    cur = best = 0
    for _, delta in events:
        cur += delta
        best = max(best, cur)
    overlap_count = 0
    for i, (s1, e1) in enumerate(spans):
        for s2, e2 in spans[i + 1 :]:
            if max(s1, s2) < min(e1, e2):
                overlap_count += 1
    return t1 - t0, float(best), overlap_count


def replay_with_reconnect(run_id: str, batch: int = 7) -> tuple[list[int], list[int]]:
    """Read via freshly opened connections with a cursor; return (seqs, batch sizes)."""
    cursor = 0
    seqs: list[int] = []
    sizes: list[int] = []
    while True:
        rows = db.list_events(run_id, after_seq=cursor, limit=batch)
        if not rows:
            break
        sizes.append(len(rows))
        for row in rows:
            seqs.append(int(row["seq"]))
        cursor = int(rows[-1]["seq"])
    return seqs, sizes
