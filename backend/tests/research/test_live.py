"""Live tests: real providers, real fetches, real quote verification.

Run with ``uv run pytest -q tests/research -m live``. These need internet and
hit third-party services; they are deselected by ``-m "not live"``.
"""

from __future__ import annotations

import json

import pytest

from studio.research.fetch import fetch
from studio.research.quotes import find_quote
from studio.research.search import (
    ArxivSearchProvider,
    DuckDuckGoLiteProvider,
    GitHubSearchProvider,
    HuggingFaceSearchProvider,
    WikipediaSearchProvider,
)

QUERY = "Engram conditional memory n-gram embeddings"
ARXIV_HTML_URL = "https://arxiv.org/html/2601.07372v1"
HF_CONFIG_URL = "https://huggingface.co/Qwen/Qwen4-35B-A3B/raw/main/config.json"

pytestmark = pytest.mark.live


@pytest.mark.parametrize(
    "provider",
    [
        ArxivSearchProvider(),
        HuggingFaceSearchProvider(),
        GitHubSearchProvider(),
        WikipediaSearchProvider(),
        DuckDuckGoLiteProvider(),
    ],
    ids=["arxiv", "huggingface", "github", "wikipedia", "duckduckgo"],
)
async def test_provider_finds_engram_results(provider) -> None:
    results = await provider.search(QUERY, limit=5)
    assert results, f"{provider.name} returned nothing"
    for result in results:
        assert result.url.startswith("http")
        assert result.provider == provider.name


async def test_fetch_arxiv_html_and_verify_quote() -> None:
    result = await fetch(ARXIV_HTML_URL)
    assert "Engram" in result.text
    locator = find_quote(result.text, "retaining only 29")
    assert locator is not None, "quote 'retaining only 29' not found in arXiv HTML"
    assert locator.line > 0


async def test_fetch_hf_config_and_verify_quote() -> None:
    result = await fetch(HF_CONFIG_URL)
    config = json.loads(result.text)  # raw file arrives as-is and is valid JSON
    assert "ngram_size" in config["text_config"]
    locator = find_quote(result.text, "ngram_size")
    assert locator is not None
    assert locator.line > 0


async def test_real_pinned_transport_reaches_arxiv() -> None:
    # No injected resolver or transport: exercises default_resolver and
    # PinnedTransport end to end.
    result = await fetch("https://export.arxiv.org/api/query?search_query=all:engram&max_results=1")
    assert "arxiv.org" in result.final_url
    assert len(result.text) > 0
