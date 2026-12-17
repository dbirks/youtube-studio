"""Fixtures for research tests.

Research tests are library tests: they never touch the database, so this
conftest overrides the root capture conftest's autouse database fixtures with
no-ops (same pattern as tests/publish/conftest.py). Network access comes from
a local HTTP server plus injected resolvers/transports, so the whole offline
suite runs without internet.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest

PUBLIC_IP = "93.184.216.34"  # example.com; passes the SSRF guard, never dialed


@pytest.fixture(scope="session", autouse=True)
def _apply_migrations() -> Any:  # noqa: D103 - override of root conftest fixture
    return None


@pytest.fixture(autouse=True)
def _clean_tables() -> Any:  # noqa: D103 - override of root conftest fixture
    return None


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - http.server API
        self.server.request_count += 1  # type: ignore[attr-defined]
        status, headers, body = self.server.behavior(self.path)  # type: ignore[attr-defined]
        try:
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # client gave up (timeout test); nothing to report

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        pass


class LocalServer:
    """Threaded HTTP server whose response behavior tests can reprogram."""

    def __init__(self) -> None:
        self.behavior: Callable[[str], tuple[int, dict[str, str], bytes]] = lambda path: (
            200,
            {"content-type": "text/plain; charset=utf-8"},
            b"local server",
        )
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.behavior = self.behavior  # type: ignore[attr-defined]
        self.httpd.request_count = 0  # type: ignore[attr-defined]
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    @property
    def request_count(self) -> int:
        return self.httpd.request_count  # type: ignore[attr-defined]

    @property
    def port(self) -> int:
        return self.httpd.server_address[1]

    def url(self, path: str = "/") -> str:
        return f"http://example.test{path}"

    def respond(
        self,
        status: int = 200,
        body: bytes = b"",
        content_type: str = "text/plain; charset=utf-8",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        headers = {"content-type": content_type}
        headers.update(extra_headers or {})
        self._set(lambda path: (status, headers, body))

    def redirect(self, location: str, status: int = 302) -> None:
        self._set(lambda path: (status, {"location": location}, b""))

    def slow(self, delay: float) -> None:
        def behavior(path: str) -> tuple[int, dict[str, str], bytes]:
            time.sleep(delay)
            return 200, {"content-type": "text/plain"}, b"too late"

        self._set(behavior)

    def _set(self, behavior: Callable[[str], tuple[int, dict[str, str], bytes]]) -> None:
        self.behavior = behavior
        self.httpd.behavior = behavior  # type: ignore[attr-defined]

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self._thread.join(timeout=5)


@pytest.fixture
def server() -> Any:
    local = LocalServer()
    yield local
    local.close()


class LocalTransport(httpx.AsyncBaseTransport):
    """Serves every request from the local server, whatever the hostname."""

    def __init__(self, port: int) -> None:
        self._port = port
        self._inner: httpx.AsyncHTTPTransport | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self._inner is None:
            self._inner = httpx.AsyncHTTPTransport()
        target = f"http://127.0.0.1:{self._port}{request.url.path}"
        if request.url.query:
            target = f"{target}?{request.url.query}"
        forwarded = httpx.Request(
            request.method,
            httpx.URL(target),
            headers=request.headers,
            stream=request.stream,
            extensions=request.extensions,
        )
        return await self._inner.handle_async_request(forwarded)

    async def aclose(self) -> None:
        if self._inner is not None:
            await self._inner.aclose()


def static_resolver(mapping: dict[str, Sequence[str]]) -> Callable[[str], Any]:
    """Resolver answering every hostname from *mapping* (default: PUBLIC_IP)."""

    async def resolve(hostname: str) -> list[str]:
        return list(mapping.get(hostname, [PUBLIC_IP]))

    return resolve


class RebindingResolver:
    """Returns a different answer per call — simulates DNS rebinding."""

    def __init__(self, answers: Sequence[Sequence[str]]) -> None:
        self.answers = [list(a) for a in answers]
        self.calls = 0

    async def __call__(self, hostname: str) -> list[str]:
        answer = self.answers[min(self.calls, len(self.answers) - 1)]
        self.calls += 1
        return list(answer)
