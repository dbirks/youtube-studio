"""Fake YouTube Data API server for publisher tests.

Implements the specification in docs/research/2026-12-16-youtube-api.md
section 14: a deterministic local HTTP double of exactly the endpoints the
publisher uses, with a virtual clock, a request log and injectable faults.
Every response carries the header ``X-Fake-YouTube: 1``.

It is built on stdlib ``http.server`` (ThreadingHTTPServer) so faults like
closing the TCP connection mid-body are possible, and it makes no outbound
network calls and stores no real credentials. Test-only ``/__test/*``
endpoints drive the clock, faults, seeding and state inspection.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

FAKE_HEADER = "X-Fake-YouTube"

#: Fault names accepted by /__test/faults and the X-Test-Fault header.
KNOWN_FAULTS = frozenset(
    {
        "drop_mid_chunk",
        "http_500",
        "http_502",
        "http_503",
        "http_504",
        "lost_final_response",
        "hold_final_response",
        "blind_session",
        "expired_session",
        "quota_exceeded",
        "slow_processing",
        "fail_processing",
        "scope_denied",
        "token_expired",
        "conflict_409",
        "upload_limit",
        "rate_limit",
        "noncontiguous_range",
        "duplicate_caption",
        "duplicate_playlist_item",
        "privacy_override",
        "throttle_chunks",
        "hold_captions",
    }
)

#: Scopes each method accepts (research doc sections 2, 3, 7, 8, 10).
METHOD_SCOPES: dict[str, frozenset[str]] = {
    "videos.insert": frozenset(
        {"youtube", "youtubepartner", "youtube.force-ssl", "youtube.upload"}
    ),
    "videos.update": frozenset({"youtube", "youtubepartner", "youtube.force-ssl"}),
    "videos.list": frozenset({"youtube", "youtubepartner", "youtube.force-ssl"}),
    "channels.list": frozenset(
        {"youtube", "youtubepartner", "youtube.force-ssl", "youtube.readonly"}
    ),
    "captions.insert": frozenset({"youtubepartner", "youtube.force-ssl"}),
    "captions.list": frozenset({"youtube", "youtubepartner", "youtube.force-ssl"}),
    "playlistItems.insert": frozenset({"youtube", "youtubepartner", "youtube.force-ssl"}),
    "playlistItems.list": frozenset({"youtube", "youtubepartner", "youtube.force-ssl"}),
}

_WRITABLE_PARTS = frozenset(
    {
        "brandPartner",
        "localizations",
        "paidProductPlacementDetails",
        "recordingDetails",
        "snippet",
        "status",
    }
)
_OUTPUT_ONLY_BODY_PARTS = frozenset(
    {"fileDetails", "processingDetails", "suggestions", "topicDetails", "id", "etag", "kind"}
)
_UNEXPECTED_PARTS = frozenset({"fileDetails", "processingDetails", "suggestions", "topicDetails"})
_PRIVACY = frozenset({"public", "unlisted", "private"})
_REASON_FOR_STATUS = {
    500: "internalError",
    502: "backendError",
    503: "backendError",
    504: "backendError",
}

_CONTENT_RANGE_CHUNK = re.compile(r"^bytes (\d+)-(\d+)/(\d+)$")
_CONTENT_RANGE_STATUS = re.compile(r"^bytes \*/(\d+)$")

#: YouTube's default page size for list methods (playlistItems.list etc.).
#: The fake paginates with it so clients must walk nextPageToken/pageToken.
DEFAULT_PAGE_SIZE = 5

#: Chunk rules from the resumable-upload guide (§1.6): every non-final chunk
#: is a multiple of 256 KB and all non-final chunks share one size; the last
#: chunk is exempt.
CHUNK_SIZE_UNITS = 256 * 1024

#: Metadata limits the API enforces with invalidTitle / invalidDescription /
#: invalidTags / invalidCategoryId (research doc §2/§3), mirroring
#: studio.publish.validate.
TITLE_MAX_CHARS = 100
DESCRIPTION_MAX_CHARS = 5000
TAGS_TOTAL_MAX_CHARS = 500
_CATEGORY_ID_RE = re.compile(r"^[0-9A-Za-z]{2}$")


def _parse_publish_at(raw: Any) -> datetime | None:
    """Parse an ISO 8601 timestamp; None when unparseable or timezone-naive."""
    try:
        parsed = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _snippet_problem(snippet: dict[str, Any]) -> tuple[str, str] | None:
    """(reason, message) when a snippet part breaks documented limits, else None.

    Called after the required-field checks; validates every field present:
    title (non-empty, <= 100), description (<= 5000), tags (list of strings,
    <= 500 characters combined counting the commas, the conservative count
    studio.publish.validate uses) and categoryId (2 alphanumeric).
    """
    title = snippet.get("title")
    if title is not None and (
        not isinstance(title, str) or not title.strip() or len(title) > TITLE_MAX_CHARS
    ):
        return (
            "invalidTitle",
            f"snippet.title must be a non-empty string of at most {TITLE_MAX_CHARS} characters",
        )
    description = snippet.get("description")
    if description is not None and (
        not isinstance(description, str) or len(description) > DESCRIPTION_MAX_CHARS
    ):
        return (
            "invalidDescription",
            f"snippet.description must be at most {DESCRIPTION_MAX_CHARS} characters",
        )
    tags = snippet.get("tags")
    if tags is not None:
        if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
            return "invalidTags", "snippet.tags must be a list of strings"
        tag_chars = sum(len(tag) for tag in tags) + max(0, len(tags) - 1)
        if tag_chars > TAGS_TOTAL_MAX_CHARS:
            return "invalidTags", f"snippet.tags exceed {TAGS_TOTAL_MAX_CHARS} characters combined"
    category = snippet.get("categoryId")
    if category is not None and not _CATEGORY_ID_RE.match(str(category)):
        return "invalidCategoryId", "snippet.categoryId must be 2 alphanumeric characters"
    return None


def error_envelope(code: int, reason: str, domain: str, message: str) -> dict[str, Any]:
    """The core_errors envelope, exactly per the official sample."""
    return {
        "error": {
            "errors": [{"domain": domain, "reason": reason, "message": message}],
            "code": code,
            "message": message,
        }
    }


class QuotaExceeded(Exception):
    pass


class _Server(ThreadingHTTPServer):
    """Silences the expected noise when a test SIGKILLs a client mid-flight."""

    def handle_error(self, request, client_address):  # noqa: ANN001
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


class FakeYouTube:
    """State container + HTTP server for the fake. Start with .start()."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.reset()

    # --- lifecycle ---------------------------------------------------------

    def reset(self) -> None:
        with self.lock:
            # The virtual clock is anchored to real time at reset, so the
            # documented wall-clock rules (a past status.publishAt publishes
            # immediately, §4) can be evaluated against real ISO timestamps.
            self.epoch_wall = datetime.now(UTC)
            self.clock = 0.0  # virtual seconds; advances only via /__test/clock/advance
            self.counters = {"video": 0, "caption": 0, "item": 0, "session": 0, "etag": 0}
            self.videos: dict[str, dict[str, Any]] = {}
            self.sessions: dict[str, dict[str, Any]] = {}
            self.captions: dict[str, dict[str, Any]] = {}
            self.playlist_items: dict[str, dict[str, Any]] = {}
            self.playlists: dict[str, dict[str, Any]] = {}
            self.requests: list[dict[str, Any]] = []
            self.faults: dict[str, dict[str, Any]] = {}
            self.quota = {"upload": 0, "shared": 0}
            self.quota_limits = {"upload": 100, "shared": 10000}

    @property
    def now(self) -> datetime:
        """The virtual wall clock: real start time + advanced virtual seconds."""
        return self.epoch_wall + timedelta(seconds=self.clock)

    @property
    def port(self) -> int:
        assert self._server is not None, "fake server not started"
        return self._server.server_address[1]

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> FakeYouTube:
        assert self._server is None, "fake server already started"
        self._server = _Server(("127.0.0.1", 0), _Handler)
        self._server.fake = self  # type: ignore[attr-defined]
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

    def __enter__(self) -> FakeYouTube:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # --- faults ------------------------------------------------------------

    def fault(
        self, name: str, one_shot: tuple[str, dict[str, Any]] | None = None
    ) -> dict[str, Any] | None:
        """Params when the fault is armed, else None. Global 'times' decrements."""
        with self.lock:
            if one_shot is not None and one_shot[0] == name:
                return dict(one_shot[1])
            entry = self.faults.get(name)
            if entry is None:
                return None
            params = dict(entry)
            times = params.get("times")
            if times is not None:
                remaining = int(times) - 1
                if remaining <= 0:
                    del self.faults[name]
                else:
                    self.faults[name] = {**params, "times": remaining}
            return params

    @staticmethod
    def fault_matches_session(params: dict[str, Any], session_id: str) -> bool:
        target = params.get("session", "*")
        return target == "*" or target == session_id

    def armed(self, name: str) -> bool:
        """True when the fault is armed, without consuming 'times'."""
        with self.lock:
            return name in self.faults

    def peek(self, name: str) -> dict[str, Any] | None:
        """Params of the armed fault, without consuming 'times'."""
        with self.lock:
            return dict(self.faults[name]) if name in self.faults else None

    def charge(self, bucket: str, units: int) -> None:
        with self.lock:
            self.quota[bucket] += units
            if self.quota[bucket] > self.quota_limits[bucket]:
                raise QuotaExceeded()

    def next_id(self, kind: str) -> str:
        prefixes = {"video": "vid", "caption": "cap", "item": "item", "session": "sess"}
        with self.lock:
            self.counters[kind] += 1
            return f"fake{prefixes[kind]}{self.counters[kind]:04d}"

    def next_etag(self) -> str:
        with self.lock:
            self.counters["etag"] += 1
            return f"fake-etag-{self.counters['etag']}"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "FakeYouTube/1.0"

    @property
    def fake(self) -> FakeYouTube:
        return self.server.fake  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: object) -> None:
        pass  # the request log replaces stderr noise

    def do_GET(self) -> None:
        self._route("GET")

    def do_POST(self) -> None:
        self._route("POST")

    def do_PUT(self) -> None:
        self._route("PUT")

    # --- plumbing ----------------------------------------------------------

    def _respond(
        self,
        status: int,
        payload: Any = None,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> int:
        if body is None:
            if payload is None:
                body = b""
            else:
                body = json.dumps(payload, sort_keys=True).encode("utf-8")
        self.send_response(status)
        self.send_header(FAKE_HEADER, "1")
        if isinstance(payload, dict) or body:
            self.send_header("Content-Type", "application/json; charset=UTF-8")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)
        return status

    def _error(self, status: int, reason: str, domain: str, message: str, headers=None) -> int:
        return self._respond(status, error_envelope(status, reason, domain, message), headers)

    def _respond_raw(self, status: int, body: bytes, headers: dict[str, str]) -> int:
        """Send a pre-serialized body (used to replay a stored final response)."""
        self.send_response(status)
        self.send_header(FAKE_HEADER, "1")
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)
        return status

    def _read_body(self) -> bytes:
        self._body_read = True
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    @staticmethod
    def _parse_one_shot(value: str | None) -> tuple[str, dict[str, Any]] | None:
        """X-Test-Fault: name or name|k=v,k2=v2 (one request only)."""
        if not value:
            return None
        name, _, rest = value.partition("|")
        params: dict[str, Any] = {}
        for pair in filter(None, rest.split(",")):
            key, _, raw = pair.partition("=")
            params[key] = _coerce(raw)
        return name, params

    def _route(self, method: str) -> None:
        fake = self.fake
        split = urlsplit(self.path)
        path, raw_query = split.path, split.query
        query = {key: values[0] for key, values in parse_qs(raw_query).items()}
        one_shot = self._parse_one_shot(self.headers.get("X-Test-Fault"))
        self._body_read = False
        body_len = int(self.headers.get("Content-Length") or 0)
        entry = {
            "n": len(fake.requests),
            "method": method,
            "path": path,
            "query": query,
            "body_len": body_len,
            "content_range": self.headers.get("Content-Range"),
            # The token itself is never logged: presence only.
            "authorization": "present" if self.headers.get("Authorization") else "absent",
            "status": None,
        }
        with fake.lock:
            fake.requests.append(entry)
        try:
            status = self._dispatch(method, path, query, one_shot)
            entry["status"] = status
        except Exception as exc:  # fake-server bug: fail loudly, never hang
            entry["status"] = 500
            self._error(500, "internalError", "global", f"fake server error: {exc}")
        if not self._body_read and body_len > 0:
            # Early error responses (faults, auth, validation) may not consume
            # the body; leftover bytes would desync a keep-alive connection.
            self.close_connection = True

    def _dispatch(
        self,
        method: str,
        path: str,
        query: dict[str, str],
        one_shot: tuple[str, dict[str, Any]] | None,
    ) -> int:
        if one_shot is not None and one_shot[0] not in KNOWN_FAULTS:
            return self._error(400, "badRequest", "global", f"unknown fault {one_shot[0]!r}")
        if path.startswith("/__test/"):
            return self._test_endpoint(method, path, query)
        auth = self._authenticate(method_name_for(method, path))
        if auth is None:
            return self._last_status
        return self._api_endpoint(method, path, query, auth, one_shot)

    _last_status = 0

    def _authenticate(self, method_name: str | None) -> tuple[str, frozenset[str]] | None:
        """Returns (channel_id, scopes) or sends the error and returns None."""
        fake = self.fake
        if fake.fault("token_expired", None) is not None:
            self._last_status = self._error(401, "authError", "global", "token expired")
            return None
        header = self.headers.get("Authorization", "")
        match = re.match(r"^Bearer fake-([^-]+)-(.+)$", header)
        if not match:
            self._last_status = self._error(
                401, "authError", "global", "missing or malformed token"
            )
            return None
        channel, scopes_csv = match.group(1), match.group(2)
        scopes = frozenset(scopes_csv.split(","))
        if fake.fault("scope_denied", None) is not None and method_name:
            self._last_status = self._error(
                403, "insufficientPermissions", "global", "scope denied"
            )
            return None
        required = METHOD_SCOPES.get(method_name or "", frozenset())
        if required and not (scopes & required):
            self._last_status = self._error(
                403, "insufficientPermissions", "global", "missing scope"
            )
            return None
        return channel, scopes

    # --- /__test/* ---------------------------------------------------------

    def _test_endpoint(self, method: str, path: str, query: dict[str, str]) -> int:
        fake = self.fake
        body = self._read_body()
        if method == "GET" and path == "/__test/requests":
            since = int(query.get("since", "0"))
            with fake.lock:
                items = [r for r in fake.requests if r["n"] >= since]
            return self._respond(200, {"requests": items})
        if method == "GET" and path == "/__test/state":
            return self._respond(200, fake_state(fake))
        if method == "POST" and path == "/__test/clock/advance":
            payload = json.loads(body or b"{}")
            with fake.lock:
                fake.clock += float(payload.get("seconds", 0))
            return self._respond(200, {"clock": fake.clock})
        if method == "POST" and path == "/__test/reset":
            fake.reset()
            return self._respond(200, {"reset": True})
        if method == "POST" and path == "/__test/faults":
            payload = json.loads(body or b"{}")
            with fake.lock:
                for name, params in (payload.get("set") or {}).items():
                    if name not in KNOWN_FAULTS:
                        return self._error(400, "badRequest", "global", f"unknown fault {name!r}")
                    fake.faults[name] = dict(params or {})
                for name in payload.get("clear") or []:
                    fake.faults.pop(name, None)
            return self._respond(200, {"faults": dict(fake.faults)})
        if method == "POST" and path == "/__test/seed":
            payload = json.loads(body or b"{}")
            return self._respond(200, seed_state(fake, payload))
        return self._error(404, "notFound", "global", f"no test endpoint {path}")

    def _api_endpoint(
        self,
        method: str,
        path: str,
        query: dict[str, str],
        auth: tuple[str, frozenset[str]],
        one_shot: tuple[str, dict[str, Any]] | None,
    ) -> int:
        fake = self.fake
        channel, _scopes = auth
        # Transient 5xx faults apply to any charged call.
        for status in (500, 502, 503, 504):
            params = fake.fault(f"http_{status}", one_shot)
            if params is not None:
                headers = {}
                if params.get("retry_after") is not None:
                    headers["Retry-After"] = str(params["retry_after"])
                return self._error(
                    status,
                    _REASON_FOR_STATUS[status],
                    "global",
                    "transient backend failure",
                    headers,
                )
        params = fake.fault("rate_limit", one_shot)
        if params is not None:
            return self._error(
                int(params.get("status", 403)), "rateLimitExceeded", "global", "rate limited"
            )
        route = (method, path)
        if route == ("POST", "/upload/youtube/v3/videos"):
            return self._session_start(query, one_shot, channel)
        if route == ("PUT", "/upload/youtube/v3/videos"):
            return self._session_put(query, one_shot, channel)
        if route == ("PUT", "/youtube/v3/videos"):
            return self._videos_update(query, one_shot)
        if route == ("GET", "/youtube/v3/videos"):
            return self._videos_list(query, channel)
        if route == ("GET", "/youtube/v3/channels"):
            return self._channels_list(query, channel)
        if route == ("POST", "/upload/youtube/v3/captions"):
            return self._captions_insert(query, one_shot)
        if route == ("GET", "/youtube/v3/captions"):
            return self._captions_list(query)
        if route == ("POST", "/youtube/v3/playlistItems"):
            return self._playlist_items_insert(one_shot)
        if route == ("GET", "/youtube/v3/playlistItems"):
            return self._playlist_items_list(query)
        return self._error(501, "notImplemented", "global", "endpoint not implemented")

    def _session_start(
        self, query: dict[str, str], one_shot: tuple[str, dict[str, Any]] | None, channel: str
    ) -> int:
        fake = self.fake
        if fake.fault("upload_limit", one_shot) is not None:
            return self._error(
                400, "uploadLimitExceeded", "youtube.channel", "daily upload limit reached"
            )
        quota_fault = fake.fault("quota_exceeded", one_shot)
        if quota_fault is not None and quota_fault.get("bucket", "upload") in ("upload", "*"):
            return self._error(403, "quotaExceeded", "youtube.quota", "quota exceeded")
        if query.get("uploadType") != "resumable":
            return self._error(
                400, "badRequest", "youtube.parameter", "uploadType must be resumable"
            )
        parts_param = query.get("part[]") or query.get("part") or ""
        parts = frozenset(parts_param.split(",")) if parts_param else frozenset()
        if not parts:
            return self._error(400, "badRequest", "youtube.parameter", "part is required")
        unexpected = parts & _UNEXPECTED_PARTS
        if unexpected:
            return self._error(
                400, "unexpectedPart", "youtube.parameter", f"unexpected parts {sorted(unexpected)}"
            )
        content_type = self.headers.get("X-Upload-Content-Type", "")
        if not (content_type.startswith("video/") or content_type == "application/octet-stream"):
            return self._error(
                400, "badRequest", "youtube.parameter", "unsupported media content type"
            )
        raw_total = self.headers.get("X-Upload-Content-Length")
        if raw_total is None or not raw_total.isdigit():
            return self._error(
                400, "badRequest", "youtube.parameter", "X-Upload-Content-Length required"
            )
        total = int(raw_total)
        try:
            resource = json.loads(self._read_body() or b"{}")
        except ValueError:
            return self._error(400, "badRequest", "youtube.parameter", "body must be JSON")
        if not isinstance(resource, dict):
            return self._error(400, "badRequest", "youtube.parameter", "body must be a JSON object")
        bad_body_parts = set(resource) & (_OUTPUT_ONLY_BODY_PARTS | _UNEXPECTED_PARTS)
        if bad_body_parts:
            return self._error(
                400,
                "invalidParameter",
                "youtube.parameter",
                f"non-writable parts {sorted(bad_body_parts)}",
            )
        missing = set(resource) - parts
        if missing:
            return self._error(
                400,
                "invalidParameter",
                "youtube.parameter",
                f"parts not requested: {sorted(missing)}",
            )
        status_req = resource.get("status") or {}
        privacy = status_req.get("privacyStatus")
        if privacy is not None and privacy not in _PRIVACY:
            return self._error(
                403, "forbiddenPrivacySetting", "youtube.status", f"bad privacy {privacy!r}"
            )
        if status_req.get("publishAt") is not None and privacy != "private":
            return self._error(
                400, "invalidPublishAt", "youtube.status", "publishAt requires private"
            )
        # §2/§3 metadata validation: invalidTitle / invalidDescription /
        # invalidTags / invalidCategoryId; an omitted snippet.title defaults
        # to "unknown" (§2).
        snippet = resource.get("snippet")
        if snippet is not None:
            if not isinstance(snippet, dict):
                return self._error(
                    400, "invalidParameter", "youtube.parameter", "snippet must be an object"
                )
            if "title" not in snippet:
                snippet["title"] = "unknown"
            problem = _snippet_problem(snippet)
            if problem:
                return self._error(400, problem[0], "youtube.parameter", problem[1])
        if (
            status_req.get("publishAt") is not None
            and _parse_publish_at(status_req["publishAt"]) is None
        ):
            return self._error(
                400,
                "invalidPublishAt",
                "youtube.status",
                "publishAt must be ISO 8601 with timezone",
            )
        try:
            fake.charge("upload", 1)
        except QuotaExceeded:
            return self._error(403, "quotaExceeded", "youtube.quota", "upload quota exhausted")
        session_id = fake.next_id("session")
        with fake.lock:
            fake.sessions[session_id] = {
                "id": session_id,
                "channel_id": channel,
                "total": total,
                "received": 0,
                "metadata": resource,
                "parts": parts_param,
                "content_type": content_type,
                # Size of the first non-final chunk; every non-final chunk
                # must share it (§1.6).
                "chunk_size": None,
                "created_at": fake.clock,
                "completed": False,
                "final": None,
            }
        location = (
            f"{fake.base_url}/upload/youtube/v3/videos"
            f"?uploadType=resumable&upload_id={session_id}&part={parts_param}"
        )
        return self._respond(200, None, {"Location": location})

    def _session_put(
        self, query: dict[str, str], one_shot: tuple[str, dict[str, Any]] | None, channel: str
    ) -> int:
        fake = self.fake
        session = fake.sessions.get(query.get("upload_id", ""))
        if session is None:
            return self._error(404, "notFound", "global", "session not found")
        sid = session["id"]
        expired = fake.fault("expired_session", one_shot)
        if expired is not None and fake.fault_matches_session(expired, sid):
            if fake.clock >= session["created_at"] + float(expired.get("after_s", 0)):
                return self._error(404, "notFound", "youtube.upload", "session expired")
        blind = fake.fault("blind_session", one_shot)
        if (
            blind is not None
            and fake.fault_matches_session(blind, sid)
            and session["received"] >= session["total"]
        ):
            return self._error(404, "notFound", "youtube.upload", "session gone")
        content_range = self.headers.get("Content-Range") or ""
        length = int(self.headers.get("Content-Length") or 0)
        status_match = _CONTENT_RANGE_STATUS.match(content_range)
        if length == 0 and status_match:
            return self._status_query(session, status_match)
        chunk_match = _CONTENT_RANGE_CHUNK.match(content_range)
        if chunk_match:
            throttle = fake.fault("throttle_chunks")
            if throttle is not None:
                # Test-only real-time pause per chunk so a client can be
                # SIGKILLed deterministically mid-upload.
                time.sleep(float(throttle.get("seconds", 0.5)))
            drop = fake.fault("drop_mid_chunk", one_shot)
            if drop is not None:
                # Consume part of the body, then close with no response.
                self.rfile.read(min(int(drop.get("after_bytes", 0)), length))
                self.close_connection = True
                return 0
            start, end, total = (
                int(chunk_match.group(1)),
                int(chunk_match.group(2)),
                int(chunk_match.group(3)),
            )
            # §1.3: chunk PUTs carry the media Content-Type, the same value
            # as the session's X-Upload-Content-Type.
            ctype = self.headers.get("Content-Type", "").split(";")[0].strip()
            if not ctype or ctype != session["content_type"]:
                return self._error(
                    400,
                    "badRequest",
                    "youtube.upload",
                    "chunk PUT must carry the session's Content-Type",
                )
            # §1.6 chunk rules: non-final chunks are multiples of 256 KB and
            # share one size; the last chunk is exempt.
            size = end - start + 1
            if end != total - 1:
                if size % CHUNK_SIZE_UNITS != 0:
                    return self._error(
                        400,
                        "badRequest",
                        "youtube.upload",
                        f"chunk size must be a multiple of {CHUNK_SIZE_UNITS} bytes",
                    )
                if session["chunk_size"] is not None and size != session["chunk_size"]:
                    return self._error(
                        400,
                        "badRequest",
                        "youtube.upload",
                        "chunk size must be the same for every request in the sequence",
                    )
                session["chunk_size"] = size
            body = self._read_body()
            if total != session["total"]:
                return self._error(400, "badRequest", "youtube.upload", "total length mismatch")
            if len(body) != end - start + 1:
                return self._error(400, "badRequest", "youtube.upload", "body length mismatch")
            if start != session["received"]:
                # Noncontinuous block: nothing is uploaded (docs), reject.
                return self._error(400, "invalid", "youtube.upload", "noncontiguous content range")
            with fake.lock:
                session["received"] = end + 1
            if session["received"] < session["total"]:
                headers = {"Range": f"bytes=0-{session['received'] - 1}"}
                if fake.armed("http_503"):
                    headers["Retry-After"] = "1"
                return self._respond(308, None, headers)
            return self._complete_upload(session, one_shot)
        if not content_range:
            # Whole-file PUT (guide step 3): body is bytes 0..total-1.
            body = self._read_body()
            if length != session["total"] or len(body) != session["total"]:
                return self._error(
                    400, "badRequest", "youtube.upload", "whole-file length mismatch"
                )
            with fake.lock:
                session["received"] = session["total"]
            return self._complete_upload(session, one_shot)
        return self._error(400, "badRequest", "youtube.upload", "malformed Content-Range")

    def _status_query(self, session: dict[str, Any], match: re.Match[str]) -> int:
        fake = self.fake
        if int(match.group(1)) != session["total"]:
            return self._error(400, "badRequest", "youtube.upload", "total length mismatch")
        if session["completed"]:
            # Replay the stored final response: the idempotency anchor for a
            # lost final response (same video ID, no new video).
            status, body, headers = session["final"]
            return self._respond_raw(status, body, headers)
        headers: dict[str, str] = {}
        if session["received"] > 0:
            headers["Range"] = f"bytes=0-{session['received'] - 1}"
        # No Range header at all when nothing has been uploaded (documented).
        if fake.armed("http_503"):
            headers["Retry-After"] = "1"
        return self._respond(308, None, headers)

    def _complete_upload(
        self, session: dict[str, Any], one_shot: tuple[str, dict[str, Any]] | None
    ) -> int:
        fake = self.fake
        with fake.lock:
            # §4: scheduling a time in the past publishes the video
            # immediately, so the video is born public when publishAt has
            # already passed at completion time.
            publish_at = (session["metadata"].get("status") or {}).get("publishAt")
            scheduled = _parse_publish_at(publish_at) if publish_at else None
            privacy = (session["metadata"].get("status") or {}).get("privacyStatus", "public")
            if scheduled is not None and scheduled <= fake.now:
                privacy = "public"
            video = {
                "id": fake.next_id("video"),
                "etag": fake.next_etag(),
                "channel_id": session["channel_id"],
                "snippet": dict(session["metadata"].get("snippet") or {}),
                "privacy": privacy,
                "contains_synthetic": (session["metadata"].get("status") or {}).get(
                    "containsSyntheticMedia"
                ),
                "publish_at": publish_at,
                "completed_at": fake.clock,
                "processing_delay": 5.0,
            }
            fake.videos[video["id"]] = video
            session["completed"] = True
            response = build_insert_response(video, session)
            session["final"] = (
                201,
                json.dumps(response, sort_keys=True).encode("utf-8"),
                {"Content-Type": "application/json; charset=UTF-8"},
            )
        lost = fake.fault("lost_final_response", one_shot)
        blind = fake.fault("blind_session", one_shot)
        gone = (lost is not None and fake.fault_matches_session(lost, session["id"])) or (
            blind is not None and fake.fault_matches_session(blind, session["id"])
        )
        if gone:
            # Bytes are stored; close before sending the 201.
            self.close_connection = True
            return 0
        hold = fake.fault("hold_final_response", one_shot)
        if hold is not None:
            # Test-only real-time pause so a client can be killed after the
            # last byte but before it saves state. Virtual clock cannot do this.
            time.sleep(float(hold.get("seconds", 1.0)))
        try:
            return self._respond(201, response)
        except (BrokenPipeError, ConnectionResetError):
            # The client died while we held the response; that is the point.
            return 0

    # --- videos update / list ----------------------------------------------

    def _channels_list(self, query: dict[str, str], channel: str) -> int:
        """channels.list mine=true: the channel the bearer token belongs to."""
        fake = self.fake
        if query.get("mine", "false") != "true":
            return self._error(
                400, "badRequest", "youtube.parameter", "mine must be true for this fake"
            )
        try:
            fake.charge("shared", 1)
        except QuotaExceeded:
            return self._error(403, "quotaExceeded", "youtube.quota", "shared quota exhausted")
        payload = {
            "kind": "youtube#channelListResponse",
            "etag": fake.next_etag(),
            "pageInfo": {"totalResults": 1, "resultsPerPage": 1},
            "items": [
                {
                    "kind": "youtube#channel",
                    "etag": fake.next_etag(),
                    "id": channel,
                    "snippet": {"title": f"fake channel {channel}"},
                }
            ],
        }
        return self._respond(200, payload)

    def _videos_update(
        self, query: dict[str, str], one_shot: tuple[str, dict[str, Any]] | None
    ) -> int:
        fake = self.fake
        parts_param = query.get("part[]") or query.get("part") or ""
        parts = frozenset(parts_param.split(",")) if parts_param else frozenset()
        if not parts:
            return self._error(400, "badRequest", "youtube.parameter", "part is required")
        try:
            body = json.loads(self._read_body() or b"{}")
        except ValueError:
            return self._error(400, "badRequest", "youtube.parameter", "body must be JSON")
        video_id = body.get("id") if isinstance(body, dict) else None
        if not video_id:
            return self._error(400, "required", "youtube.parameter", "id is required")
        with fake.lock:
            video = fake.videos.get(video_id)
        if video is None:
            return self._error(404, "videoNotFound", "youtube.video", f"no video {video_id}")
        if fake.fault("conflict_409", one_shot) is not None:
            return self._error(409, "conflict", "global", "concurrent update; retry")
        if "status" in parts:
            st = body.get("status") or {}
            if st.get("publishAt") is not None and st.get("privacyStatus") != "private":
                return self._error(
                    400,
                    "invalidPublishAt",
                    "youtube.status",
                    "publishAt requires privacyStatus private in the same request",
                )
        # 'id' is required in an update body even though it is not writable.
        bad = (set(body) - {"id"}) & (_OUTPUT_ONLY_BODY_PARTS | _UNEXPECTED_PARTS)
        if bad:
            return self._error(
                400, "invalidParameter", "youtube.parameter", f"non-writable parts {sorted(bad)}"
            )
        if set(body) - parts - {"id"}:
            return self._error(400, "invalidParameter", "youtube.parameter", "parts not requested")
        if "snippet" in parts:
            snippet = body.get("snippet") or {}
            if not isinstance(snippet, dict):
                return self._error(
                    400, "invalidParameter", "youtube.parameter", "snippet must be an object"
                )
            # §3: when part includes snippet and snippet is updated, both
            # snippet.title and snippet.categoryId are required; the limits
            # of every present field are enforced (invalidTitle etc.).
            if not snippet.get("title"):
                return self._error(
                    400, "invalidTitle", "youtube.parameter", "snippet.title required"
                )
            if not snippet.get("categoryId"):
                return self._error(
                    400, "invalidCategoryId", "youtube.parameter", "snippet.categoryId required"
                )
            problem = _snippet_problem(snippet)
            if problem:
                return self._error(400, problem[0], "youtube.parameter", problem[1])
        try:
            fake.charge("shared", 50)
        except QuotaExceeded:
            return self._error(403, "quotaExceeded", "youtube.quota", "shared quota exhausted")
        with fake.lock:
            apply_update(video, body, parts)
        return self._respond(200, video_view(fake, video, parts, owner=True))

    def _videos_list(self, query: dict[str, str], channel: str) -> int:
        fake = self.fake
        parts_param = query.get("part[]") or query.get("part") or ""
        parts = frozenset(parts_param.split(",")) if parts_param else frozenset()
        if not parts:
            return self._error(400, "badRequest", "youtube.parameter", "part is required")
        # §14.5: videos.list requires an id/chart/myRating filter — there is
        # no "list everything". The fake implements the id filter: a
        # comma-separated list of at most 50 ids per call, paginated at the
        # default page size so clients must walk nextPageToken.
        ids = [item for item in (query.get("id") or "").split(",") if item]
        if not ids and not query.get("chart") and not query.get("myRating"):
            return self._error(
                400, "badRequest", "youtube.parameter", "id, chart or myRating is required"
            )
        if len(ids) > 50:
            return self._error(400, "badRequest", "youtube.parameter", "at most 50 ids per call")
        if not ids:
            # The chart/myRating filters are not implemented by this fake.
            return self._error(
                501, "notImplemented", "youtube.parameter", "chart/myRating filter not implemented"
            )
        try:
            fake.charge("shared", 1)
        except QuotaExceeded:
            return self._error(403, "quotaExceeded", "youtube.quota", "shared quota exhausted")
        with fake.lock:
            items = [
                video_view(fake, video, parts, owner=True)
                for video in fake.videos.values()
                if video["channel_id"] == channel and video["id"] in ids
            ]
        page = self._paginate(items, query.get("pageToken"))
        payload: dict[str, Any] = {
            "kind": "youtube#videoListResponse",
            "etag": fake.next_etag(),
            "pageInfo": {"totalResults": len(items), "resultsPerPage": len(page["items"])},
            "items": page["items"],
        }
        if "nextPageToken" in page:
            payload["nextPageToken"] = page["nextPageToken"]
        return self._respond(200, payload)

    # --- captions -----------------------------------------------------------

    def _captions_insert(
        self, query: dict[str, str], one_shot: tuple[str, dict[str, Any]] | None
    ) -> int:
        fake = self.fake
        # §7: part[] must be snippet (or id,snippet).
        parts_param = query.get("part[]") or query.get("part") or ""
        parts = frozenset(parts_param.split(",")) if parts_param else frozenset()
        if not parts or not parts <= {"snippet", "id"} or "snippet" not in parts:
            return self._error(
                400, "badRequest", "youtube.captions", "part must be snippet (or id,snippet)"
            )
        duplicate = fake.fault("duplicate_caption", one_shot) is not None
        ctype = self.headers.get("Content-Type", "")
        boundary_match = re.search(r"boundary=([^;]+)", ctype)
        if not boundary_match:
            return self._error(
                400, "contentRequired", "youtube.captions", "multipart/related required"
            )
        body = self._read_body()
        boundary = b"--" + boundary_match.group(1).strip().strip('"').encode()
        segments = [s for s in body.split(boundary) if s.strip(b"- \r\n\t")]
        metadata: dict[str, Any] = {}
        media = b""
        for index, segment in enumerate(segments):
            _, _, content = segment.partition(b"\r\n\r\n")
            if index == 0:
                try:
                    metadata = json.loads(content)
                except ValueError:
                    return self._error(
                        400, "invalidMetadata", "youtube.captions", "metadata must be JSON"
                    )
            else:
                media = content.strip(b"\r\n")
        snippet = metadata.get("snippet") if isinstance(metadata.get("snippet"), dict) else {}
        allowed = {"videoId", "language", "name", "isDraft"}
        if set(snippet) - allowed:
            return self._error(
                400, "invalidMetadata", "youtube.captions", "unsupported snippet fields"
            )
        if not all(snippet.get(key) for key in ("videoId", "language", "name")):
            return self._error(
                400, "invalidMetadata", "youtube.captions", "videoId/language/name required"
            )
        if len(str(snippet["name"]).encode("utf-8")) > 150:
            return self._error(400, "nameTooLong", "youtube.captions", "name exceeds 150 bytes")
        with fake.lock:
            video = fake.videos.get(snippet["videoId"])
        if video is None:
            return self._error(404, "videoNotFound", "youtube.captions", "unknown videoId")
        hold = fake.fault("hold_captions", one_shot)
        if hold is not None:
            # Test-only real-time pause so a client can be SIGKILLed while
            # the caption step is in flight; the track is not created.
            time.sleep(float(hold.get("seconds", 1.0)))
        if duplicate or any(
            caption["video_id"] == snippet["videoId"]
            and caption["language"] == snippet["language"]
            and caption["name"] == snippet["name"]
            for caption in fake.captions.values()
        ):
            return self._error(409, "captionExists", "youtube.captions", "track already exists")
        if len(media) > 100 * 1024 * 1024:
            return self._error(413, "uploadTooLarge", "youtube.captions", "file too large")
        if len(media) > 20 * 1024 * 1024:
            return self._error(503, "backendError", "youtube.captions", "file over 20 MiB")
        if b"-->" not in media:
            # Assumption: docs require timing information but give no reason code.
            return self._error(
                400, "badRequest", "youtube.captions", "caption file has no timing cues"
            )
        try:
            fake.charge("shared", 400)
        except QuotaExceeded:
            return self._error(403, "quotaExceeded", "youtube.quota", "shared quota exhausted")
        caption_id = fake.next_id("caption")
        with fake.lock:
            fake.captions[caption_id] = {
                "id": caption_id,
                "etag": fake.next_etag(),
                "video_id": snippet["videoId"],
                "language": snippet["language"],
                "name": snippet["name"],
            }
        return self._respond(
            200,
            {
                "kind": "youtube#caption",
                "id": caption_id,
                "etag": fake.captions[caption_id]["etag"],
                "snippet": {
                    "videoId": snippet["videoId"],
                    "language": snippet["language"],
                    "name": snippet["name"],
                    "isDraft": False,
                },
            },
        )

    def _captions_list(self, query: dict[str, str]) -> int:
        fake = self.fake
        video_id = query.get("videoId")
        if not video_id:
            return self._error(400, "badRequest", "youtube.captions", "videoId required")
        with fake.lock:
            if video_id not in fake.videos:
                return self._error(404, "videoNotFound", "youtube.captions", "unknown videoId")
            try:
                fake.charge("shared", 50)
            except QuotaExceeded:
                return self._error(403, "quotaExceeded", "youtube.quota", "shared quota exhausted")
            items = [
                {
                    "kind": "youtube#caption",
                    "id": caption["id"],
                    "etag": caption["etag"],
                    "snippet": {
                        "videoId": caption["video_id"],
                        "language": caption["language"],
                        "name": caption["name"],
                        "isDraft": False,
                    },
                }
                for caption in fake.captions.values()
                if caption["video_id"] == video_id
            ]
        page = self._paginate(items, query.get("pageToken"))
        payload: dict[str, Any] = {
            "kind": "youtube#captionListResponse",
            "etag": fake.next_etag(),
            "items": page["items"],
        }
        if "nextPageToken" in page:
            payload["nextPageToken"] = page["nextPageToken"]
        return self._respond(200, payload)

    def _paginate(self, items: list[Any], page_token: str | None) -> dict[str, Any]:
        """Slice to YouTube's default page size; fake tokens are offsets."""
        start = 0
        if page_token:
            try:
                start = max(0, int(page_token))
            except ValueError:
                start = 0
        page = items[start : start + DEFAULT_PAGE_SIZE]
        out: dict[str, Any] = {"items": page}
        if start + DEFAULT_PAGE_SIZE < len(items):
            out["nextPageToken"] = str(start + DEFAULT_PAGE_SIZE)
        return out

    # --- playlist items ------------------------------------------------------

    def _playlist_items_insert(self, one_shot: tuple[str, dict[str, Any]] | None) -> int:
        fake = self.fake
        try:
            body = json.loads(self._read_body() or b"{}")
        except ValueError:
            return self._error(400, "badRequest", "youtube.parameter", "body must be JSON")
        snippet = body.get("snippet") if isinstance(body.get("snippet"), dict) else {}
        playlist_id = snippet.get("playlistId")
        resource = snippet.get("resourceId") if isinstance(snippet.get("resourceId"), dict) else {}
        video_id = resource.get("videoId")
        if not playlist_id or not video_id or resource.get("kind") != "youtube#video":
            return self._error(
                400, "badRequest", "youtube.parameter", "playlistId and resourceId required"
            )
        with fake.lock:
            if playlist_id not in fake.playlists:
                return self._error(404, "playlistNotFound", "youtube.playlist", "unknown playlist")
            if video_id not in fake.videos:
                return self._error(404, "videoNotFound", "youtube.playlist", "unknown video")
            if fake.fault("duplicate_playlist_item", one_shot) is not None or any(
                item["playlist_id"] == playlist_id and item["video_id"] == video_id
                for item in fake.playlist_items.values()
            ):
                return self._error(
                    409, "videoAlreadyInPlaylist", "youtube.playlist", "already a member"
                )
            try:
                fake.charge("shared", 50)
            except QuotaExceeded:
                return self._error(403, "quotaExceeded", "youtube.quota", "shared quota exhausted")
            position = str(
                sum(
                    1 for item in fake.playlist_items.values() if item["playlist_id"] == playlist_id
                )
            )
            item_id = fake.next_id("item")
            title = (fake.videos[video_id].get("snippet") or {}).get("title", "")
            fake.playlist_items[item_id] = {
                "id": item_id,
                "etag": fake.next_etag(),
                "playlist_id": playlist_id,
                "video_id": video_id,
                "position": position,
                "title": title,
            }
        return self._respond(200, playlist_item_view(fake.playlist_items[item_id]))

    def _playlist_items_list(self, query: dict[str, str]) -> int:
        fake = self.fake
        playlist_id = query.get("playlistId")
        if not playlist_id:
            return self._error(400, "badRequest", "youtube.parameter", "playlistId required")
        with fake.lock:
            try:
                fake.charge("shared", 1)
            except QuotaExceeded:
                return self._error(403, "quotaExceeded", "youtube.quota", "shared quota exhausted")
            video_filter = query.get("videoId")
            items = [
                playlist_item_view(item)
                for item in fake.playlist_items.values()
                if item["playlist_id"] == playlist_id
                and (not video_filter or item["video_id"] == video_filter)
            ]
        payload: dict[str, Any] = {
            "kind": "youtube#playlistItemListResponse",
            "etag": fake.next_etag(),
            "pageInfo": {"totalResults": len(items), "resultsPerPage": len(items)},
        }
        page = self._paginate(items, query.get("pageToken"))
        payload["items"] = page["items"]
        if "nextPageToken" in page:
            payload["nextPageToken"] = page["nextPageToken"]
        return self._respond(200, payload)

    # --- response builders ------------------------------------------------------


