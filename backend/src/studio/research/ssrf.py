"""SSRF guard for the research fetcher.

Rules (from docs/architecture.md "Persistence and artifacts"): network fetch
is isolated with no access to private/loopback networks. Every URL is checked
before a connection is made:

* only ``http`` and ``https`` schemes,
* no credentials (``user:pass@host``) in the URL,
* the host is resolved with DNS and *every* returned address must be public:
  private, loopback, link-local, multicast, CGNAT (100.64/10), reserved,
  unspecified, IPv6 unique-local/site-local and tunnel prefixes are refused,
  for IPv4 and IPv6 (including IPv4-mapped and 6to4 forms),
* the connection is then pinned to one of the checked addresses
  (:mod:`studio.research.pinned`), and the whole check runs again on every
  redirect hop, so a DNS answer that changes between hops cannot slip through.

The resolver is injectable (``resolve_safe``/``fetch`` accept one) so tests can
exercise rebinding and private-address answers without touching the network.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import anyio
import httpx

from .errors import FetchError, SSRFBlocked

# Resolver type: hostname -> list of IP addresses (strings).
Resolver = Callable[[str], Awaitable[Sequence[str]]]

_CGNAT_V4 = ipaddress.IPv4Network("100.64.0.0/10")  # carrier-grade NAT / cloud metadata
_SITE_LOCAL_V6 = ipaddress.IPv6Network("fec0::/10")
_TEREDO_V6 = ipaddress.IPv6Network("2001:0::/32")
_SIX_TO_FOUR_V6 = ipaddress.IPv6Network("2002::/16")

# Hostname suffixes that are never fetched even though they might resolve.
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")
_BLOCKED_HOSTNAMES = frozenset({"localhost", "metadata", "metadata.google.internal"})


def check_ip(address: str) -> None:
    """Raise :class:`SSRFBlocked` unless *address* is a safe public address."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError as exc:
        raise SSRFBlocked(f"not an IP address: {address!r}", address=address) from exc
    reason = _refusal_reason(ip)
    if reason is not None:
        raise SSRFBlocked(f"refusing address {address}: {reason}", address=address)


def _refusal_reason(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str | None:
    """Return a plain-words reason for refusing *ip*, or None if it is allowed."""
    # Unwrap IPv4-in-IPv6 forms so ::ffff:127.0.0.1 is judged as 127.0.0.1.
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if isinstance(ip, ipaddress.IPv6Address):
        for network in (_SITE_LOCAL_V6, _TEREDO_V6, _SIX_TO_FOUR_V6):
            if ip in network:
                return f"address is in the reserved tunnel range {network}"
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return "address is private, loopback, link-local, multicast, reserved or unspecified"
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_V4:
        return "address is in the CGNAT range 100.64.0.0/10 (often cloud metadata)"
    return None


def is_public_address(address: str) -> bool:
    """Convenience predicate for tests and callers that want a boolean."""
    try:
        check_ip(address)
    except SSRFBlocked:
        return False
    return True


def validate_url(url: str | httpx.URL) -> httpx.URL:
    """Parse *url* and refuse anything the fetcher must not touch.

    Checks scheme, embedded credentials and (for IP-literal hosts) the address
    itself. Hostname resolution happens later in :func:`resolve_safe`.
    """
    parsed = url if isinstance(url, httpx.URL) else httpx.URL(url)
    if parsed.scheme not in ("http", "https"):
        raise SSRFBlocked(
            f"only http and https are allowed, got {parsed.scheme!r}", host=parsed.host
        )
    if parsed.username or parsed.password:  # httpx uses '' (not None) when absent
        raise SSRFBlocked("URLs with embedded credentials are refused", host=parsed.host)
    host = parsed.host
    if not host:
        raise SSRFBlocked("URL has no host", host=host)
    if parsed.port not in (None, 80, 443):
        raise SSRFBlocked(f"port {parsed.port} is refused; only 80 and 443", host=host)
    lowered = host.lower().rstrip(".")
    if lowered in _BLOCKED_HOSTNAMES or lowered.endswith(_BLOCKED_HOST_SUFFIXES):
        raise SSRFBlocked(f"host {host!r} is a local/internal name", host=host)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return parsed  # a real hostname; resolved (and checked) by resolve_safe
    check_ip(host)  # IP literal: check it directly, no DNS involved
    return parsed


async def default_resolver(hostname: str) -> list[str]:
    """Resolve *hostname* to IP addresses using the system resolver."""
    try:
        infos: list[Any] = await anyio.getaddrinfo(hostname, None)
    except OSError as exc:
        raise FetchError(f"could not resolve {hostname!r}: {exc}") from exc
    addresses = {str(info[4][0]) for info in infos}
    if not addresses:
        raise FetchError(f"no addresses returned for {hostname!r}")
    return sorted(addresses)


async def resolve_safe(hostname: str, resolver: Resolver | None = None) -> list[str]:
    """Resolve *hostname* and refuse the fetch unless every address is public.

    Returns the checked addresses, IPv4 first (some networks have no IPv6
    route even though DNS advertises one), each one safe to pin. If any
    answer is private this is refused outright: a hostname that resolves to
    both a public and a private address is treated as hostile (DNS rebinding
    and split-horizon DNS both look like this).
    """
    resolve = resolver or default_resolver
    addresses = list(await resolve(hostname))
    if not addresses:
        raise FetchError(f"no addresses returned for {hostname!r}")
    for address in addresses:
        try:
            check_ip(address)
        except SSRFBlocked as exc:
            raise SSRFBlocked(
                f"host {hostname!r} resolves to a refused address ({exc.address})",
                host=hostname,
                address=exc.address,
            ) from exc
    return sorted(addresses, key=lambda a: (ipaddress.ip_address(a).version, a))
