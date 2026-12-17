"""fetch(): local-server behaviour, SSRF on redirects, size/time limits."""

from __future__ import annotations

import hashlib

import pytest

from studio.research.errors import (
    FetchError,
    FetchTimeout,
    SSRFBlocked,
    TooManyRedirects,
    UnsupportedContent,
)
from studio.research.fetch import MAX_REDIRECTS, fetch, numbered_lines
from studio.research.quotes import find_quote

from .conftest import LocalTransport, RebindingResolver, static_resolver

HTML_PAGE = b"""<!doctype html>
<html><head><title>Engram notes</title><script>var x = "<ignore me>";</script></head>
<body><h1>Engram</h1>
<p>The model retains only 29&ndash;44% of performance.</p>
<table><tr><th>task</th><th>score</th></tr><tr><td>TriviaQA</td><td>29%</td></tr></table>
</body></html>"""


def _transport(server) -> LocalTransport:
    return LocalTransport(server.port)


async def test_html_fetch_extracts_title_headings_tables(server) -> None:
    server.respond(body=HTML_PAGE, content_type="text/html; charset=utf-8")
    result = await fetch(
        server.url("/page"),
        resolver=static_resolver({}),
        transport=_transport(server),
    )
    assert result.title == "Engram notes"
    assert "# Engram" in result.text
    assert "| task | score |" in result.text
    assert "| TriviaQA | 29% |" in result.text
    assert "ignore me" not in result.text  # script content dropped
    assert result.truncated is False
    assert result.content_type.startswith("text/html")
    assert result.sha256 == hashlib.sha256(HTML_PAGE).hexdigest()
    assert result.retrieved_at.endswith("Z")
    assert result.final_url == server.url("/page")


async def test_redirect_chain_is_followed(server) -> None:
    def behavior(path: str):
        if path == "/a":
            return 302, {"location": "/b"}, b""
        if path == "/b":
            return 301, {"location": "/c"}, b""
        return 200, {"content-type": "text/plain"}, b"landed on c"

    server._set(behavior)
    result = await fetch(
        server.url("/a"), resolver=static_resolver({}), transport=_transport(server)
    )
    assert result.text == "landed on c"
    assert result.final_url == server.url("/c")


async def test_too_many_redirects(server) -> None:
    server.redirect(server.url("/loop"))  # redirects to itself forever
    with pytest.raises(TooManyRedirects):
        await fetch(
            server.url("/start"), resolver=static_resolver({}), transport=_transport(server)
        )
    assert server.request_count >= MAX_REDIRECTS


async def test_redirect_to_private_host_is_blocked(server) -> None:
    server.redirect("http://private.test/secret")
    resolver = static_resolver({"private.test": ["10.0.0.5"]})
    with pytest.raises(SSRFBlocked, match="private.test"):
        await fetch(server.url("/go"), resolver=resolver, transport=_transport(server))


async def test_redirect_to_loopback_ip_is_blocked(server) -> None:
    server.redirect("http://127.0.0.1/admin")
    with pytest.raises(SSRFBlocked):
        await fetch(server.url("/go"), resolver=static_resolver({}), transport=_transport(server))


async def test_dns_rebinding_between_hops_is_blocked(server) -> None:
    # First answer public (allowed), redirect comes back to the same host and
    # the resolver now answers loopback: the second hop must be refused.
    server.redirect(server.url("/again"))
    resolver = RebindingResolver([["93.184.216.34"], ["127.0.0.1"]])
    with pytest.raises(SSRFBlocked):
        await fetch(server.url("/hop"), resolver=resolver, transport=_transport(server))
    assert resolver.calls >= 2


async def test_direct_private_host_is_blocked_before_connecting(server) -> None:
    resolver = static_resolver({"evil.test": ["169.254.169.254"]})
    with pytest.raises(SSRFBlocked):
        await fetch(
            "http://evil.test/latest/meta-data", resolver=resolver, transport=_transport(server)
        )
    assert server.request_count == 0  # nothing was sent to the server


@pytest.mark.parametrize("url", ["ftp://example.test/x", "http://user:pass@example.test/"])
async def test_unsafe_urls_refused(url: str) -> None:
    with pytest.raises(SSRFBlocked):
        await fetch(url, resolver=static_resolver({}), transport=LocalTransport(1))


async def test_size_limit_truncates(server) -> None:
    server.respond(body=b"x" * 5000, content_type="text/plain")
    result = await fetch(
        server.url("/big"),
        resolver=static_resolver({}),
        transport=_transport(server),
        max_bytes=100,
    )
    assert result.truncated is True
    assert result.sha256 == hashlib.sha256(b"x" * 100).hexdigest()
    assert len(result.text) == 100