def _coerce(raw: str) -> Any:
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        return raw


def method_name_for(method: str, path: str) -> str | None:
    table = {
        ("POST", "/upload/youtube/v3/videos"): "videos.insert",
        ("PUT", "/youtube/v3/videos"): "videos.update",
        ("GET", "/youtube/v3/videos"): "videos.list",
        ("GET", "/youtube/v3/channels"): "channels.list",
        ("POST", "/upload/youtube/v3/captions"): "captions.insert",
        ("GET", "/youtube/v3/captions"): "captions.list",
        ("POST", "/youtube/v3/playlistItems"): "playlistItems.insert",
        ("GET", "/youtube/v3/playlistItems"): "playlistItems.list",
    }
    return table.get((method, path))

    # --- API endpoints -----------------------------------------------------


def build_insert_response(video: dict[str, Any], session: dict[str, Any]) -> dict[str, Any]:
    """The 201 body: only requested parts echoed, plus id/etag/kind.
    containsSyntheticMedia is echoed here but never by videos.list (§12)."""
    parts = frozenset(session["parts"].split(",")) if session["parts"] else frozenset()
    out: dict[str, Any] = {"kind": "youtube#video", "etag": video["etag"], "id": video["id"]}
    if "snippet" in parts:
        out["snippet"] = video["snippet"]
    if "status" in parts:
        status: dict[str, Any] = {
            "uploadStatus": "uploaded",
            "privacyStatus": video["privacy"],
            "embeddable": True,
            "publicStatsViewable": False,
            "license": "youtube",
            "madeForKids": False,
        }
        if video.get("contains_synthetic") is not None:
            status["containsSyntheticMedia"] = video["contains_synthetic"]
        if video.get("publish_at"):
            status["publishAt"] = video["publish_at"]
        out["status"] = status
    return out


