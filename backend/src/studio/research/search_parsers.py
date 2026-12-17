"""Pure parsers for the keyless search providers.

Each function turns one provider's response body into ``(title, url,
snippet)`` tuples. They are separate from the network providers so they can
be tested offline against recorded response shapes.
"""

from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlparse

Result = tuple[str, str, str]  # (title, url, snippet)

_ARXIV_NS = {"atom": "http://www.w3.org/2005/Atom"}
_WS = re.compile(r"\s+")
_TAG = re.compile(r"<[^>]+>")


def _clean(text: str, limit: int = 400) -> str:
    text = _WS.sub(" ", html.unescape(text)).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def parse_arxiv(xml_text: str) -> list[Result]:
    """arXiv Atom feed -> results. Snippet is the abstract, clipped."""
    root = ET.fromstring(xml_text)
    results: list[Result] = []
    for entry in root.findall("atom:entry", _ARXIV_NS):
        title = entry.findtext("atom:title", "", _ARXIV_NS)
        link = entry.findtext("atom:id", "", _ARXIV_NS)
        summary = entry.findtext("atom:summary", "", _ARXIV_NS)
        if not link.strip():
            continue
        results.append((_clean(title, 300), link.strip(), _clean(summary)))
    return results


def parse_github(payload: str | bytes) -> list[Result]:
    """GitHub repository-search JSON -> results."""
    data = json.loads(payload)
    results: list[Result] = []
    for item in data.get("items", []):
        full_name = item.get("full_name") or ""
        url = item.get("html_url") or ""
        description = item.get("description") or ""
        stars = item.get("stargazers_count")
        snippet = _clean(description)
        if stars is not None:
            snippet = f"{snippet} ({stars} stars)".strip()
        if full_name:
            results.append((full_name, url, snippet))
    return results


def parse_huggingface(payload: str | bytes, kind: str = "models") -> list[Result]:
    """Hugging Face Hub search JSON -> results.

    ``kind`` is ``models`` or ``datasets``; it only selects the URL path.
    """
    data = json.loads(payload)
    if not isinstance(data, list):
        return []
    results: list[Result] = []
    for item in data:
        identifier = item.get("id") or item.get("_id") or ""
        if not identifier:
            continue
        # Model pages live at the root; only datasets and spaces have a prefix.
        prefix = "" if kind == "models" else f"{kind}/"
        url = f"https://huggingface.co/{prefix}{identifier}"
        tags = [
            t
            for t in item.get("tags", [])
            if not t.startswith(("region:", "license:", "base_model"))
        ]
        bits = [f"{item.get('downloads', 0)} downloads", f"{item.get('likes', 0)} likes"]
        if tags:
            bits.append(", ".join(tags[:6]))
        results.append((identifier, url, _clean(" · ".join(bits), 300)))
    return results


def parse_wikipedia(payload: str | bytes) -> list[Result]:
    """Wikipedia Action API search JSON -> results."""
    data = json.loads(payload)
    pages = data.get("query", {}).get("search", [])
    results: list[Result] = []
    for page in pages:
        title = page.get("title") or ""
        if not title:
            continue
        url = "https://en.wikipedia.org/wiki/" + title.replace(" ", "_")
        snippet = _TAG.sub("", page.get("snippet", ""))
        results.append((title, url, _clean(snippet)))
    return results


class _DdgParser(HTMLParser):
    """Collects DDG-Lite result links (uddg-wrapped) and snippet cells."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []  # (decoded url, title)
        self.snippets: list[str] = []
        self._in_link = False
        self._in_snippet = False
        self._buffer: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        if tag == "a" and "result-link" in classes:
            self._in_link = True
            self._buffer = []
            self._href = attributes.get("href") or ""
        elif tag == "td" and "result-snippet" in classes:
            self._in_snippet = True
            self._buffer = []

    def handle_data(self, data: str) -> None:
        if self._in_link or self._in_snippet:
            self._buffer.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_link:
            self._in_link = False
            title = _clean("".join(self._buffer), 300)
            url = _decode_ddg_url(self._href)
            if url:
                self.links.append((url, title))
        elif tag == "td" and self._in_snippet:
            self._in_snippet = False
            self.snippets.append(_clean("".join(self._buffer)))


def _decode_ddg_url(href: str) -> str | None:
    """DDG Lite wraps results as /l/?uddg=<url>; unwrap and drop ads."""
    if not href:
        return None
    if href.startswith("//duckduckgo.com/l/"):
        href = "https:" + href
    parsed = urlparse(href)
    if parsed.path.startswith("/l/"):
        target = parse_qs(parsed.query).get("uddg", [""])[0]
        if not target:
            return None
    else:
        target = href
    if "duckduckgo.com/y.js" in target:  # ad click tracker
        return None
    return target


def parse_ddg_lite(html_text: str) -> list[Result]:
    """DuckDuckGo Lite HTML -> results (links paired positionally with snippets)."""
    parser = _DdgParser()
    parser.feed(html_text)
    parser.close()
    results: list[Result] = []
    for index, (url, title) in enumerate(parser.links):
        snippet = parser.snippets[index] if index < len(parser.snippets) else ""
        results.append((title or url, url, snippet))
    return results


def parse_searxng(payload: str | bytes) -> list[Result]:
    """SearXNG JSON format -> results."""
    data = json.loads(payload)
    results: list[Result] = []
    for item in data.get("results", []):
        title = item.get("title") or ""
        url = item.get("url") or ""
        if not url:
            continue
        content = item.get("content") or item.get("snippet") or ""
        results.append((_clean(title, 300), url, _clean(_TAG.sub("", content))))
    return results
