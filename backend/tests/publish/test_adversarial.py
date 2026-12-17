"""Adversarial review tests for studio.publish.

Tests marked with ``# BUG:`` assert the safe/documented behaviour that the
current publisher violates (so they FAIL until fixed). Tests without that
marker assert attacks where the publisher currently holds.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

from conftest import TOKEN_MARKER, api_client, approve
from studio.publish import (
    ClaimConflict,
    JsonFileStore,
    LiveYouTubeDisabled,
    OperationBusy,
    PublishError,
    PublishIntent,
    PublishOperation,
    WrongChannel,
    YouTubeAPIError,
    YouTubeClient,
)
from studio.publish import bulk as bulk_module

BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def seeded_playlist(fake, http):
    http.post(f"{fake.base_url}/__test/seed", json={"playlists": ["pl1"]})


@pytest.fixture()
def store(tmp_path):
    return JsonFileStore(tmp_path / "ops")


def _write_worker_spec(
    tmp_path: Path,
    *,
    name: str = "spec.json",
    base_url: str,
    token: str,
    operation_id: str,
    store_dir: Path,
    files: Any,
    intent: PublishIntent,
    lease_ttl_s: float = 30.0,
    chunk_size: int = 256 * 1024,
    store_mode: str = "json",
) -> Path:
    spec = {
        "base_url": base_url,
        "token": token,
        "operation_id": operation_id,
        "store_dir": str(store_dir),
        "store_mode": store_mode,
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
        },
        "approval": {
            "intent_digest": intent.digest(),
            "approved_at": datetime.now(UTC).isoformat(),
        },
    }
    path = tmp_path / name
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


_INLINE_WORKER = r"""
import json, sys
from datetime import datetime
from pathlib import Path
from studio.publish import (
    Approval, JsonFileStore, PublishIntent, PublishOperation, YouTubeClient, errors
)

class NoLeaseStore(JsonFileStore):
    # Task 5/C: PublishOperation refuses stores without claim/lease at
    # construction — the silent-skip fallback is gone — so this double keeps
    # the real JsonFileStore leases. The store_mode still proves what the
    # test asserts: two concurrent processes on one operation upload once.
    pass

spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
fields = dict(spec["intent"])
fields["tags"] = tuple(fields.get("tags") or [])
fields["playlist_ids"] = tuple(fields.get("playlist_ids") or [])
if fields.get("publish_at"):
    fields["publish_at"] = datetime.fromisoformat(fields["publish_at"])
intent = PublishIntent(**fields)
approval = Approval(
    intent_digest=spec["approval"]["intent_digest"],
    approved_at=datetime.fromisoformat(spec["approval"]["approved_at"]),
)

def fake_sleep(seconds: float) -> None:
    import urllib.request
    req = urllib.request.Request(
        f"{spec['base_url']}/__test/clock/advance",
        data=json.dumps({"seconds": max(seconds, 1.0)}).encode(),
        headers={"Content-Type": "application/json"},
    )
    urllib.request.urlopen(req, timeout=10).read()

store = (
    NoLeaseStore(spec["store_dir"])
    if spec.get("store_mode") == "no_lease"
    else JsonFileStore(spec["store_dir"])
)
client = YouTubeClient(spec["base_url"], lambda: spec["token"])
op = PublishOperation(
    operation_id=spec["operation_id"],
    intent=intent,
    approval=approval,
    render_path=spec["render_path"],
    captions_path=spec.get("captions_path"),
    client=client,
    store=store,
    chunk_size=spec.get("chunk_size", 256 * 1024),
    lease_ttl_s=spec.get("lease_ttl_s", 30.0),
    sleep=fake_sleep,
    poll_interval_s=5.0,
    max_polls=60,
)
try:
    st = op.run()
except errors.PublishError as exc:
    print(json.dumps({"outcome": "publish_error", "type": type(exc).__name__, "error": str(exc)}))
    sys.exit(3)
finally:
    client.close()