def processing_view(
    video: dict[str, Any], elapsed: float, fail: dict[str, Any] | None, slow: dict[str, Any] | None
) -> dict[str, Any]:
    parts_total = 10
    if fail is not None and fail.get("stage") == "processingStatus":
        return {
            "processingStatus": fail.get("status", "failed"),
            "processingFailureReason": fail.get("reason", "transcodeFailed"),
        }
    if slow is not None:
        # Pinned: stays processing regardless of the virtual clock.
        return {
            "processingStatus": "processing",
            "processingProgress": {
                "partsTotal": str(parts_total),
                "partsProcessed": "3",
                "timeLeftMs": "1000",
            },
        }
    if elapsed >= video["processing_delay"]:
        return {
            "processingStatus": "succeeded",
            "processingProgress": {
                "partsTotal": str(parts_total),
                "partsProcessed": str(parts_total),
                "timeLeftMs": "0",
            },
        }
    delay = video["processing_delay"]
    frac = min(1.0, elapsed / delay) if delay else 1.0
    processed = int(parts_total * frac)
    return {
        "processingStatus": "processing",
        "processingProgress": {
            "partsTotal": str(parts_total),
            "partsProcessed": str(processed),
            "timeLeftMs": str(int((1 - frac) * 5000)),
        },
    }