async def test_time_limit(server) -> None:
    server.slow(2.0)
    with pytest.raises(FetchTimeout):
        await fetch(
            server.url("/slow"),
            resolver=static_resolver({}),
            transport=_transport(server),
            timeout=0.3,
        )


async def test_http_error_status(server) -> None:
    server.respond(status=404, body=b"not found", content_type="text/plain")
    with pytest.raises(FetchError, match="404"):
        await fetch(
            server.url("/missing"), resolver=static_resolver({}), transport=_transport(server)
        )


async def test_unsupported_content_type(server) -> None:
    server.respond(body=b"\x89PNG\r\n\x1a\n", content_type="image/png")
    with pytest.raises(UnsupportedContent):
        await fetch(
            server.url("/logo.png"), resolver=static_resolver({}), transport=_transport(server)
        )


async def test_broken_pdf(server) -> None:
    server.respond(body=b"this is definitely not a PDF", content_type="application/pdf")
    with pytest.raises(FetchError, match="PDF"):
        await fetch(
            server.url("/broken.pdf"), resolver=static_resolver({}), transport=_transport(server)
        )


def _two_page_pdf() -> bytes:
    import io

    def build(texts: list[str]) -> bytes:
        objs: dict[int, bytes] = {}
        objs[1] = b"<</Type/Catalog/Pages 2 0 R>>"
        kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(len(texts)))
        objs[2] = f"<</Type/Pages/Kids[{kids}]/Count {len(texts)}>>".encode()
        objs[6] = b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"
        for i, text in enumerate(texts):
            page_obj, content_obj = 3 + 2 * i, 4 + 2 * i
            stream = f"BT /F1 24 Tf 72 700 Td ({text}) Tj ET".encode()
            objs[page_obj] = (
                f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents {content_obj} 0 R"
                f"/Resources<</Font<</F1 6 0 R>>>>>>"
            ).encode()
            objs[content_obj] = (
                b"<</Length " + str(len(stream)).encode() + b">>stream\n" + stream + b"\nendstream"
            )
        out = io.BytesIO()
        out.write(b"%PDF-1.4\n")
        offsets = {}
        for num in sorted(objs):
            offsets[num] = out.tell()
            out.write(f"{num} 0 obj\n".encode() + objs[num] + b"\nendobj\n")
        xref_pos = out.tell()
        top = max(objs)
        out.write(f"xref\n0 {top + 1}\n".encode())
        out.write(b"0000000000 65535 f \n")
        for num in range(1, top + 1):
            out.write(f"{offsets.get(num, 0):010d} 00000 n \n".encode())
        out.write(f"trailer\n<</Size {top + 1}/Root 1 0 R>>\nstartxref\n{xref_pos}\n%%EOF".encode())
        return out.getvalue()

    return build(["Page one text here", "Page two text here"])


async def test_pdf_text_with_page_numbers(server) -> None:
    server.respond(body=_two_page_pdf(), content_type="application/pdf")
    result = await fetch(
        server.url("/paper.pdf"), resolver=static_resolver({}), transport=_transport(server)
    )
    assert result.text.count("\f") == 1  # one separator between the two pages
    locator = find_quote(result.text, "Page two text here")
    assert locator is not None and locator.page == 2
    locator_one = find_quote(result.text, "Page one text here")
    assert locator_one is not None and locator_one.page == 1


async def test_raw_github_file_as_is_with_line_numbers(server) -> None:
    body = b'{"ngram_size": 3,\n "block_size": 128}\n'
    server.respond(body=body, content_type="application/json")
    result = await fetch(
        "https://raw.githubusercontent.com/org/repo/main/config.json",
        resolver=static_resolver({}),
        transport=_transport(server),
    )
    assert result.text == body.decode()  # as-is, no reformatting
    numbered = numbered_lines(result.text)
    assert numbered.startswith('    1 | {"ngram_size": 3,')
    assert "    2 |" in numbered


async def test_raw_huggingface_file_as_is(server) -> None:
    server.respond(body=b'{"ngram_size": 3}', content_type="application/json")
    result = await fetch(
        "https://huggingface.co/Qwen/Qwen4-35B-A3B/raw/main/config.json",
        resolver=static_resolver({}),
        transport=_transport(server),
    )
    assert result.text == '{"ngram_size": 3}'