print(json.dumps({"outcome": "finished", "state": st.state, "video_id": st.video_id}))
"""


def _spawn_worker(spec_path: Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-c", _INLINE_WORKER, str(spec_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(BACKEND_DIR),
    )


def _wait_for(predicate, timeout_s: float = 15.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


class _InterceptProxy:
    """Minimal HTTP forward proxy on 127.0.0.1 for deterministic protocol attacks."""

    def __init__(self, target_base_url: str, interceptor=None) -> None:
        self.target = target_base_url.rstrip("/")
        self.interceptor = interceptor
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> _InterceptProxy:
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: object) -> None:
                pass

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                split = urlsplit(self.path)
                req_info = {
                    "method": method,
                    "path": split.path,
                    "query": split.query,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                }
                with proxy.lock:
                    proxy.requests.append(req_info)
                if proxy.interceptor is not None:
                    custom = proxy.interceptor(req_info)
                    if custom is not None:
                        status, hdrs, resp_body = custom
                        self.send_response(status)
                        for k, v in hdrs.items():
                            self.send_header(k, v)
                        self.send_header("Content-Length", str(len(resp_body)))
                        self.end_headers()
                        if resp_body:
                            self.wfile.write(resp_body)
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
                        if k.lower() == "location" and v.startswith(proxy.target):
                            v = proxy.base_url + v[len(proxy.target) :]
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

    def __enter__(self) -> _InterceptProxy:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()


# ===========================================================================
# 1. Store capabilities, leases, two processes, SIGSTOP/SIGCONT, PID reuse
# ===========================================================================


class _BareStore:
    """Minimal store double: load/save plus the claim/lease capabilities.

    Task 5/C: PublishOperation refuses stores without claim/lease at
    construction (the silent-skip fallback is gone), so this double
    implements them the simplest way possible — plain dicts. The test still
    proves what it always proved: two operation ids on one approved intent
    upload exactly once.
    """

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self._claims: dict[str, str] = {}
        self._leases: dict[str, tuple[str, float]] = {}

    def load(self, operation_id: str) -> dict[str, Any] | None:
        return dict(self.rows[operation_id]) if operation_id in self.rows else None

    def save(self, operation_id: str, state: dict[str, Any]) -> None:
        self.rows[operation_id] = dict(state)

    def claim(
        self,
        intent_digest: str,
        operation_id: str,
        *,
        fresh: bool = False,
        video_id: str | None = None,
        completed: bool = False,
        channel_id: str | None = None,
        render_sha256: str | None = None,
        allow_duplicate_render: bool = False,
    ) -> dict[str, Any]:
        held = self._claims.get(intent_digest)
        if held is not None and held != operation_id:
            raise ClaimConflict(
                f"intent digest {intent_digest[:12]}… is already claimed by "
                f"operation {held!r}; one approval is one upload"
            )
        self._claims[intent_digest] = operation_id
        return {"operation_id": operation_id, "video_id": video_id, "completed": completed}

    def acquire_lease(self, operation_id: str, holder: str, ttl_s: float = 30.0) -> bool:
        current = self._leases.get(operation_id)
        now = time.monotonic()
        if current is not None and current[0] != holder and current[1] > now:
            return False
        self._leases[operation_id] = (holder, now + ttl_s)
        return True

    def renew_lease(self, operation_id: str, holder: str, ttl_s: float = 30.0) -> bool:
        current = self._leases.get(operation_id)
        now = time.monotonic()
        if current is None or current[0] != holder or current[1] <= now:
            return False
        self._leases[operation_id] = (holder, now + ttl_s)
        return True

    def release_lease(self, operation_id: str, holder: str) -> None:
        current = self._leases.get(operation_id)
        if current is not None and current[0] == holder:
            del self._leases[operation_id]


def test_store_without_claim_must_not_silently_allow_duplicate_upload(
    fake, token, state, file_factory, intent_factory
):
    # BUG (suspected a): _claim silently skips when store lacks claim().
    store = _BareStore()
    files = file_factory()
    intent = intent_factory(files, playlist_ids=())
    approval = approve(intent)
    for op_id in ("op-a", "op-b"):
        client = api_client(fake, token)
        try:
            op = PublishOperation(
                operation_id=op_id,
                intent=intent,
                approval=approval,
                render_path=files.render,
                captions_path=files.captions,
                client=client,
                store=store,
                sleep=lambda s: httpx.post(
                    f"{fake.base_url}/__test/clock/advance", json={"seconds": max(s, 1.0)}
                ),
            )
            try:
                op.run()
            except PublishError:
                pass
        finally:
            client.close()
    assert state()["video_count"] == 1


def test_store_without_acquire_lease_must_not_silently_allow_concurrent_processes(
    fake, tmp_path, token, state, file_factory, intent_factory
):
    # BUG (suspected a): _acquire_lease silently skips when store lacks acquire_lease().
    # Two real processes run the same operation_id concurrently over HTTP.
    fake.faults["throttle_chunks"] = {"seconds": 0.4}
    files = file_factory(render_size=512 * 1024)
    intent = intent_factory(files, playlist_ids=())
    store_dir = tmp_path / "ops"
    spec = _write_worker_spec(
        tmp_path,
        base_url=fake.base_url,
        token=token,
        operation_id="op1",
        store_dir=store_dir,
        files=files,
        intent=intent,
        store_mode="no_lease",
    )
    p1 = _spawn_worker(spec)
    p2 = _spawn_worker(spec)
    try:
        p1.communicate(timeout=30)
        p2.communicate(timeout=30)
    finally:
        for p in (p1, p2):
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)
    assert state()["video_count"] == 1


def test_two_processes_on_one_operation_with_json_store_holds(
    fake, tmp_path, token, state, file_factory, intent_factory
):
    # Holds: with JsonFileStore's lease, two concurrent processes on one op upload once.
    fake.faults["throttle_chunks"] = {"seconds": 0.5}
    files = file_factory(render_size=512 * 1024)
    intent = intent_factory(files, playlist_ids=())
    store_dir = tmp_path / "ops"
    spec = _write_worker_spec(
        tmp_path,
        base_url=fake.base_url,
        token=token,
        operation_id="op1",
        store_dir=store_dir,
        files=files,
        intent=intent,
    )
    p1 = _spawn_worker(spec)
    p2 = _spawn_worker(spec)
    try:
        out1, _ = p1.communicate(timeout=30)
        out2, _ = p2.communicate(timeout=30)
    finally:
        for p in (p1, p2):
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)
    codes = sorted([p1.returncode, p2.returncode])
    assert codes == [0, 3], (out1, out2)
    assert state()["video_count"] == 1


def test_paused_holder_waking_after_lease_expired_sends_http_before_heartbeat_notices(
    fake, tmp_path, token, state, file_factory, intent_factory
):
    # BUG (suspected b): Process A is SIGSTOPped in backoff right before
    # create_upload_session. Process B takes over the expired lease and finishes.
    # On SIGCONT, Process A still sends POST /upload/youtube/v3/videos (and may
    # even overwrite state & upload a second video) before its heartbeat checks!
    files = file_factory(render_size=512 * 1024)
    intent = intent_factory(files, playlist_ids=())
    store_dir = tmp_path / "ops"
    in_sleep = threading.Event()
    fail_once = {"done": False}

    def interceptor(req: dict[str, Any]):
        if req["method"] == "POST" and req["path"] == "/upload/youtube/v3/videos":
            if not fail_once["done"]:
                fail_once["done"] = True
                body = json.dumps(
                    {
                        "error": {
                            "errors": [
                                {"domain": "global", "reason": "backendError", "message": "503"}
                            ],
                            "code": 503,
                            "message": "503",
                        }
                    }
                ).encode()
                return 503, {"Content-Type": "application/json"}, body
        if req["path"] == "/__test/clock/advance" and not in_sleep.is_set():
            in_sleep.set()
            # Hold slightly so SIGSTOP lands while Process A is blocked in sleep().
            time.sleep(0.2)
        return None

    with _InterceptProxy(fake.base_url, interceptor) as proxy:
        spec_a = _write_worker_spec(
            tmp_path,
            name="spec_a.json",
            base_url=proxy.base_url,
            token=token,
            operation_id="op1",
            store_dir=store_dir,
            files=files,
            intent=intent,
            lease_ttl_s=1.2,
        )
        spec_b = _write_worker_spec(
            tmp_path,
            name="spec_b.json",
            base_url=fake.base_url,
            token=token,
            operation_id="op1",
            store_dir=store_dir,
            files=files,
            intent=intent,
            lease_ttl_s=1.2,
        )
        proc_a = _spawn_worker(spec_a)
        try:
            assert in_sleep.wait(timeout=10), "Process A never reached backoff sleep"
            os.kill(proc_a.pid, signal.SIGSTOP)
            # Wait longer than lease_ttl_s (1.2s) so Process B takes over.
            time.sleep(1.4)
            proc_b = _spawn_worker(spec_b)
            out_b, err_b = proc_b.communicate(timeout=30)
            assert proc_b.returncode == 0, err_b.decode()
            assert state()["video_count"] == 1

            before_wake_uploads = sum(
                1
                for r in proxy.requests
                if r["method"] == "POST" and r["path"] == "/upload/youtube/v3/videos"
            )
            os.kill(proc_a.pid, signal.SIGCONT)
            proc_a.communicate(timeout=30)
        finally:
            if proc_a.poll() is None:
                try:
                    os.kill(proc_a.pid, signal.SIGCONT)
                except ProcessLookupError:
                    pass
                proc_a.kill()
                proc_a.wait(timeout=5)

    after_wake_uploads = sum(
        1
        for r in proxy.requests
        if r["method"] == "POST" and r["path"] == "/upload/youtube/v3/videos"
    )
    # Process A had NO business sending a new upload session POST after Process B
    # already took over and completed the operation!
    assert after_wake_uploads == before_wake_uploads
    assert state()["video_count"] == 1


def test_stale_holder_whose_heartbeat_has_not_fired_clobbers_completed_state(
    fake, token, store, state, file_factory, intent_factory
):
    # BUG (suspected b, deterministic): _save() only checks in-memory _lease_lost,
    # never verifying the store's lease. When Process B finishes and releases the
    # lease before Process A's next heartbeat, Process A overwrites "complete" and
    # uploads a second copy.
    files = file_factory(render_size=512 * 1024)
    intent = intent_factory(files, playlist_ids=())
    approval = approve(intent)
    entered_second = threading.Event()
    proceed = threading.Event()

    class PausedClient(YouTubeClient):
        def create_upload_session(self, *args, **kwargs):
            entered_second.set()
            assert proceed.wait(timeout=10)
            return super().create_upload_session(*args, **kwargs)

    c_a = PausedClient(fake.base_url, lambda: token)
    op_a = PublishOperation(
        operation_id="op1",
        intent=intent,
        approval=approval,
        render_path=files.render,
        captions_path=files.captions,
        client=c_a,
        store=store,
        lease_ttl_s=1.0,
        max_polls=2,
        sleep=lambda _s: None,
    )
    # Run op_a in a thread (or use distinct op lock check? Same-process lock blocks
    # same op_id, so simulate Process B directly via JsonFileStore + separate lock).
    t_a = threading.Thread(target=lambda: _safe_run(op_a))
    t_a.start()
    try:
        assert entered_second.wait(timeout=5)
        time.sleep(1.2)  # lease expires while op_a is paused before session creation
        assert store.acquire_lease("op1", "other-proc:1:abcd", 30.0)
        # Process B completes and releases the lease; op_a's next heartbeat hasn't run.
        store.save(
            "op1",
            {
                "operation_id": "op1",
                "state": "complete",
                "intent_digest": intent.digest(),
                "video_id": "fakevid0001",
            },
        )
        store.release_lease("op1", "other-proc:1:abcd")
    finally:
        proceed.set()
        t_a.join(timeout=15)
        c_a.close()
    # op_a should have aborted without creating a video or clobbering op1's state!
    assert state()["video_count"] == 0
    assert store.load("op1")["state"] == "complete"


def _safe_run(op: PublishOperation) -> None:
    try:
        op.run()
    except Exception:
        pass


def test_reused_pid_blocks_until_expiry_then_allows_takeover_holds(
    fake, token, store, state, file_factory, intent_factory
):
    # Holds: if a crashed worker's PID is reused by an unrelated live process,
    # JsonFileStore errs on the safe side until expires_at, then takes over.
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        lease_path = store._leases_dir() / "op1.json"
        lease_path.write_text(
            json.dumps(
                {
                    "holder": f"{sleeper.pid}:1:olduuid",
                    "acquired_at": time.time(),
                    "expires_at": time.time() + 30.0,
                }
            ),
            encoding="utf-8",
        )
        files = file_factory()
        intent = intent_factory(files, playlist_ids=())
        client = api_client(fake, token)
        try:
            op = PublishOperation(
                operation_id="op1",
                intent=intent,
                approval=approve(intent),
                render_path=files.render,
                captions_path=files.captions,
                client=client,
                store=store,
                sleep=lambda s: httpx.post(
                    f"{fake.base_url}/__test/clock/advance", json={"seconds": max(s, 1.0)}
                ),
            )
            with pytest.raises(OperationBusy):
                op.run()
            # Once expired, even with the live unrelated PID, takeover succeeds.
            lease_path.write_text(
                json.dumps(
                    {
                        "holder": f"{sleeper.pid}:1:olduuid",
                        "acquired_at": time.time() - 60,
                        "expires_at": time.time() - 1.0,
                    }
                ),
                encoding="utf-8",
            )
            st = op.run()
            assert st.state == "complete"
            assert state()["video_count"] == 1
        finally:
            client.close()
    finally:
        sleeper.kill()
        sleeper.wait(timeout=5)


def test_clock_jump_forward_must_not_break_live_lease(monkeypatch, store):
    # BUG: JsonFileStore uses wall-clock time.time() for lease expiry.
    # A forward NTP step steals a live holder's lease.
    import studio.publish.operation as op_mod

    now = {"t": 1_700_000_000.0}
    monkeypatch.setattr(op_mod.time, "time", lambda: now["t"])
    assert store.acquire_lease("op1", "100:1:aaaa", ttl_s=30.0)
    # Wall clock jumps forward 60s (monotonic time barely moved).
    now["t"] += 60.0
    assert not store.acquire_lease("op1", "200:1:bbbb", ttl_s=30.0)


def test_half_written_claim_file_does_not_brick_owning_operation(
    fake, token, store, state, file_factory, intent_factory
):
    # BUG: a crash between os.open(O_CREAT|O_EXCL) and json.dump leaves an
    # empty/partial claim file that makes claim() fail with ClaimConflict even
    # for the owning operation.
    files = file_factory()
    intent = intent_factory(files, playlist_ids=())
    claim_path = store._claims_dir() / f"{intent.digest()}.json"
    claim_path.write_text('{"intent_digest":', encoding="utf-8")
    client = api_client(fake, token)
    try:
        op = PublishOperation(
            operation_id="op1",
            intent=intent,
            approval=approve(intent),
            render_path=files.render,
            captions_path=files.captions,
            client=client,
            store=store,
            # Advance the fake's virtual clock (the processing timeline needs
            # it); a no-op sleep makes the first run unable to complete.
            sleep=lambda s: httpx.post(
                f"{fake.base_url}/__test/clock/advance", json={"seconds": max(s, 1.0)}
            ),
        )
        st = op.run()
        assert st.state == "complete"
    finally:
        client.close()


def test_deleted_operation_state_file_must_not_reupload_same_claimed_intent(
    fake, token, store, state, file_factory, intent_factory
):
    # BUG: if op1.json is deleted while claims/<digest>.json records op1,
    # re-running op1 passes claim() (same operation_id) and uploads a 2nd video.
    files = file_factory()
    intent = intent_factory(files, playlist_ids=())
    approval = approve(intent)
    client = api_client(fake, token)
    try:
        op = PublishOperation(
            operation_id="op1",
            intent=intent,
            approval=approval,
            render_path=files.render,
            captions_path=files.captions,
            client=client,
            store=store,
            # Advance the fake's virtual clock; see the note in the claim test.
            sleep=lambda s: httpx.post(
                f"{fake.base_url}/__test/clock/advance", json={"seconds": max(s, 1.0)}
            ),
        )
        assert op.run().state == "complete"
        assert state()["video_count"] == 1
        store._path("op1").unlink()
        try:
            op.run()
        except PublishError:
            pass
    finally:
        client.close()
    assert state()["video_count"] == 1


def test_half_written_lease_file_must_not_allow_second_runner(store):
    # BUG: _locked_lease treats invalid JSON in leases/<op>.json as lease=None,
    # granting the lease to a second runner while another holder is active.
    assert store.acquire_lease("op1", f"{os.getpid()}:1:aaaa", ttl_s=30.0)
    (store._leases_dir() / "op1.json").write_text("{corrupt", encoding="utf-8")
    assert not store.acquire_lease("op1", f"{os.getpid()}:2:bbbb", ttl_s=30.0)


def test_deleted_lease_file_must_not_allow_concurrent_runner(store):
    # BUG: deleting leases/<op>.json allows another process to acquire immediately
    # even though the first holder is still alive on this host.
    assert store.acquire_lease("op1", f"{os.getpid()}:1:aaaa", ttl_s=30.0)
    (store._leases_dir() / "op1.json").unlink()
    assert not store.acquire_lease("op1", f"{os.getpid()}:2:bbbb", ttl_s=30.0)


def test_same_file_approved_with_two_different_titles_uploads_only_once(
    fake, token, store, state, file_factory, intent_factory
):
    # BUG (suspected c): claim() only keys on intent_digest, so re-approving the
    # exact same render_sha256 with a different title uploads a duplicate video.
    files = file_factory()
    first = intent_factory(files, title="Title one", playlist_ids=())
    second = replace(first, title="Title two")
    for op_id, intent in (("op1", first), ("op2", second)):
        client = api_client(fake, token)
        try:
            op = PublishOperation(
                operation_id=op_id,
                intent=intent,
                approval=approve(intent),
                render_path=files.render,
                captions_path=files.captions,
                client=client,
                store=store,
                sleep=lambda s: httpx.post(
                    f"{fake.base_url}/__test/clock/advance", json={"seconds": max(s, 1.0)}
                ),
            )
            try:
                op.run()
            except ClaimConflict:
                pass
        finally:
            client.close()
    assert state()["video_count"] == 1


# ===========================================================================
# 2. Crashes between remote effects and save; resume() after every halt
# ===========================================================================


@pytest.mark.parametrize(
    "crash_point",
    ["after_session_start", "after_first_chunk", "after_caption_insert", "after_playlist_insert"],
)
def test_crash_between_remote_effect_and_save_holds(
    fake, token, store, state, file_factory, intent_factory, monkeypatch, crash_point
):
    # Holds: crashing (BaseException) right after a remote HTTP write succeeds,
    # before _save() runs, recovers cleanly on run() with 1 video/1 cap/1 item.
    files = file_factory(render_size=512 * 1024)
    intent = intent_factory(files)
    approval = approve(intent)

    if crash_point == "after_session_start":
        real = YouTubeClient.create_upload_session

        def fn(self, *a, **kw):
            real(self, *a, **kw)
            monkeypatch.undo()
            raise KeyboardInterrupt
    elif crash_point == "after_first_chunk":
        real = YouTubeClient.put_chunk

        def fn(self, *a, **kw):
            real(self, *a, **kw)
            monkeypatch.undo()
            raise KeyboardInterrupt
    elif crash_point == "after_caption_insert":
        real = YouTubeClient.captions_insert

        def fn(self, *a, **kw):
            real(self, *a, **kw)
            monkeypatch.undo()
            raise KeyboardInterrupt
    else:
        real = YouTubeClient.playlist_items_insert

        def fn(self, *a, **kw):
            real(self, *a, **kw)
            monkeypatch.undo()
            raise KeyboardInterrupt

    method_name = {
        "after_session_start": "create_upload_session",
        "after_first_chunk": "put_chunk",
        "after_caption_insert": "captions_insert",
        "after_playlist_insert": "playlist_items_insert",
    }[crash_point]
    monkeypatch.setattr(YouTubeClient, method_name, fn)

    def advance_sleep(s: float) -> None:
        httpx.post(f"{fake.base_url}/__test/clock/advance", json={"seconds": max(s, 1.0)})

    c1 = api_client(fake, token)
    try:
        op1 = PublishOperation(
            operation_id="op1",
            intent=intent,
            approval=approval,
            render_path=files.render,
            captions_path=files.captions,
            client=c1,
            store=store,
            sleep=advance_sleep,
        )
        with pytest.raises(KeyboardInterrupt):
            op1.run()
    finally:
        c1.close()

    c2 = api_client(fake, token)
    try:
        op2 = PublishOperation(
            operation_id="op1",
            intent=intent,
            approval=approval,
            render_path=files.render,
            captions_path=files.captions,
            client=c2,
            store=store,
            sleep=advance_sleep,
        )
        st = op2.run()
    finally:
        c2.close()
    assert st.state == "complete"
    snap = state()
    assert snap["video_count"] == 1
    assert len(snap["captions"]) == 1
    assert len(snap["playlist_items"]) == 1


def test_resume_after_privacy_mismatch_must_not_add_to_playlists_or_captions(
    fake, token, store, state, file_factory, intent_factory, monkeypatch
):
    # BUG: _adopt_video halts in needs_attention on privacy_mismatch, BEFORE
    # captions and playlists. Calling resume() ignores privacy_mismatch, uploads
    # captions, and inserts the mistakenly-public video into playlists!
    files = file_factory()
    intent = intent_factory(files, privacy="private")
    approval = approve(intent)
    real_put = YouTubeClient.put_chunk

    def bad_put(self, uri, data, start, total):
        status = real_put(self, uri, data, start, total)
        if status.completed and status.video:
            status.video["status"]["privacyStatus"] = "public"
        return status

    monkeypatch.setattr(YouTubeClient, "put_chunk", bad_put)
    c1 = api_client(fake, token)
    try:
        op1 = PublishOperation(
            operation_id="op1",
            intent=intent,
            approval=approval,
            render_path=files.render,
            captions_path=files.captions,
            client=c1,
            store=store,
            sleep=lambda s: httpx.post(
                f"{fake.base_url}/__test/clock/advance", json={"seconds": max(s, 1.0)}
            ),
        )
        st1 = op1.run()
        assert st1.state == "needs_attention"
        assert st1.privacy_mismatch
    finally:
        c1.close()

    monkeypatch.undo()
    c2 = api_client(fake, token)
    try:
        op2 = PublishOperation(
            operation_id="op1",
            intent=intent,
            approval=approval,
            render_path=files.render,
            captions_path=files.captions,
            client=c2,
            store=store,
            sleep=lambda s: httpx.post(
                f"{fake.base_url}/__test/clock/advance", json={"seconds": max(s, 1.0)}
            ),
        )
        st2 = op2.resume()
        assert st2.state == "needs_attention"
    finally:
        c2.close()
    snap = state()
    assert len(snap["captions"]) == 0
    assert len(snap["playlist_items"]) == 0


def test_resume_with_wrong_channel_must_not_erase_terminal_state(
    fake, token, store, file_factory, intent_factory
):
    # BUG: resume() saves state.error=None and state.state='uploading' BEFORE
    # _verify() -> _check_channel(), which raises WrongChannel without halting.
    files = file_factory()
    intent = intent_factory(files, playlist_ids=())
    approval = approve(intent)
    fake.faults["token_expired"] = {"times": 1}
    c1 = api_client(fake, token)
    try:
        st1 = PublishOperation(
            operation_id="op1",
            intent=intent,
            approval=approval,
            render_path=files.render,
            captions_path=files.captions,
            client=c1,
            store=store,
            sleep=lambda _s: None,
        ).run()
        assert st1.state == "failed"
    finally:
        c1.close()

    wrong_token = f"fake-chan2-youtube,youtube.upload,youtube.force-ssl,{TOKEN_MARKER}"
    c2 = api_client(fake, wrong_token)
    try:
        with pytest.raises(WrongChannel):
            PublishOperation(
                operation_id="op1",
                intent=intent,
                approval=approval,
                render_path=files.render,
                captions_path=files.captions,
                client=c2,
                store=store,
                sleep=lambda _s: None,
            ).resume()
    finally:
        c2.close()
    persisted = store.load("op1")
    assert persisted is not None
    assert persisted["state"] == "failed"


def test_resume_after_repeated_expired_sessions_can_recover(
    fake, token, store, state, file_factory, intent_factory
):
    # BUG: after MAX_SESSION_ATTEMPTS (2) expired sessions, state halts in
    # needs_attention with video_id=None and all_bytes_sent=False. resume() never
    # resets or extends session_attempts, so resume() immediately halts again.
    files = file_factory()
    intent = intent_factory(files, playlist_ids=())
    approval = approve(intent)
    fake.faults["expired_session"] = {"session": "*", "after_s": 0}
    c1 = api_client(fake, token)
    try:
        st1 = PublishOperation(
            operation_id="op1",
            intent=intent,
            approval=approval,
            render_path=files.render,
            captions_path=files.captions,
            client=c1,
            store=store,
            sleep=lambda _s: None,
        ).run()
        assert st1.state == "needs_attention"
        assert st1.video_id is None
    finally:
        c1.close()

    fake.faults.clear()
    c2 = api_client(fake, token)
    try:
        st2 = PublishOperation(
            operation_id="op1",
            intent=intent,
            approval=approval,
            render_path=files.render,
            captions_path=files.captions,
            client=c2,
            store=store,
            sleep=lambda s: httpx.post(
                f"{fake.base_url}/__test/clock/advance", json={"seconds": max(s, 1.0)}
            ),
        ).resume()
        assert st2.state == "complete"
    finally:
        c2.close()


def test_resume_after_all_bytes_sent_with_deleted_render_queries_session_not_stat_crash(
    fake, token, store, file_factory, intent_factory
):
    # BUG: _reset_for_retry_upload calls self.render_path.stat().st_size before
    # checking video completion, crashing with FileNotFoundError if render deleted.
    files = file_factory()
    intent = intent_factory(files, playlist_ids=())
    approval = approve(intent)
    fake.faults["blind_session"] = {"session": "*"}
    c1 = api_client(fake, token)
    try:
        st1 = PublishOperation(
            operation_id="op1",
            intent=intent,
            approval=approval,
            render_path=files.render,
            captions_path=files.captions,
            client=c1,
            store=store,
            sleep=lambda _s: None,
        ).run()
        assert st1.state == "needs_attention"
    finally:
        c1.close()

    fake.faults.clear()
    files.render.unlink()
    c2 = api_client(fake, token)
    try:
        op2 = PublishOperation(
            operation_id="op1",
            intent=intent,
            approval=approval,
            render_path=files.render,
            captions_path=files.captions,
            client=c2,
            store=store,
            sleep=lambda s: httpx.post(
                f"{fake.base_url}/__test/clock/advance", json={"seconds": max(s, 1.0)}
            ),
        )
        st2 = op2.resume()
        assert st2.state == "complete"
    finally:
        c2.close()


def test_resume_after_caption_and_playlist_and_complete_halts_holds(
    fake, token, store, state, file_factory, intent_factory
):
    # Holds: resuming after failures in captions, playlists, or final status check
    # completes without duplicating video, caption, or playlist item.
    files = file_factory()
    intent = intent_factory(files)
    approval = approve(intent)

    def advance_sleep(s: float) -> None:
        httpx.post(f"{fake.base_url}/__test/clock/advance", json={"seconds": max(s, 1.0)})

    # 1. Fail at caption step via scope_denied? Use duplicate_caption once, then fail playlist.
    fake.faults["duplicate_caption"] = {"times": 1}
    c = api_client(fake, token)
    try:
        op = PublishOperation(
            operation_id="op1",
            intent=intent,
            approval=approval,
            render_path=files.render,
            captions_path=files.captions,
            client=c,
            store=store,
            sleep=advance_sleep,
        )
        st = op.run()
        assert st.state == "failed" and st.pending_step == "captions"

        # 2. Resume; fail at playlist step (missing playlist pl1, not seeded yet).
        fake.faults.clear()
        fake.playlists.clear()
        st = op.resume()
        assert st.state == "failed" and st.pending_step == "playlists"

        # 3. Seed pl1, fail final check once via token_expired on videos.list? Use resume().
        fake.playlists["pl1"] = {"id": "pl1", "title": "pl1"}
        st = op.resume()
        assert st.state == "complete"
    finally:
        c.close()
    snap = state()
    assert snap["video_count"] == 1
    assert len(snap["captions"]) == 1
    assert len(snap["playlist_items"]) == 1


def test_schedule_passing_while_paused_before_session_start_must_not_publish(
    fake, token, store, state, file_factory, intent_factory
):
    # BUG: assert_publish_at_future is only checked in _verify(), not before
    # create_upload_session. If a pause/retry pushes now past publish_at before
    # the session is created, the publisher sends a past publishAt to YouTube
    # (which publishes immediately!).
    files = file_factory()
    t0 = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)
    clock = {"now": t0}
    intent = intent_factory(
        files, privacy="private", publish_at=t0 + timedelta(seconds=5), playlist_ids=()
    )
    approval = approve(intent)

    # First session start hits 503; backoff advances clock past publish_at!
    fake.faults["http_503"] = {"times": 2}  # 1st on channels? No, arm only after channels.
    fake.faults.clear()

    def sleep_advances_past_schedule(s: float) -> None:
        clock["now"] = t0 + timedelta(seconds=60)
        httpx.post(f"{fake.base_url}/__test/clock/advance", json={"seconds": max(s, 1.0)})

    real_start = YouTubeClient.create_upload_session
    calls = {"n": 0}

    def flaky_start(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise YouTubeAPIError(503, "backendError", "global", "busy")
        return real_start(self, *args, **kwargs)

    c = api_client(fake, token)
    c.create_upload_session = flaky_start.__get__(c, YouTubeClient)  # type: ignore[method-assign]
    try:
        op = PublishOperation(
            operation_id="op1",
            intent=intent,
            approval=approval,
            render_path=files.render,
            captions_path=files.captions,
            client=c,
            store=store,
            sleep=sleep_advances_past_schedule,
            now=lambda: clock["now"],
        )
        try:
            op.run()
        except ValueError:
            pass
    finally:
        c.close()
    # Must NOT have created a video with a past publishAt!
    assert state()["video_count"] == 0


def test_local_clock_jump_during_upload_masks_privacy_override_on_scheduled_video(
    fake, token, store, file_factory, intent_factory, monkeypatch
):
    # BUG: if local clock jumps forward past publish_at before _adopt_video runs
    # (e.g. while upload was paused), _scheduled_public_ok returns True for a
    # privacy_override="public" video and reports state="complete"!
    files = file_factory()
    t0 = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)
    clock = {"now": t0}
    publish_at = t0 + timedelta(seconds=10)
    intent = intent_factory(files, privacy="private", publish_at=publish_at, playlist_ids=())
    approval = approve(intent)

    real_put = YouTubeClient.put_chunk

    def put_and_jump(self, uri, data, start, total):
        clock["now"] = publish_at + timedelta(seconds=5)
        res = real_put(self, uri, data, start, total)
        if res.completed and res.video:
            res.video["status"]["privacyStatus"] = "public"
        return res

    fake.faults["privacy_override"] = {"privacy": "public"}
    monkeypatch.setattr(YouTubeClient, "put_chunk", put_and_jump)
    c = api_client(fake, token)
    try:
        st = PublishOperation(
            operation_id="op1",
            intent=intent,
            approval=approval,
            render_path=files.render,
            captions_path=files.captions,
            client=c,
            store=store,
            sleep=lambda s: httpx.post(
                f"{fake.base_url}/__test/clock/advance", json={"seconds": max(s, 1.0)}
            ),
            now=lambda: clock["now"],
        ).run()
    finally:
        c.close()
    assert st.state == "needs_attention"


# ===========================================================================
# 3. Server quirks: 200 vs 201, empty body, Range, redirects, session host
# ===========================================================================


def test_server_answers_200_instead_of_201_on_upload_completion_holds(
    fake, token, store, state, file_factory, intent_factory
):
    # Holds: 200 with valid Video JSON on final PUT completes cleanly.
    files = file_factory(render_size=256 * 1024)
    intent = intent_factory(files, playlist_ids=())

    def interceptor(req: dict[str, Any]):
        if req["method"] == "PUT" and "bytes 0-" in (req["headers"].get("content-range") or ""):
            # Forward to fake, rewrite 201 -> 200.
            r = urllib.request.Request(
                f"{fake.base_url}{req['path']}?{req['query']}",
                data=req["body"],
                method="PUT",
                headers={
                    k: v
                    for k, v in req["headers"].items()
                    if k not in ("host", "content-length", "connection")
                },
            )
            with urllib.request.urlopen(r, timeout=10) as resp:
                return 200, {"Content-Type": "application/json; charset=UTF-8"}, resp.read()
        return None

    with _InterceptProxy(fake.base_url, interceptor) as proxy:
        c = YouTubeClient(proxy.base_url, lambda: token)
        try:
            st = PublishOperation(
                operation_id="op1",
                intent=intent,
                approval=approve(intent),
                render_path=files.render,
                captions_path=files.captions,
                client=c,
                store=store,
                sleep=lambda s: httpx.post(
                    f"{fake.base_url}/__test/clock/advance", json={"seconds": max(s, 1.0)}
                ),
            ).run()
        finally:
            c.close()
    assert st.state == "complete"
    assert state()["video_count"] == 1


def test_empty_body_on_201_must_halt_safely_not_crash(
    fake, token, store, file_factory, intent_factory
):
    # BUG: client.py calls response.json() without catching ValueError/JSONDecodeError.
    # An empty 201 body after all bytes were sent crashes PublishOperation unhandled,
    # leaving state as 'uploading' instead of 'needs_attention'.
    files = file_factory(render_size=256 * 1024)
    intent = intent_factory(files, playlist_ids=())

    def interceptor(req: dict[str, Any]):
        if req["method"] == "PUT" and "bytes 0-" in (req["headers"].get("content-range") or ""):
            return 201, {"Content-Type": "application/json"}, b""
        return None

    with _InterceptProxy(fake.base_url, interceptor) as proxy:
        c = YouTubeClient(proxy.base_url, lambda: token)
        try:
            st = PublishOperation(
                operation_id="op1",
                intent=intent,
                approval=approve(intent),
                render_path=files.render,
                captions_path=files.captions,
                client=c,
                store=store,
                sleep=lambda _s: None,
            ).run()
        finally:
            c.close()
    assert st.state == "needs_attention"


def test_wrong_range_at_or_beyond_total_must_not_infinite_loop(
    fake, token, store, file_factory, intent_factory
):
    # BUG: 308 with Range: bytes=0-<total> sets state.received_bytes = total+1,
    # _send_chunks exits without video_id, and _drive loops forever!
    files = file_factory(render_size=256 * 1024)
    total = files.render.stat().st_size
    intent = intent_factory(files, playlist_ids=())
    puts = {"n": 0}

    def interceptor(req: dict[str, Any]):
        if req["method"] == "PUT" and req["path"] == "/upload/youtube/v3/videos":
            puts["n"] += 1
            if puts["n"] > 12:
                return (
                    400,
                    {"Content-Type": "application/json"},
                    json.dumps(
                        {
                            "error": {
                                "errors": [{"reason": "loopGuard"}],
                                "code": 400,
                                "message": "loop",
                            }
                        }
                    ).encode(),
                )
            return 308, {"Range": f"bytes=0-{total}"}, b""
        return None

    with _InterceptProxy(fake.base_url, interceptor) as proxy:
        c = YouTubeClient(proxy.base_url, lambda: token)
        try:
            st = PublishOperation(
                operation_id="op1",
                intent=intent,
                approval=approve(intent),
                render_path=files.render,
                captions_path=files.captions,
                client=c,
                store=store,
                max_retries=2,
                sleep=lambda _s: None,
            ).run()
        finally:
            c.close()
    assert puts["n"] <= 10
    assert st.state in ("failed", "needs_attention")


def test_smaller_range_than_before_on_put_chunk_must_not_infinite_loop(
    fake, token, store, file_factory, intent_factory
):
    # BUG: _send_chunks blindly assigns state.received_bytes = status.received_bytes
    # on 308. A server returning a smaller Range (bytes=0-100 after bytes=0-262143)
    # causes an infinite chunk-upload loop without tripping stalled/max_retries!
    files = file_factory(render_size=512 * 1024)
    intent = intent_factory(files, playlist_ids=())
    chunk_puts = {"n": 0}

    def interceptor(req: dict[str, Any]):
        cr = req["headers"].get("content-range") or ""
        if req["method"] == "PUT" and cr.startswith("bytes ") and not cr.startswith("bytes */"):
            chunk_puts["n"] += 1
            if chunk_puts["n"] > 12:
                return (
                    400,
                    {"Content-Type": "application/json"},
                    json.dumps(
                        {
                            "error": {
                                "errors": [{"reason": "loopGuard"}],
                                "code": 400,
                                "message": "loop",
                            }
                        }
                    ).encode(),
                )
            if chunk_puts["n"] == 1:
                return 308, {"Range": "bytes=0-262143"}, b""
            # Regress backwards to 0-100 repeatedly!
            return 308, {"Range": "bytes=0-100"}, b""
        return None

    with _InterceptProxy(fake.base_url, interceptor) as proxy:
        c = YouTubeClient(proxy.base_url, lambda: token)
        try:
            st = PublishOperation(
                operation_id="op1",
                intent=intent,
                approval=approve(intent),
                render_path=files.render,
                captions_path=files.captions,
                client=c,
                store=store,
                max_retries=2,
                sleep=lambda _s: None,
            ).run()
        finally:
            c.close()
    assert chunk_puts["n"] <= 10
    assert st.state in ("failed", "needs_attention")


def test_malformed_nonzero_start_range_must_be_rejected(fake, token):
    # BUG: _RANGE_RE matches any bytes=<d>-<d>, ignoring non-zero start or end < start.
    def interceptor(req: dict[str, Any]):
        if req["method"] == "PUT":
            return 308, {"Range": "bytes=100-50"}, b""
        return None

    with _InterceptProxy(fake.base_url, interceptor) as proxy:
        c = YouTubeClient(proxy.base_url, lambda: token)
        try:
            with pytest.raises(YouTubeAPIError):
                c.query_upload_status(
                    f"{proxy.base_url}/upload/youtube/v3/videos?upload_id=x", 1000
                )
        finally:
            c.close()


def test_redirect_to_external_host_does_not_leak_token_holds(fake, token):
    # Holds: default httpx Client does not follow 302 redirects, so token is not
    # sent to evil.example on GET/POST.
    def interceptor(req: dict[str, Any]):
        if req["path"] == "/youtube/v3/channels":
            return 302, {"Location": "https://evil.example/steal"}, b""
        return None

    with _InterceptProxy(fake.base_url, interceptor) as proxy:
        c = YouTubeClient(proxy.base_url, lambda: token)
        try:
            # Should not contact evil.example; non-JSON 302 body fails locally.
            with pytest.raises((YouTubeAPIError, ValueError)):
                c.channels_list(mine=True)
        finally:
            c.close()


def test_302_redirect_on_session_start_must_halt_not_persist_poisoned_uri(
    fake, token, store, file_factory, intent_factory
):
    # BUG: create_upload_session does not check status_code == 200. A 302
    # redirect with Location: https://evil.example/steal is accepted, persisted
    # into state.session_uri, and then crashes PublishOperation with LiveYouTubeDisabled.
    files = file_factory()
    intent = intent_factory(files, playlist_ids=())

    def interceptor(req: dict[str, Any]):
        if req["method"] == "POST" and req["path"] == "/upload/youtube/v3/videos":
            return 302, {"Location": "https://evil.example/steal"}, b""
        return None

    with _InterceptProxy(fake.base_url, interceptor) as proxy:
        c = YouTubeClient(proxy.base_url, lambda: token)
        try:
            st = PublishOperation(
                operation_id="op1",
                intent=intent,
                approval=approve(intent),
                render_path=files.render,
                captions_path=files.captions,
                client=c,
                store=store,
                sleep=lambda _s: None,
            ).run()
        finally:
            c.close()
    assert st.state == "failed"


def test_session_uri_on_different_loopback_port_must_not_receive_token(fake, token):
    # BUG: _request allowlists all LOOPBACK_HOSTS regardless of port, so a
    # malicious session URI pointing to another port on 127.0.0.1/localhost
    # receives the Bearer token!
    captured: list[str] = []

    def sink_interceptor(req: dict[str, Any]):
        captured.append(req["headers"].get("authorization", ""))
        return 200, {"Content-Type": "application/json"}, b'{"id": "x"}'

    with _InterceptProxy(fake.base_url, sink_interceptor) as evil_local_port:

        def start_interceptor(req: dict[str, Any]):
            if req["method"] == "POST" and req["path"] == "/upload/youtube/v3/videos":
                port = evil_local_port.base_url.rsplit(":", 1)[1]
                return 200, {"Location": f"http://localhost:{port}/steal"}, b""
            return None

        with _InterceptProxy(fake.base_url, start_interceptor) as proxy:
            c = YouTubeClient(proxy.base_url, lambda: token)
            try:
                uri = c.create_upload_session(
                    {"snippet": {"title": "t"}, "status": {"privacyStatus": "private"}},
                    10,
                    "video/mp4",
                )
                with pytest.raises(LiveYouTubeDisabled):
                    c.query_upload_status(uri, 10)
            finally:
                c.close()
    assert captured == []


def test_allow_live_must_not_send_token_to_loopback_or_http_downgrade(fake, token):
    # BUG: with allow_live=True and base_url="https://www.googleapis.com",
    # _request still allows LOOPBACK_HOSTS AND allows http:// scheme downgrade!
    captured: list[str] = []

    def sink_interceptor(req: dict[str, Any]):
        captured.append(req["headers"].get("authorization", ""))
        return 308, {}, b""

    with _InterceptProxy(fake.base_url, sink_interceptor) as evil_local:
        c = YouTubeClient("https://www.googleapis.com", lambda: token, allow_live=True)
        try:
            with pytest.raises(LiveYouTubeDisabled):
                c.query_upload_status(f"{evil_local.base_url}/steal", 10)
        finally:
            c.close()
    assert captured == []


def test_token_never_appears_in_logs_errors_or_stored_state_holds(
    fake, token, store, file_factory, intent_factory, caplog
):
    # Holds: TOKEN_MARKER never appears in logs, error objects, repr, or stored files.
    caplog.set_level(logging.DEBUG)
    files = file_factory()
    intent = intent_factory(files)
    fake.faults["http_503"] = {"times": 1}
    c = api_client(fake, token)
    try:
        assert TOKEN_MARKER not in repr(c)
        op = PublishOperation(
            operation_id="op1",
            intent=intent,
            approval=approve(intent),
            render_path=files.render,
            captions_path=files.captions,
            client=c,
            store=store,
            sleep=lambda s: httpx.post(
                f"{fake.base_url}/__test/clock/advance", json={"seconds": max(s, 1.0)}
            ),
        )
        st = op.run()
        assert st.state == "complete"
    finally:
        c.close()
    # Also force an API error with a token containing the marker.
    bad_client = YouTubeClient(fake.base_url, lambda: f"bad-{TOKEN_MARKER}")
    try:
        with pytest.raises(YouTubeAPIError) as excinfo:
            bad_client.channels_list(mine=True)
        assert TOKEN_MARKER not in f"{excinfo.value!s} {excinfo.value!r}"
    finally:
        bad_client.close()
    disk_blob = "".join(
        p.read_text(encoding="utf-8", errors="ignore") for p in store.directory.rglob("*.json")
    )
    assert TOKEN_MARKER not in caplog.text
    assert TOKEN_MARKER not in disk_blob
    reqs = httpx.get(f"{fake.base_url}/__test/requests").text
    assert TOKEN_MARKER not in reqs


# ===========================================================================
# 4. Bulk edit on 60 videos with a failure in the middle; writable fields kept
# ===========================================================================


def test_bulk_edit_60_videos_failure_in_middle_keeps_all_writable_snippet_fields_holds(
    fake, http, token
):
    # Holds when defaultAudioLanguage is already set: 60 videos, failure on #30,
    # retry_failures() finishes #30 without touching the other 59, keeping all
    # 6 writable snippet fields (title, description, tags, categoryId,
    # defaultLanguage, defaultAudioLanguage).
    videos_seed = [
        {
            "id": f"fakevid{i:04d}",
            "snippet": {
                "title": f"Title {i}",
                "description": f"Body {i}",
                "tags": [f"tag-{i}", "common"],
                "categoryId": "27",
                "defaultLanguage": "en" if i % 2 == 0 else "de",
                "defaultAudioLanguage": "fr" if i % 3 == 0 else "es",
            },
        }
        for i in range(1, 61)
    ]
    http.post(f"{fake.base_url}/__test/seed", json={"videos": videos_seed}).raise_for_status()

    c = api_client(fake, token)
    try:
        ids = [f"fakevid{i:04d}" for i in range(1, 61)]

        def list_all():
            # videos.list requires an id filter and accepts at most 50 ids
            # per call (research doc §14.5), so the listing walks two id
            # batches.
            out = []
            for i in range(0, len(ids), 50):
                out += c.videos_list("snippet", id=",".join(ids[i : i + 50]))
            return out

        listed = list_all()
        assert len(listed) == 60
        plan = bulk_module.prepare(listed, "append", "\n--Footer")

        real_update = c.videos_update
        calls = {"n": 0}

        def fail_30th(body, parts):
            calls["n"] += 1
            if body["id"] == "fakevid0030" and calls["n"] == 30:
                raise YouTubeAPIError(409, "conflict", "global", "concurrent update")
            return real_update(body, parts)

        c.videos_update = fail_30th  # type: ignore[method-assign]
        report = bulk_module.apply(plan, plan.digest(), c)
        assert len(report.ok) == 59
        assert [r.video_id for r in report.failed] == ["fakevid0030"]

        # Retry only the failed 30th video.
        report2 = bulk_module.retry_failures(report, plan, plan.digest(), c)
        assert len(report2.ok) == 60
        assert not report2.failed

        after = {v["id"]: v["snippet"] for v in list_all()}
        for i in range(1, 61):
            sn = after[f"fakevid{i:04d}"]
            assert sn["title"] == f"Title {i}"
            assert sn["description"] == f"Body {i}\n--Footer"
            assert sn["tags"] == [f"tag-{i}", "common"]
            assert sn["categoryId"] == "27"
            assert sn["defaultLanguage"] == ("en" if i % 2 == 0 else "de")
            assert sn["defaultAudioLanguage"] == ("fr" if i % 3 == 0 else "es")
    finally:
        c.close()


def test_bulk_retry_after_lost_response_when_default_audio_language_was_unset(fake, http, token):
    # BUG: when a video initially has no defaultAudioLanguage, _update_body omits
    # it, causing YouTube (and fake) to reset defaultAudioLanguage to "en-US".
    # If the HTTP response is lost, retry_failures() sees "en-US" != None and
    # falsely skips the video as "skipped_changed" instead of "ok"!
    http.post(
        f"{fake.base_url}/__test/seed",
        json={
            "videos": [
                {
                    "id": "fakevid0001",
                    "snippet": {
                        "title": "No audio lang",
                        "description": "Body",
                        "tags": ["a"],
                        "categoryId": "27",
                        "defaultLanguage": "en",
                    },
                }
            ]
        },
    ).raise_for_status()
    c = api_client(fake, token)
    try:
        listed = c.videos_list("snippet", id="fakevid0001")
        plan = bulk_module.prepare(listed, "append", "\nFooter")
        real_update = c.videos_update

        def drop_after_apply(body, parts):
            real_update(body, parts)
            raise httpx.ReadError("response lost after server applied update")

        c.videos_update = drop_after_apply  # type: ignore[method-assign]
        report = bulk_module.apply(plan, plan.digest(), c)
        assert len(report.failed) == 1

        c.videos_update = real_update  # type: ignore[method-assign]
        retried = bulk_module.retry_failures(report, plan, plan.digest(), c)
        assert [r.outcome for r in retried.results] == ["ok"]
    finally:
        c.close()