def video_view(
    fake: FakeYouTube, video: dict[str, Any], parts: frozenset[str], owner: bool
) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": "youtube#video", "etag": video["etag"], "id": video["id"]}
    elapsed = fake.clock - video["completed_at"]
    upload_status = "processed" if elapsed >= video["processing_delay"] else "uploaded"
    fail = fake.peek("fail_processing")
    slow = fake.peek("slow_processing")
    if fail is not None and fail.get("stage") == "uploadStatus":
        upload_status = fail.get("status", "failed")
    if "snippet" in parts:
        out["snippet"] = dict(video["snippet"])
    if "status" in parts:
        override = fake.peek("privacy_override")
        # §4: a scheduled time in the past publishes the video immediately,
        # so a video whose publishAt has passed reads as public (unless a
        # test fault overrides the privacy outright).
        privacy = override["privacy"] if override else video["privacy"]
        if not override and video.get("publish_at"):
            scheduled = _parse_publish_at(video["publish_at"])
            if scheduled is not None and scheduled <= fake.now:
                privacy = "public"
        status: dict[str, Any] = {
            "uploadStatus": upload_status,
            "privacyStatus": privacy,
            "embeddable": video.get("embeddable", True),
            "publicStatsViewable": video.get("publicStatsViewable", False),
            "license": video.get("license", "youtube"),
            "madeForKids": False,
        }
        if fail is not None and fail.get("stage") == "uploadStatus" and fail.get("reason"):
            status["failureReason"] = fail["reason"]
        if video.get("publish_at"):
            status["publishAt"] = video["publish_at"]
        # containsSyntheticMedia deliberately absent: write-only, not listed (§12).
        out["status"] = status
    if owner and "processingDetails" in parts:
        out["processingDetails"] = processing_view(video, elapsed, fail, slow)
    return out


