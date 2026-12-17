"""Fetch a URL into readable, hashable evidence text.

``fetch(url)`` returns a :class:`FetchResult` with the final URL, title,
readable text, content type, SHA-256 of the decoded response bytes, retrieval time and a
``truncated`` flag. Safety limits are fixed here:

* http/https only, no credentials, every redirect hop re-checked against the
  SSRF guard (see :mod:`studio.research.ssrf`) and pinned to the checked IP
  (:mod:`studio.research.pinned`),
* at most 5 redirects,
* at most 20 MB of raw response body (beyond that ``truncated`` is set and
  reading stops),
* at most 30 s for the whole fetch,
* a generic User-Agent with no personal or project-identifying details.

HTML becomes readable text with headings and tables kept (:mod:`studio.
research.htmltext`); PDFs become text with form-feed (``\\f``) page
separators; raw GitHub/Hugging Face files are returned as-is (use
:func:`numbered_lines` when line numbers are needed); other ``text/*`` and
common structured types are returned as-is. Anything else is refused with
:class:`~studio.research.errors.UnsupportedContent`.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import ipaddress
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urljoin

import httpx
import pypdf

from .errors import FetchError, FetchTimeout, TooManyRedirects, UnsupportedContent
from .htmltext import extract_html
from .pinned import PinnedTransport
from .ssrf import Resolver, resolve_safe, validate_url

MAX_BYTES = 20 * 1024 * 1024
MAX_REDIRECTS = 5
DEFAULT_TIMEOUT_S = 30.0
USER_AGENT = "studio-research/0.1"
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

_RAW_HOSTS = frozenset({"raw.githubusercontent.com"})
_RAW_PATH_MARKERS = ("/raw/", "/resolve/")


@dataclass(frozen=True)
class FetchResult:
    final_url: str
    title: str | None
    text: str
    content_type: str
    sha256: str
    retrieved_at: str  # RFC3339, UTC
    truncated: bool


def numbered_lines(text: str) -> str:
    """Return *text* with ``%5d | `` line numbers, for raw-file evidence."""
    return "".join(
        f"{number:5d} | {line}\n" for number, line in enumerate(text.splitlines(), start=1)
    )


def _is_raw_file(url: httpx.URL) -> bool:
    if url.host in _RAW_HOSTS:
        return True
    return url.host.endswith("huggingface.co") and any(m in url.path for m in _RAW_PATH_MARKERS)


def _pdf_to_text(data: bytes) -> tuple[str | None, str]:
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        pages = [page.extract_text() or "" for page in reader.pages]
    except Exception as exc:  # pypdf raises many error types for broken files
        raise FetchError(f"could not parse PDF: {exc}") from exc
    title = None
    try:
        meta = reader.metadata
        if meta is not None and meta.title:
            title = str(meta.title)
    except Exception:  # noqa: BLE001 - metadata is best-effort
        pass
    # Pages are separated by form feeds; page N has N-1 feeds before it, so
    # quotes.find_quote can map a match to its page.
    text = "\f".join(pages)
    return title, text


def _decode(data: bytes, content_type: str) -> str:
    charset = None
    for part in content_type.split(";")[1:]:
        name, _, value = part.strip().partition("=")
        if name.lower() == "charset":
            charset = value.strip('"').strip()
    for encoding in (charset, "utf-8"):
        if not encoding:
            continue
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def _process(data: bytes, content_type: str, url: httpx.URL) -> tuple[str | None, str]:
    lowered = content_type.lower()
    if "pdf" in lowered or data.startswith(b"%PDF"):
        return _pdf_to_text(data)
    if _is_raw_file(url):
        return None, _decode(data, content_type)
    if "html" in lowered:
        return extract_html(data)
    if lowered.startswith("text/") or any(
        t in lowered for t in ("json", "xml", "javascript", "yaml", "csv")
    ):
        return None, _decode(data, content_type)
    raise UnsupportedContent(f"cannot turn {content_type or 'unknown'} content into text")


async def fetch(
    url: str,
    *,
    resolver: Resolver | None = None,
    max_bytes: int = MAX_BYTES,
    timeout: float = DEFAULT_TIMEOUT_S,  # noqa: ASYNC109 - enforced via asyncio.timeout inside
    transport: httpx.AsyncBaseTransport | None = None,
) -> FetchResult:
    """Fetch *url* and return readable evidence text.

    ``transport`` exists for tests: an injected transport performs the I/O
    (for example against a local server) while the SSRF checks above still run
    with the injected ``resolver``. Production code must not inject one.
    """
    validate_url(url)
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*", "Accept-Language": "en"}
    current: httpx.URL = httpx.URL(url)
    try:
        async with asyncio.timeout(timeout):
            for hop in range(MAX_REDIRECTS + 1):
                final_url, response, data, truncated = await _one_hop(
                    current,
                    resolver=resolver,
                    max_bytes=max_bytes,
                    headers=headers,
                    transport=transport,
                )
                current = final_url
                if response.status_code in _REDIRECT_STATUSES:
                    location = response.headers.get("location")
                    await response.aclose()
                    if not location:
                        raise FetchError(f"redirect with no Location header from {final_url}")
                    if hop == MAX_REDIRECTS:
                        raise TooManyRedirects(f"more than {MAX_REDIRECTS} redirects from {url}")
                    current = httpx.URL(urljoin(str(final_url), location))
                    validate_url(str(current))
                    continue
                if response.status_code >= 400:
                    await response.aclose()
                    raise FetchError(f"HTTP {response.status_code} from {final_url}")
                try:
                    # A large PDF takes seconds to parse; keep the event loop free.
                    title, text = await asyncio.to_thread(
                        _process, data, response.headers.get("content-type", ""), current
                    )
                finally:
                    await response.aclose()
                retrieved_at = (
                    datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
                )
                return FetchResult(
                    final_url=str(current),
                    title=title,
                    text=text,
                    content_type=response.headers.get("content-type", ""),
                    sha256=hashlib.sha256(data).hexdigest(),
                    retrieved_at=retrieved_at,
                    truncated=truncated,
                )
    except TimeoutError as exc:
        raise FetchTimeout(f"fetch of {url} exceeded {timeout:g}s") from exc
    except httpx.HTTPError as exc:
        raise FetchError(f"could not read {url}: {type(exc).__name__}") from exc
    raise FetchError(f"unreachable: no response for {url}")  # pragma: no cover


async def _one_hop(
    url: httpx.URL,
    *,
    resolver: Resolver | None,
    max_bytes: int,
    headers: dict[str, str],
    transport: httpx.AsyncBaseTransport | None,
) -> tuple[httpx.URL, httpx.Response, bytes, bool]:
    host = url.host
    if is_ip_literal(host):
        candidates = [host]
    else:
        # Resolve once: the same checked answers are then pinned, so a
        # resolver that changes its answer between calls cannot split them.
        candidates = await resolve_safe(host, resolver)
    transports: list[httpx.AsyncBaseTransport] = (
        [transport] if transport is not None else [PinnedTransport(ip) for ip in candidates]
    )
    last_error: httpx.ConnectError | None = None
    for hop_transport in transports:
        try:
            async with httpx.AsyncClient(
                transport=hop_transport, headers=headers, follow_redirects=False, timeout=None
            ) as client:
                async with client.stream("GET", str(url)) as response:
                    chunks: list[bytes] = []
                    total = 0
                    truncated = False
                    # aiter_bytes, not aiter_raw: the SHA-256 and the evidence
                    # text must cover the decoded body, whatever Content-Encoding
                    # (gzip, deflate, …) the server applied on the wire.
                    async for chunk in response.aiter_bytes():
                        chunks.append(chunk)
                        total += len(chunk)
                        if total > max_bytes:
                            truncated = True
                            break
                    data = b"".join(chunks)[:max_bytes]
                    return url, response, data, truncated
        except httpx.ConnectError as exc:
            # Every candidate address passed the SSRF check; a dead one
            # (e.g. an IPv6 address on a network without a route) is tried
            # past before giving up.
            last_error = exc
            continue
    assert last_error is not None
    raise last_error


def is_ip_literal(host: str) -> bool:
    """True when *host* is already an IP address (no DNS needed)."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True
