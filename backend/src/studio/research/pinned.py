"""An httpx transport that pins connections to a pre-validated IP address.

The SSRF guard (:mod:`studio.research.ssrf`) resolves a hostname and checks
every answer. This transport then makes the actual TCP connection to *one of
the checked addresses* while keeping the original hostname for TLS SNI and
certificate validation (httpcore derives SNI from the origin, which we leave
untouched; only ``connect_tcp`` is redirected). That closes the DNS-rebinding
window between the check and the connection: the socket cannot silently
connect somewhere else.

Usage::

    ip = await resolve_safe("example.com")
    async with httpx.AsyncClient(transport=PinnedTransport(ip)) as client: ...

The transport is deliberately strict: a host without a pinned address raises
:class:`httpx.ConnectError` instead of falling back to normal resolution.
"""

from __future__ import annotations

import ssl
import typing

import certifi
import httpcore
import httpx

# httpcore exception -> httpx exception, mirroring httpx's own mapping so
# callers only ever see httpx errors regardless of the transport in use.
_EXCEPTION_MAP: dict[type[Exception], type[httpx.HTTPError]] = {
    httpcore.TimeoutException: httpx.TimeoutException,
    httpcore.ConnectTimeout: httpx.ConnectTimeout,
    httpcore.ReadTimeout: httpx.ReadTimeout,
    httpcore.WriteTimeout: httpx.WriteTimeout,
    httpcore.PoolTimeout: httpx.PoolTimeout,
    httpcore.ConnectError: httpx.ConnectError,
    httpcore.ReadError: httpx.ReadError,
    httpcore.WriteError: httpx.WriteError,
    httpcore.NetworkError: httpx.NetworkError,
    httpcore.ProtocolError: httpx.ProtocolError,
    httpcore.LocalProtocolError: httpx.LocalProtocolError,
    httpcore.RemoteProtocolError: httpx.RemoteProtocolError,
    httpcore.UnsupportedProtocol: httpx.UnsupportedProtocol,
    httpcore.ProxyError: httpx.ProxyError,
}

SOCKET_OPTION = (
    tuple[int, int, int] | tuple[int, int, bytes | bytearray] | tuple[int, int, None, int]
)


class _PinningBackend(httpcore.AsyncNetworkBackend):
    """Delegates to the anyio backend but connects to the pinned IP."""

    def __init__(self, pinned_ip: str) -> None:
        self._pinned_ip = pinned_ip
        self._inner: httpcore.AsyncNetworkBackend = typing.cast(
            httpcore.AsyncNetworkBackend, httpcore.AnyIOBackend()
        )

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - httpcore interface
        local_address: str | None = None,
        socket_options: typing.Iterable[SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        # `host` is the original hostname; ignore it and connect to the IP the
        # SSRF guard already checked. TLS still uses the hostname for SNI.
        return await self._inner.connect_tcp(
            self._pinned_ip,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109 - httpcore interface
        socket_options: typing.Iterable[SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise httpcore.UnsupportedProtocol("unix sockets are not supported by the pinned transport")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _ResponseStream(httpx.AsyncByteStream):
    def __init__(self, inner: typing.AsyncIterable[bytes]) -> None:
        self._inner = inner

    async def __aiter__(self) -> typing.AsyncIterator[bytes]:
        try:
            async for part in self._inner:
                yield part
        finally:
            aclose = getattr(self._inner, "aclose", None)
            if aclose is not None:
                await aclose()


class PinnedTransport(httpx.AsyncBaseTransport):
    """httpx async transport connecting only to *pinned_ip*."""

    def __init__(self, pinned_ip: str) -> None:
        self._pinned_ip = pinned_ip
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context,
            network_backend=_PinningBackend(pinned_ip),
        )

    @property
    def pinned_ip(self) -> str:
        return self._pinned_ip

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        core_request = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        try:
            core_response = await self._pool.handle_async_request(core_request)
        except Exception as exc:  # noqa: BLE001 - remapped below
            mapped = _EXCEPTION_MAP.get(type(exc))
            if mapped is None:
                for from_exc, to_exc in _EXCEPTION_MAP.items():
                    if isinstance(exc, from_exc) and (mapped is None or issubclass(to_exc, mapped)):
                        mapped = to_exc
            if mapped is None:
                raise
            raise mapped(str(exc)) from exc
        assert isinstance(core_response.stream, typing.AsyncIterable)
        return httpx.Response(
            status_code=core_response.status,
            headers=core_response.headers,
            stream=_ResponseStream(core_response.stream),
            extensions=core_response.extensions,
        )

    async def aclose(self) -> None:
        await self._pool.aclose()