def apply_update(video: dict[str, Any], body: dict[str, Any], parts: frozenset[str]) -> None:
    """Documented clear/preserve semantics of videos.update (research §3)."""
    if "snippet" in parts:
        snippet = body.get("snippet") or {}
        new = dict(video["snippet"])
        new["title"] = snippet["title"]
        new["categoryId"] = snippet["categoryId"]
        # Omitted non-preserved properties are cleared; defaultLanguage is preserved.
        new["description"] = snippet.get("description")
        new["tags"] = snippet.get("tags")
        new["defaultAudioLanguage"] = snippet.get("defaultAudioLanguage", "en-US")
        if snippet.get("defaultLanguage") is not None:
            new["defaultLanguage"] = snippet["defaultLanguage"]
        video["snippet"] = new
    if "status" in parts:
        st = body.get("status") or {}
        if st.get("publishAt") is not None and st.get("privacyStatus") != "private":
            raise ValueError("publishAt requires privacyStatus private in the same request")
        video["privacy"] = st.get("privacyStatus", video["privacy"])  # preserved when omitted
        video["contains_synthetic"] = st.get(  # preserved when omitted
            "containsSyntheticMedia", video.get("contains_synthetic")
        )
        if "publishAt" in st:
            video["publish_at"] = st["publishAt"]
        video["embeddable"] = st.get("embeddable", False)  # reset when omitted
        video["publicStatsViewable"] = st.get("publicStatsViewable", False)
        video["license"] = st.get("license", "youtube")


