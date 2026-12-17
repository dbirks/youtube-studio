"""Store, claim and lease tests for the Postgres store (findings 1, 2, 4, 5,
6, 12 of docs/research/2026-12-16-publisher-review.md).

The two-runner, stale-holder, same-file-new-title and lost-state scenarios
run against PostgresOperationStore with two real processes (subprocess
workers, like the JSON-store adversarial tests). In-process tests cover the
database-clock lease, the compare-and-set save and the claim overrides.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest

from conftest import approve
from studio.publish import (
    ClaimConflict,
    OperationBusy,
    PublishIntent,
)
from studio.publish.pg_store import PostgresOperationStore, operation_row_id

BACKEND_DIR = Path(__file__).resolve().parents[2]
PG_WORKER = Path(__file__).resolve().parent / "_pg_worker.py"

#: The app's development database (Settings default); override with
#: STUDIO_PUBLISH_PG_DSN. Tests create and cascade-delete their own
#: project/candidate/revision rows; nothing else in the database is touched.
PG_DSN_DEFAULT = "postgresql://studio:studio@127.0.0.1:55440/studio_capture"


def _sql(dsn: str, query: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    import psycopg

    with psycopg.connect(dsn) as conn:
        cur = conn.execute(query, params)
        rows = cur.fetchall() if cur.description else []
        conn.commit()
        return rows


@pytest.fixture(scope="session")
def pg_dsn() -> str:
    dsn = os.environ.get("STUDIO_PUBLISH_PG_DSN", PG_DSN_DEFAULT)
    import psycopg

    try:
        with psycopg.connect(dsn, connect_timeout=5) as conn:
            row = conn.execute("select to_regclass('publish_operation')").fetchone()
    except Exception as exc:  # noqa: BLE001 - report any connect failure as a skip
        pytest.skip(f"Postgres unavailable for publish store tests: {exc}")
    if row is None or row[0] is None:
        pytest.skip("publish_operation table missing; run the migrations first")
    return dsn


@pytest.fixture()
def pg_rows(pg_dsn: str):
    """A fresh project/candidate/revision chain (FK parents for the store)."""
    project_id = uuid.uuid4()
    candidate_id = uuid.uuid4()
    revision_id = uuid.uuid4()
    slug = f"pg-publish-test-{uuid.uuid4().hex[:10]}"
    _sql(
        pg_dsn,
        "INSERT INTO project (id, slug, title) VALUES (%s, %s, %s)",
        (project_id, slug, "PG store test"),
    )
    _sql(
        pg_dsn,
        "INSERT INTO candidate (id, project_id, title) VALUES (%s, %s, %s)",
        (candidate_id, project_id, "candidate"),
    )
    _sql(
        pg_dsn,
        "INSERT INTO revision (id, candidate_id, project_id, number) VALUES (%s, %s, %s, 1)",
        (revision_id, candidate_id, project_id),
    )
    yield SimpleNamespace(project_id=project_id, revision_id=revision_id)
    _sql(pg_dsn, "DELETE FROM project WHERE id = %s", (project_id,))  # cascades


@pytest.fixture()
def pg_store(pg_dsn: str, pg_rows):
    store = PostgresOperationStore(
        pg_dsn, project_id=pg_rows.project_id, revision_id=pg_rows.revision_id
    )
    try:
        yield store
    finally:
        store.close()


def _pg_spec(
    tmp_path: Path,
    *,
    name: str,
    base_url: str,
    token: str,
    operation_id: str,
    dsn: str,
    rows,
    files,
    intent: PublishIntent,
    lease_ttl_s: float = 30.0,
    chunk_size: int = 256 * 1024,
) -> Path:
    spec = {
        "base_url": base_url,
        "token": token,
        "operation_id": operation_id,
        "dsn": dsn,
        "project_id": str(rows.project_id),
        "revision_id": str(rows.revision_id),
        "render_path": str(files.render),
        "captions_path": str(files.captions) if files.captions else None,
        "chunk_size": chunk_size,
        "lease_ttl_s": lease_ttl_s,
        "intent": {
            "revision_id": intent.revision_id,
            "render_sha256": intent.render_sha256,
            "captions_sha256": intent.captions_sha256,
            "title": intent.title,
            "description": intent.description,
            "tags": list(intent.tags),
            "category_id": intent.category_id,
            "language": intent.language,
            "channel_id": intent.channel_id,
            "privacy": intent.privacy,
            "publish_at": intent.publish_at.isoformat() if intent.publish_at else None,
            "playlist_ids": list(intent.playlist_ids),
            "contains_synthetic_media": intent.contains_synthetic_media,
            "allow_duplicate_render": intent.allow_duplicate_render,
        },
        "approval": {
            "intent_digest": intent.digest(),
            "approved_at": datetime.now(UTC).isoformat(),
        },
    }
    path = tmp_path / name
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def _spawn_pg_worker(spec_path: Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, str(PG_WORKER), str(spec_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(BACKEND_DIR),
    )


def _drain(proc: subprocess.Popen[bytes], timeout: float = 60) -> tuple[bytes, bytes]:
    try:
        return proc.communicate(timeout=timeout)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def _operation_doc(pg_dsn: str, operation_id: str) -> dict[str, Any] | None:
    """The operation's real columns (migration 0004): state document, lease
    holder and version — returned as a document for the assertions below."""
    rows = _sql(
        pg_dsn,
        "SELECT state_doc, lease_holder, lease_expires_at, version"
        " FROM publish_operation WHERE id = %s",
        (operation_row_id(operation_id),),
    )
    if not rows:
        return None
    doc, holder, expires, version = rows[0]
    return {
        "doc": doc or {},
        "lease_holder": holder,
        "lease_expires_at": expires,
        "version": version,
    }


def _claim_doc(pg_dsn: str, row_id: uuid.UUID) -> dict[str, Any] | None:
    rows = _sql(
        pg_dsn,
        "SELECT operation_id, video_id, youtube_url, completed FROM publish_claim WHERE id = %s",
        (row_id,),
    )
    if not rows:
        return None
    operation_id, video_id, youtube_url, completed = rows[0]
    return {
        "operation_id": operation_id,
        "video_id": video_id,
        "youtube_url": youtube_url,
        "completed": completed,
    }


# --- in-process: the store itself ------------------------------------------


def test_pg_operation_runs_to_completion_and_releases_lease(
    pg_dsn, pg_store, state, file_factory, intent_factory, publish_run
):
    files = file_factory()
    intent = intent_factory(files, playlist_ids=())
    st = publish_run(
        operation_id="op1",
        intent=intent,
        approval=approve(intent),
        files=files,
        store=pg_store,
    )
    assert st.state == "complete"
    assert state()["video_count"] == 1
    rows = _sql(
        pg_dsn,
        "SELECT state, youtube_video_id, state_doc, lease_holder"
        " FROM publish_operation WHERE id = %s",
        (operation_row_id("op1"),),
    )
    row_state, row_video, state_doc, lease_holder = rows[0]
    assert row_state == "published"
    assert row_video == st.video_id
    assert lease_holder is None  # released
    assert state_doc["state"] == "complete"
    # Migration 0004: claims live in publish_claim, not publish_operation —
    # one finished upload leaves exactly one publish_operation row.
    op_rows = _sql(
        pg_dsn,
        "SELECT count(*) FROM publish_operation WHERE project_id = %s",
        (pg_store.project_id,),
    )
    assert op_rows[0][0] == 1
    from studio.publish.pg_store import claim_row_id

    claim = _claim_doc(pg_dsn, claim_row_id(intent.digest()))
    assert claim["operation_id"] == "op1"
    assert claim["video_id"] == st.video_id
    assert claim["completed"] is True


def test_pg_second_operation_id_cannot_reupload_the_same_intent(
    pg_dsn, pg_store, state, file_factory, intent_factory, publish_run
):
    files = file_factory()
    intent = intent_factory(files, playlist_ids=())
    publish_run(
        operation_id="op1",
        intent=intent,
        approval=approve(intent),
        files=files,
        store=pg_store,
    )
    with pytest.raises(ClaimConflict):
        publish_run(
            operation_id="op2",
            intent=intent,
            approval=approve(intent),
            files=files,
            store=pg_store,
        )
    assert state()["video_count"] == 1


def test_pg_same_render_new_title_refused_with_earlier_link(
    pg_dsn, pg_store, state, file_factory, intent_factory, publish_run
):
    from studio.publish.pg_store import claim_row_id, render_row_id

    files = file_factory()
    first = intent_factory(files, title="Title one", playlist_ids=())
    second = replace(first, title="Title two")
    st = publish_run(
        operation_id="op1",
        intent=first,
        approval=approve(first),
        files=files,
        store=pg_store,
    )
    assert st.state == "complete"
    earlier = f"https://www.youtube.com/watch?v={st.video_id}"
    with pytest.raises(ClaimConflict) as conf:
        publish_run(
            operation_id="op2",
            intent=second,
            approval=approve(second),
            files=files,
            store=pg_store,
        )
    # The refusal names the earlier upload's link.
    assert earlier in str(conf.value)
    assert state()["video_count"] == 1
    # The render claim row exists and points at the first operation.
    render_claim = _claim_doc(pg_dsn, render_row_id(first.channel_id, first.render_sha256))
    assert render_claim["operation_id"] == "op1"
    assert render_claim["youtube_url"] == earlier
    # An approved intent that itself allows a duplicate render uploads.
    third = replace(second, allow_duplicate_render=True)
    st3 = publish_run(
        operation_id="op3",
        intent=third,
        approval=approve(third),
        files=files,
        store=pg_store,
    )
    assert st3.state == "complete"
    assert state()["video_count"] == 2
    assert _claim_doc(pg_dsn, claim_row_id(third.digest()))["operation_id"] == "op3"


def test_pg_lease_uses_the_database_clock(pg_dsn, pg_store):
    import time as _time

    other = PostgresOperationStore(
        pg_dsn, project_id=pg_store.project_id, revision_id=pg_store.revision_id
    )
    try:
        assert pg_store.acquire_lease("opx", "100:1:aaaa", ttl_s=0.5)
        # A second holder cannot take a live lease.
        assert not other.acquire_lease("opx", "200:1:bbbb", ttl_s=0.5)
        # The expiry is the database's clock_timestamp() + ttl, not any
        # application clock: the stored value matches the DB's own now().
        rows = _sql(
            pg_dsn,
            "SELECT lease_expires_at - extract(epoch from clock_timestamp())"
            " FROM publish_operation WHERE id = %s",
            (operation_row_id("opx"),),
        )
        assert 0.0 <= rows[0][0] <= 0.5
        # Renewal works only for the current holder while unexpired.
        assert pg_store.renew_lease("opx", "100:1:aaaa", ttl_s=0.5)
        assert not other.renew_lease("opx", "200:1:bbbb", ttl_s=0.5)
        # After expiry (database clock), takeover succeeds and the old
        # holder's renewal fails.
        _time.sleep(0.7)
        assert not pg_store.renew_lease("opx", "100:1:aaaa", ttl_s=0.5)
        assert other.acquire_lease("opx", "200:1:bbbb", ttl_s=0.5)
    finally:
        other.close()


def test_pg_save_is_compare_and_set_on_holder_and_version(
    pg_dsn, pg_store, file_factory, intent_factory, publish_run
):
    files = file_factory()
    intent = intent_factory(files, playlist_ids=())
    # Run once normally to get a real versioned row.
    publish_run(
        operation_id="op1",
        intent=intent,
        approval=approve(intent),
        files=files,
        store=pg_store,
    )
    # Re-acquire as a fresh holder and save once (version bumps).
    assert pg_store.acquire_lease("op1", "300:1:cccc", ttl_s=30.0)
    assert pg_store.load("op1") is not None
    doc = pg_store.load("op1")
    doc["state"] = "uploading"
    pg_store.save("op1", doc)
    # A foreign lease holder's save is refused ...
    _sql(
        pg_dsn,
        "UPDATE publish_operation SET lease_holder = '400:1:dddd',"
        " lease_expires_at = 9999999999.0 WHERE id = %s",
        (operation_row_id("op1"),),
    )
    with pytest.raises(OperationBusy):
        pg_store.save("op1", doc)
    # ... and so is a stale version under our own lease.
    _sql(
        pg_dsn,
        "UPDATE publish_operation SET lease_holder = '300:1:cccc',"
        " lease_expires_at = 9999999999.0 WHERE id = %s",
        (operation_row_id("op1"),),
    )
    _sql(
        pg_dsn,
        "UPDATE publish_operation SET version = 42 WHERE id = %s",
        (operation_row_id("op1"),),
    )
    with pytest.raises(OperationBusy):
        pg_store.save("op1", doc)


# --- two real processes ------------------------------------------------------


class _HoldProxy:
    """Forward proxy that holds the first videos.insert POST on an event and
    then answers it with a retriable 503, so the paused holder can be taken
    over and woken deterministically (no signals needed)."""

    def __init__(self, target_base_url: str, hold_path: str = "/upload/youtube/v3/videos") -> None:
        self.target = target_base_url.rstrip("/")
        self.hold_path = hold_path
        self.held = threading.Event()
        self.release = threading.Event()
        self.lock = threading.Lock()
        self.videos_insert_count = 0
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> _HoldProxy:
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: object) -> None:
                pass

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                if method == "POST" and urlsplit(self.path).path == proxy.hold_path:
                    with proxy.lock:
                        proxy.videos_insert_count += 1
                        first = proxy.videos_insert_count == 1
                    if first:
                        proxy.held.set()
                        proxy.release.wait(timeout=60)
                        out = json.dumps(
                            {
                                "error": {
                                    "errors": [
                                        {
                                            "domain": "global",
                                            "reason": "backendError",
                                            "message": "503",
                                        }
                                    ],
                                    "code": 503,
                                    "message": "503",
                                }
                            }
                        ).encode()
                        self.send_response(503)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(out)))
                        self.end_headers()
                        self.wfile.write(out)
                        return
                req = urllib.request.Request(
                    f"{proxy.target}{self.path}",
                    data=body if method in ("POST", "PUT") else None,
                    method=method,
                    headers={
                        k: v
                        for k, v in self.headers.items()
                        if k.lower() not in ("host", "content-length", "connection")
                    },
                )
                try:
                    with urllib.request.urlopen(req, timeout=30) as resp:
                        status = resp.status
                        resp_headers = dict(resp.headers.items())
                        resp_body = resp.read()
                except urllib.error.HTTPError as err:
                    status = err.code
                    resp_headers = dict(err.headers.items())
                    resp_body = err.read()
                self.send_response(status)
                for k, v in resp_headers.items():
                    if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(resp_body)))
                self.end_headers()
                if resp_body:
                    self.wfile.write(resp_body)

            def do_GET(self) -> None:
                self._handle("GET")

            def do_POST(self) -> None:
                self._handle("POST")

            def do_PUT(self) -> None:
                self._handle("PUT")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
            self._thread = None

    def __enter__(self) -> _HoldProxy:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()


def test_pg_two_processes_on_one_operation_upload_once(
    fake, token, pg_dsn, pg_rows, state, file_factory, intent_factory, tmp_path
):
    # Two runners: one holds the lease, the other is refused (OperationBusy).
    fake.faults["throttle_chunks"] = {"seconds": 0.5}
    files = file_factory(render_size=512 * 1024)
    intent = intent_factory(files, playlist_ids=())
    spec = _pg_spec(
        tmp_path,
        name="spec.json",
        base_url=fake.base_url,
        token=token,
        operation_id="op1",
        dsn=pg_dsn,
        rows=pg_rows,
        files=files,
        intent=intent,
    )
    p1 = _spawn_pg_worker(spec)
    p2 = _spawn_pg_worker(spec)
    out1, err1 = _drain(p1)
    out2, err2 = _drain(p2)
    codes = sorted([p1.returncode, p2.returncode])
    assert codes == [0, 3], (out1, err1, out2, err2)
    assert state()["video_count"] == 1
    doc = _operation_doc(pg_dsn, "op1")
    assert doc["doc"]["state"] == "complete"


def test_pg_stale_holder_after_takeover_sends_nothing(
    fake, token, pg_dsn, pg_rows, state, file_factory, intent_factory, tmp_path
):
    # Process A is blocked inside its first upload-session POST (lease ttl
    # 1.0 s, no renewals while blocked). Process B takes over the expired
    # lease and completes. When A is released, its 503 retry must be stopped
    # by the synchronous lease check before any request leaves.
    files = file_factory(render_size=512 * 1024)
    intent = intent_factory(files, playlist_ids=())
    with _HoldProxy(fake.base_url) as proxy:
        spec_a = _pg_spec(
            tmp_path,
            name="spec_a.json",
            base_url=proxy.base_url,
            token=token,
            operation_id="op1",
            dsn=pg_dsn,
            rows=pg_rows,
            files=files,
            intent=intent,
            lease_ttl_s=1.0,
        )
        spec_b = _pg_spec(
            tmp_path,
            name="spec_b.json",
            base_url=fake.base_url,
            token=token,
            operation_id="op1",
            dsn=pg_dsn,
            rows=pg_rows,
            files=files,
            intent=intent,
            lease_ttl_s=30.0,
        )
        proc_a = _spawn_pg_worker(spec_a)
        try:
            assert proxy.held.wait(timeout=20), "A never reached the first session POST"
            # A is blocked in the POST; its lease expires while it cannot renew.
            time.sleep(1.4)
            proc_b = _spawn_pg_worker(spec_b)
            out_b, err_b = _drain(proc_b)
            assert proc_b.returncode == 0, err_b.decode()
            assert state()["video_count"] == 1
            uploads_before = proxy.videos_insert_count
            proxy.release.set()
            out_a, err_a = _drain(proc_a)
        finally:
            proxy.release.set()
            if proc_a.poll() is None:
                proc_a.kill()
                proc_a.wait(timeout=5)
    assert proc_a.returncode == 3, out_a  # OperationBusy on the woken holder
    payload = json.loads(out_a)
    assert payload["type"] == "OperationBusy"
    # A's retried session POST never left the process: the guard stopped it.
    assert proxy.videos_insert_count == uploads_before == 1
    # The completed state on record is B's, untouched by A.
    doc = _operation_doc(pg_dsn, "op1")
    assert doc["doc"]["state"] == "complete"
    assert doc["doc"]["video_id"] is not None


def test_pg_same_render_two_processes_upload_once(
    fake, token, pg_dsn, pg_rows, state, file_factory, intent_factory, tmp_path
):
    # Same approved render, two different titles (two digests), two real
    # processes: the render claim lets exactly one of them upload.
    files = file_factory(render_size=512 * 1024)
    first = intent_factory(files, title="Title one", playlist_ids=())
    second = replace(first, title="Title two")
    spec_one = _pg_spec(
        tmp_path,
        name="spec_one.json",
        base_url=fake.base_url,
        token=token,
        operation_id="op1",
        dsn=pg_dsn,
        rows=pg_rows,
        files=files,
        intent=first,
    )
    spec_two = _pg_spec(
        tmp_path,
        name="spec_two.json",
        base_url=fake.base_url,
        token=token,
        operation_id="op2",
        dsn=pg_dsn,
        rows=pg_rows,
        files=files,
        intent=second,
    )
    p1 = _spawn_pg_worker(spec_one)
    p2 = _spawn_pg_worker(spec_two)
    out1, err1 = _drain(p1)
    out2, err2 = _drain(p2)
    assert sorted([p1.returncode, p2.returncode]) == [0, 3], (out1, err1, out2, err2)
    assert state()["video_count"] == 1
    loser_out = out1 if p1.returncode == 3 else out2
    payload = json.loads(loser_out)
    assert payload["type"] == "ClaimConflict"
    assert "render for channel" in payload["error"]


def test_pg_deleted_operation_row_cannot_reupload(
    fake, token, pg_dsn, pg_rows, state, file_factory, intent_factory, tmp_path
):
    # The operation row is lost; the unique claim row still records the
    # video, so a re-run of the same operation id must not upload again.
    files = file_factory()
    intent = intent_factory(files, playlist_ids=())
    spec = _pg_spec(
        tmp_path,
        name="spec.json",
        base_url=fake.base_url,
        token=token,
        operation_id="op1",
        dsn=pg_dsn,
        rows=pg_rows,
        files=files,
        intent=intent,
    )
    p1 = _spawn_pg_worker(spec)
    out1, err1 = _drain(p1)
    assert p1.returncode == 0, err1.decode()
    assert state()["video_count"] == 1
    _sql(pg_dsn, "DELETE FROM publish_operation WHERE id = %s", (operation_row_id("op1"),))
    p2 = _spawn_pg_worker(spec)
    out2, err2 = _drain(p2)
    assert p2.returncode == 3, (out2, err2)
    payload = json.loads(out2)
    assert payload["type"] == "ClaimConflict"
    assert state()["video_count"] == 1
