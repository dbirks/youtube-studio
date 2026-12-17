"""SSRF guard: address table, URL validation, resolver behaviour."""

from __future__ import annotations

import pytest

from studio.research.errors import FetchError, SSRFBlocked
from studio.research.ssrf import check_ip, is_public_address, resolve_safe, validate_url

from .conftest import PUBLIC_IP, static_resolver

BLOCKED_V4 = [
    "127.0.0.1",
    "127.1.2.3",  # whole 127/8 is loopback
    "10.0.0.1",
    "172.16.5.4",
    "172.31.255.254",
    "192.168.1.1",
    "169.254.169.254",  # cloud metadata
    "169.254.1.1",
    "100.64.0.1",  # CGNAT
    "100.100.100.200",  # Alibaba metadata, inside CGNAT range
    "100.127.255.255",
    "0.0.0.0",
    "0.1.2.3",
    "224.0.0.1",  # multicast
    "239.255.255.250",
    "240.0.0.1",  # reserved
    "255.255.255.255",
]

BLOCKED_V6 = [
    "::1",
    "::",  # unspecified
    "fc00::1",
    "fd12:3456:789a::1",  # unique local
    "fe80::1",  # link-local
    "fec0::1",  # site-local
    "ff02::1",  # multicast
    "ff05::1",
    "2002:7f00:0001::",  # 6to4 tunnel
    "2001:0::1",  # Teredo
    "::ffff:127.0.0.1",  # IPv4-mapped loopback
    "::ffff:10.0.0.1",  # IPv4-mapped private
    "::ffff:169.254.169.254",
]

ALLOWED = [
    "8.8.8.8",
    PUBLIC_IP,
    "100.128.0.1",  # just outside CGNAT
    "104.16.0.1",
    "2606:4700::1111",
    "2001:4860:4860::8888",
    "2a00:1450::",
]


@pytest.mark.parametrize("address", BLOCKED_V4 + BLOCKED_V6)
def test_blocked_addresses(address: str) -> None:
    with pytest.raises(SSRFBlocked):
        check_ip(address)
    assert not is_public_address(address)


@pytest.mark.parametrize("address", ALLOWED)
def test_allowed_addresses(address: str) -> None:
    check_ip(address)  # must not raise
    assert is_public_address(address)


def test_check_ip_rejects_garbage() -> None:
    with pytest.raises(SSRFBlocked):
        check_ip("not-an-ip")


@pytest.mark.parametrize("url", ["ftp://example.test/x", "file:///etc/passwd", "data:text/html,hi"])
def test_validate_url_refuses_non_http(url: str) -> None:
    with pytest.raises(SSRFBlocked):
        validate_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://user:pass@example.test/",
        "https://user@example.test/",
        "http://:pass@example.test/",
    ],
)
def test_validate_url_refuses_credentials(url: str) -> None:
    with pytest.raises(SSRFBlocked):
        validate_url(url)


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "LOCALHOST",
        "db.localhost",
        "cache.internal",
        "node.local",
        "router.lan",
        "nas.home.arpa",
    ],
)
def test_validate_url_refuses_local_names(host: str) -> None:
    with pytest.raises(SSRFBlocked):
        validate_url(f"http://{host}/")


def test_validate_url_accepts_plain_urls() -> None:
    parsed = validate_url("https://example.test/some/path?q=1")
    assert parsed.host == "example.test"
    assert validate_url("http://8.8.8.8/").host == "8.8.8.8"


def test_validate_url_checks_ip_literals() -> None:
    with pytest.raises(SSRFBlocked):
        validate_url("http://127.0.0.1/x")
    with pytest.raises(SSRFBlocked):
        validate_url("http://[::1]/x")
    validate_url("http://[2606:4700::1111]/x")  # allowed


async def test_resolve_safe_blocks_private_answers() -> None:
    resolver = static_resolver({"evil.test": ["10.0.0.5"]})
    with pytest.raises(SSRFBlocked, match="evil.test"):
        await resolve_safe("evil.test", resolver)


async def test_resolve_safe_blocks_mixed_answers_rebinding_style() -> None:
    # A hostname answering both public and private is treated as hostile.
    resolver = static_resolver({"split.test": [PUBLIC_IP, "192.168.0.1"]})
    with pytest.raises(SSRFBlocked):
        await resolve_safe("split.test", resolver)


async def test_resolve_safe_returns_checked_addresses_ipv4_first() -> None:
    resolver = static_resolver({"ok.test": ["1.2.3.4", PUBLIC_IP, "2606:4700::1111"]})
    addresses = await resolve_safe("ok.test", resolver)
    assert addresses == ["1.2.3.4", PUBLIC_IP, "2606:4700::1111"]  # v4 before v6


async def test_resolve_safe_rejects_empty_answer() -> None:
    async def nothing(hostname: str) -> list[str]:
        return []

    with pytest.raises(FetchError):
        await resolve_safe("empty.test", nothing)