def playlist_item_view(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "youtube#playlistItem",
        "id": item["id"],
        "etag": item["etag"],
        "snippet": {
            "playlistId": item["playlist_id"],
            "resourceId": {"kind": "youtube#video", "videoId": item["video_id"]},
            "position": item["position"],
            "title": item["title"],
        },
        "contentDetails": {"videoId": item["video_id"], "note": "", "startAt": None, "endAt": None},
        "status": {"privacyStatus": "private"},
    }


# --- test-only state helpers -------------------------------------------------


def fake_state(fake: FakeYouTube) -> dict[str, Any]:
    with fake.lock:
        return {
            "clock": fake.clock,
            "quota": dict(fake.quota),
            "faults": dict(fake.faults),
            "video_count": len(fake.videos),
            "videos": {
                vid: {
                    "id": video["id"],
                    "channel_id": video["channel_id"],
                    "privacy": video["privacy"],
                    "snippet": video["snippet"],
                    "publish_at": video.get("publish_at"),
                    "completed_at": video["completed_at"],
                }
                for vid, video in fake.videos.items()
            },
            "sessions": [
                {
                    "id": s["id"],
                    "total": s["total"],
                    "received": s["received"],
                    "completed": s["completed"],
                }
                for s in fake.sessions.values()
            ],
            "captions": [
                {
                    "id": c["id"],
                    "video_id": c["video_id"],
                    "language": c["language"],
                    "name": c["name"],
                }
                for c in fake.captions.values()
            ],
            "playlist_items": [
                {"id": i["id"], "playlist_id": i["playlist_id"], "video_id": i["video_id"]}
                for i in fake.playlist_items.values()
            ],
            "playlists": sorted(fake.playlists),
            "request_count": len(fake.requests),
        }


