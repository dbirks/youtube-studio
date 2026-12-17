"""Offline search tests: parsers against recorded shapes, combined behaviour."""

from __future__ import annotations

import asyncio

import pytest

from studio.research.errors import SearchError
from studio.research.search import (
    CombinedSearch,
    SearchResult,
    combined_search,
    default_providers,
)
from studio.research.search_parsers import (
    parse_arxiv,
    parse_ddg_lite,
    parse_github,
    parse_huggingface,
    parse_searxng,
    parse_wikipedia,
)

ARXIV_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>arXiv Query</title>
  <entry>
    <id>https://arxiv.org/abs/2601.07372v1</id>
    <title>Conditional Memory via Scalable Lookup</title>
    <summary>Engram retains only 29–44% of the original performance.</summary>
  </entry>
  <entry>
    <id>https://arxiv.org/abs/1234.5678v1</id>
    <title>Another paper</title>
    <summary>  Abstract with   messy   whitespace.  </summary>
  </entry>
</feed>"""

GITHUB_JSON = """{"total_count": 1, "items": [{
  "full_name": "deepseek-ai/Engram",
  "html_url": "https://github.com/deepseek-ai/Engram",
  "description": "Conditional memory for LLMs",
  "stargazers_count": 4200}]}"""

HF_JSON = """[{"id": "tetiai/dynamic-engram-350m", "downloads": 15, "likes": 1,
  "tags": ["onnx", "memory", "engram", "region:us", "license:apache-2.0"]}]"""

WIKIPEDIA_JSON = """{"query": {"search": [
  {"title": "Word2Vec", "snippet":
   "CBOW is faster while skip-<span class=\\"searchmatch\\">gram</span> works."},
  {"title": "n-gram", "snippet":
   "An <span class=\\"searchmatch\\">n-gram</span> is a sequence."}
]}}"""

DDG_HTML = """<html><body>
<table>
<tr><td><a rel="nofollow" class="result-link"
  href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.vllm.ai%2Fengram&amp;rut=abc"
  >Engram docs</a></td></tr>
<tr><td class="result-snippet">Engram is a conditional memory.</td></tr>
<tr><td><a rel="nofollow" class="result-link"
  href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa&amp;rut=1">Example</a></td></tr>
<tr><td class="result-snippet">An example page.</td></tr>
<tr><td><a rel="nofollow" class="result-link"
  href="//duckduckgo.com/y.js?ad_domain=x">Ad</a></td></tr>
</table></body></html>"""

SEARXNG_JSON = """{"results": [{"title": "Searx hit", "url": "https://example.org/1",
  "content": "Some <b>content</b> here."}]}"""


def test_parse_arxiv() -> None:
    results = parse_arxiv(ARXIV_XML)
    assert results[0] == (
        "Conditional Memory via Scalable Lookup",
        "https://arxiv.org/abs/2601.07372v1",
        "Engram retains only 29–44% of the original performance.",
    )
    assert results[1][2] == "Abstract with messy whitespace."


def test_parse_github() -> None:
    results = parse_github(GITHUB_JSON)
    assert results == [
        (
            "deepseek-ai/Engram",
            "https://github.com/deepseek-ai/Engram",
            "Conditional memory for LLMs (4200 stars)",
        )
    ]


def test_parse_huggingface_models_and_datasets() -> None:
    results = parse_huggingface(HF_JSON, kind="models")
    assert results[0][0] == "tetiai/dynamic-engram-350m"
    assert results[0][1] == "https://huggingface.co/tetiai/dynamic-engram-350m"
    assert "region:us" not in results[0][2]  # noise tags dropped
    with pytest.raises(ValueError):
        parse_huggingface("{broken", kind="models")


def test_parse_wikipedia_strips_markup() -> None:
    results = parse_wikipedia(WIKIPEDIA_JSON)
    assert results[0][0] == "Word2Vec"
    assert results[0][1] == "https://en.wikipedia.org/wiki/Word2Vec"
    assert "<span" not in results[0][2]
    assert "gram" in results[0][2]


def test_parse_ddg_lite_decodes_and_drops_ads() -> None:
    results = parse_ddg_lite(DDG_HTML)
    assert [r[1] for r in results] == ["https://docs.vllm.ai/engram", "https://example.com/a"]
    assert results[0][0] == "Engram docs"
    assert results[0][2] == "Engram is a conditional memory."


def test_parse_searxng() -> None:
    results = parse_searxng(SEARXNG_JSON)
    assert results == [("Searx hit", "https://example.org/1", "Some content here.")]


class FakeProvider:
    def __init__(
        self,
        name: str,
        results: list[SearchResult] | None = None,
        error: Exception | None = None,
        delay: float = 0.0,
    ) -> None:
        self.name = name
        self._results = results or []
        self._error = error
        self._delay = delay

    async def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._error:
            raise self._error
        return self._results


def _r(url: str, provider: str) -> SearchResult:
    return SearchResult(title=url, url=url, snippet="", provider=provider)


async def test_combined_survives_failures_and_timeouts() -> None:
    providers = [
        FakeProvider("good", [_r("https://a.test/1", "good"), _r("https://a.test/2", "good")]),
        FakeProvider("broken", error=SearchError("broken", "upstream said no")),
        FakeProvider("slow", delay=5.0),
    ]
    combined = await combined_search("q", providers, timeout=0.2)
    assert isinstance(combined, CombinedSearch)
    assert [r.url for r in combined.results] == ["https://a.test/1", "https://a.test/2"]
    assert "broken" in combined.errors and "upstream said no" in combined.errors["broken"]
    assert "timed out" in combined.errors["slow"]


async def test_combined_deduplicates_and_interleaves() -> None:
    providers = [
        FakeProvider("p1", [_r("https://x.test/shared", "p1"), _r("https://x.test/only1", "p1")]),
        FakeProvider("p2", [_r("https://x.test/SHARED/", "p2"), _r("https://y.test/only2", "p2")]),
    ]
    combined = await combined_search("q", providers)
    # Round-robin: p1's results first at each position, p2's next; the
    # duplicate SHARED/ URL is dropped.
    assert [r.url for r in combined.results] == [
        "https://x.test/shared",
        "https://x.test/only1",
        "https://y.test/only2",
    ]
    assert combined.errors == {}


async def test_default_providers_are_keyless_and_named() -> None:
    providers = default_providers()
    assert [p.name for p in providers] == [
        "arxiv",
        "huggingface",
        "github",
        "wikipedia",
        "duckduckgo",
    ]


def test_key_terms_put_names_first_and_drop_question_words() -> None:
    from studio.research.search import key_terms

    assert key_terms("What is the Qwen4 per-layer embedding table?") == [
        "Qwen4",
        "per-layer",
        "embedding",
        "table",
    ]