def seed_state(fake: FakeYouTube, payload: dict[str, Any]) -> dict[str, Any]:
    channel = payload.get("channel_id", "chan1")
    with fake.lock:
        for playlist_id in payload.get("playlists", []):
            fake.playlists[playlist_id] = {"id": playlist_id, "title": playlist_id}
        for seed in payload.get("videos", []):
            video_id = seed.get("id") or fake.next_id("video")
            fake.videos[video_id] = {
                "id": video_id,
                "etag": fake.next_etag(),
                "channel_id": seed.get("channel_id", channel),
                "snippet": seed.get("snippet")
                or {
                    "title": video_id,
                    "description": "",
                    "tags": [],
                    "categoryId": "27",
                    "defaultLanguage": "en",
                },
                "privacy": seed.get("privacy", "public"),
                "contains_synthetic": seed.get("contains_synthetic"),
                "publish_at": seed.get("publish_at"),
                "completed_at": -10000.0,
                "processing_delay": 0.0,
                "embeddable": seed.get("embeddable", True),
                "publicStatsViewable": False,
                "license": "youtube",
            }
        for caption in payload.get("captions", []):
            caption_id = fake.next_id("caption")
            fake.captions[caption_id] = {
                "id": caption_id,
                "etag": fake.next_etag(),
                "video_id": caption["videoId"],
                "language": caption["language"],
                "name": caption["name"],
            }
        for member in payload.get("playlist_memberships", []):
            item_id = fake.next_id("item")
            playlist_id = member["playlistId"]
            video_id = member["videoId"]
            position = str(
                sum(1 for i in fake.playlist_items.values() if i["playlist_id"] == playlist_id)
            )
            fake.playlist_items[item_id] = {
                "id": item_id,
                "etag": fake.next_etag(),
                "playlist_id": playlist_id,
                "video_id": video_id,
                "position": position,
                "title": (fake.videos.get(video_id, {}).get("snippet") or {}).get("title", ""),
            }
    return {
        "videos": len(fake.videos),
        "playlists": len(fake.playlists),
        "captions": len(fake.captions),
        "items": len(fake.playlist_items),
    }
