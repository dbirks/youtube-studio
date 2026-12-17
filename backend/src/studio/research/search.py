"""Keyless search providers and a resilient combined search.

Providers (all usable without an API key, tested 2026-12-17):

* **arXiv** — official Atom API at ``export.arxiv.org``. Free, no key; arXiv
  asks for roughly one request per three seconds. Returns papers with
  abstracts.
* **Hugging Face Hub** — public REST search (``/api/models``,
  ``/api/datasets``). No key, no documented rate limit; heavy use may be
  throttled. The ``search`` parameter only matches one term (phrases return
  nothing), so the provider searches the query's first word. Returns
  model/dataset cards.
* **GitHub** — ``api.github.com/search/repositories``. Works unauthenticated
  but search is limited to 10 requests/minute per IP (403 with a
  ``X-RateLimit-Remaining: 0`` header when exhausted); an optional token
  raises that. Returns repositories.
* **Wikipedia** — MediaWiki Action API ``list=search``. Free; asks callers to
  identify themselves (we send a generic User-Agent) and to respect
  ``maxlag``. Long queries match nothing (terms are AND-ed), so the provider
  retries with fewer trailing words. Returns articles with snippets.
* **DuckDuckGo Lite** (general web) — the ``lite.duckduckgo.com`` HTML
  endpoint. This is the one that works today without a key, but it is an
  unofficial endpoint: no public API terms, aggressive bot detection (the
  ``html.`` variant answers 202 challenge pages from datacenter IPs; Lite
  answered us from this network even with a generic User-Agent), and
  undocumented rate limits. Treat it as best-effort: combined search keeps
  going when it fails. Results are wrapped ``/l/?uddg=`` redirect URLs that
  we decode.
* **SearXNG** (optional) — any self-hosted instance by URL, ``format=json``
  must be enabled there (many public instances disable it).

:func:`combined_search` runs providers in parallel, survives any of them
failing or timing out, merges duplicates (by normalized URL) and round-robins
the survivors so one chatty provider cannot dominate the top of the list.
"""

from __future__ import annotations

import asyncio
import dataclasses
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

import httpx

from .errors import SearchError
from .search_parsers import (
    parse_arxiv,
    parse_ddg_lite,
    parse_github,
    parse_huggingface,
    parse_searxng,
    parse_wikipedia,
)

USER_AGENT = "studio-research/0.1"
PROVIDER_TIMEOUT_S = 20.0


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str
    provider: str


class SearchProvider(Protocol):
    name: str

    async def search(self, query: str, limit: int = 10) -> list[SearchResult]: ...


def _client(timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
        timeout=timeout,
        follow_redirects=True,
    )


_STOPWORDS = frozenset(
    "a an and are as at be between by can did do does difference for from has have how in into is "
    "it its of on or than that the their there these this to use used uses using vs was were what "
    "when where which who why will with".split()
)
ARXIV_INTERVAL_S = 3.0
_arxiv_guard = threading.Lock()
_arxiv_next_slot = 0.0


async def _arxiv_turn(extra_wait: float = 0.0) -> None:
    """Wait for this process's next arXiv slot: they allow one request every three seconds."""
    global _arxiv_next_slot
    with _arxiv_guard:
        now = time.monotonic()
        slot = max(now + extra_wait, _arxiv_next_slot)
        _arxiv_next_slot = slot + ARXIV_INTERVAL_S
    await asyncio.sleep(slot - now)


def key_terms(query: str) -> list[str]:
    """Query words worth matching, most distinctive first.

    Names such as Qwen4 or DeepSeek (digits or inner capitals) come before
    capitalized words, which come before ordinary words.
    """
    words = [word.strip("\"'?!.,:;()[]") for word in query.split()]
    words = [word for word in words if word and word.lower() not in _STOPWORDS]

    def rank(word: str) -> int:
        if any(c.isdigit() for c in word) or any(c.isupper() for c in word[1:]):
            return 0
        return 1 if word[0].isupper() else 2

    return sorted(dict.fromkeys(words), key=rank)


class ArxivSearchProvider:
    """Official arXiv API; free, no key, ~1 request per 3 s recommended.

    The query is split into words and AND-ed as quoted phrases
    (``all:"word" AND all:"word" …``): arXiv treats a multi-word quoted
    string as one exact phrase, which almost never matches.
    """

    name = "arxiv"

    def __init__(self, timeout: float = PROVIDER_TIMEOUT_S) -> None:
        self._timeout = timeout

    async def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        tokens = key_terms(query)[:5]
        search_query = " AND ".join(f'all:"{token}"' for token in tokens) or f'all:"{query}"'
        params = {
            "search_query": search_query,
            "start": "0",
            "max_results": str(limit),
        }
        async with _client(self._timeout) as client:
            for attempt in range(3):
                await _arxiv_turn(extra_wait=3.0 * attempt)
                response = await client.get("https://export.arxiv.org/api/query", params=params)
                if response.status_code not in (429, 503):
                    break
            response.raise_for_status()
            items = parse_arxiv(response.text)
        return [SearchResult(title, url, snippet, self.name) for title, url, snippet in items]


class HuggingFaceSearchProvider:
    """Public Hub search over models and datasets; no key.

    Limitation: the Hub ``search`` parameter matches one search term —
    multi-word phrases routinely return nothing (observed 2026-12-17), so
    this provider searches the first word of the query, which in practice is
    the distinctive subject term.
    """

    name = "huggingface"

    def __init__(self, timeout: float = PROVIDER_TIMEOUT_S) -> None:
        self._timeout = timeout

    async def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        term = (key_terms(query) or [query])[0]
        results: list[SearchResult] = []
        async with _client(self._timeout) as client:
            for kind in ("models", "datasets"):
                try:
                    response = await client.get(
                        f"https://huggingface.co/api/{kind}",
                        params={"search": term, "limit": limit},
                    )
                    response.raise_for_status()
                    items = parse_huggingface(response.text, kind=kind)
                except (httpx.HTTPError, ValueError):
                    continue  # one kind failing should not sink the other
                results.extend(
                    SearchResult(title, url, snippet, self.name) for title, url, snippet in items
                )
        return results[: limit * 2]


class GitHubSearchProvider:
    """Repository search; unauthenticated search is ~10 requests/minute."""

    name = "github"

    def __init__(self, token: str | None = None, timeout: float = PROVIDER_TIMEOUT_S) -> None:
        self._token = token
        self._timeout = timeout

    async def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        headers = {"Accept": "application/vnd.github+json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        async with _client(self._timeout) as client:
            response = await client.get(
                "https://api.github.com/search/repositories",
                params={"q": query, "per_page": limit},
                headers=headers,
            )
            if response.status_code == 403 and "ratelimit" in response.headers:
                raise SearchError(
                    self.name, "GitHub rate limit exceeded (unauthenticated search is 10/min)"
                )
            response.raise_for_status()
            items = parse_github(response.text)
        return [SearchResult(title, url, snippet, self.name) for title, url, snippet in items]


class WikipediaSearchProvider:
    """MediaWiki Action API; free, asks callers to identify themselves.

    Long multi-term queries frequently match nothing (MediaWiki ANDs the
    terms), so on an empty result the provider retries with fewer trailing
    words until something is found or two words remain.
    """

    name = "wikipedia"

    def __init__(self, language: str = "en", timeout: float = PROVIDER_TIMEOUT_S) -> None:
        self._language = language
        self._timeout = timeout

    async def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        # Stop widening at half the words: one generic word finds unrelated pages.
        tokens = key_terms(query) or query.split()
        shortest = max(2, (len(tokens) + 1) // 2)
        attempts = [" ".join(tokens)]
        attempts.extend(" ".join(tokens[:n]) for n in range(len(tokens) - 1, shortest - 1, -1))
        results: list[SearchResult] = []
        for attempt in dict.fromkeys(attempts):
            results = await self._search_once(attempt, limit)
            if results:
                return results
        return results

    async def _search_once(self, query: str, limit: int) -> list[SearchResult]:
        params = {
            "action": "query",
            "list": "search",
            "srsearch": query,
            "srlimit": str(limit),
            "format": "json",
        }
        async with _client(self._timeout) as client:
            response = await client.get(
                f"https://{self._language}.wikipedia.org/w/api.php", params=params
            )
            response.raise_for_status()
            items = parse_wikipedia(response.text)
        return [SearchResult(title, url, snippet, self.name) for title, url, snippet in items]


class DuckDuckGoLiteProvider:
    """General web search via the unofficial DDG Lite HTML endpoint.

    Best-effort: bot detection and undocumented rate limits mean this can
    fail or return nothing; combined search treats it as one provider among
    several, never as the source of truth.
    """

    name = "duckduckgo"

    def __init__(self, timeout: float = PROVIDER_TIMEOUT_S) -> None:
        self._timeout = timeout

    async def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        async with _client(self._timeout) as client:
            response = await client.get("https://lite.duckduckgo.com/lite/", params={"q": query})
            response.raise_for_status()
            if response.status_code != 200 or "result-link" not in response.text:
                raise SearchError(self.name, "DuckDuckGo Lite returned a challenge or empty page")
            items = parse_ddg_lite(response.text)[:limit]
        return [SearchResult(title, url, snippet, self.name) for title, url, snippet in items]


class SearXNGProvider:
    """Optional: any SearXNG instance by URL; needs ``format=json`` enabled."""

    def __init__(self, base_url: str, timeout: float = PROVIDER_TIMEOUT_S) -> None:
        self.name = "searxng"
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout

    async def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        async with _client(self._timeout) as client:
            response = await client.get(
                f"{self._base_url}/search", params={"q": query, "format": "json"}
            )
            response.raise_for_status()
            try:
                items = parse_searxng(response.text)
            except ValueError as exc:
                raise SearchError(
                    self.name, "instance did not return JSON (is format=json enabled?)"
                ) from exc
        return [SearchResult(title, url, snippet, self.name) for title, url, snippet in items][
            :limit
        ]


def default_providers() -> list[SearchProvider]:
    """The five keyless providers, in the order combined search queries them."""
    return [
        ArxivSearchProvider(),
        HuggingFaceSearchProvider(),
        GitHubSearchProvider(),
        WikipediaSearchProvider(),
        DuckDuckGoLiteProvider(),
    ]


@dataclass(frozen=True)
class CombinedSearch:
    results: list[SearchResult]
    errors: dict[str, str]  # provider name -> plain-words failure reason


def _url_key(result: SearchResult) -> str:
    # Lowercased scheme/host/path, no query or fragment: two providers
    # reporting the same page usually differ only in those details.
    parts = urlsplit(result.url)
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.lower().rstrip('/')}"


def _merge(per_provider: Sequence[Sequence[SearchResult]]) -> list[SearchResult]:
    """Round-robin merge, dropping duplicates by normalized URL."""
    seen: set[str] = set()
    merged: list[SearchResult] = []
    depth = max((len(batch) for batch in per_provider), default=0)
    for position in range(depth):
        for batch in per_provider:
            if position < len(batch):
                result = batch[position]
                key = _url_key(result)
                if key not in seen:
                    seen.add(key)
                    merged.append(result)
    return merged


async def combined_search(
    query: str,
    providers: Sequence[SearchProvider] | None = None,
    *,
    limit: int = 10,
    timeout: float = PROVIDER_TIMEOUT_S,  # noqa: ASYNC109 - enforced via asyncio.timeout inside
) -> CombinedSearch:
    """Search all *providers* in parallel; failures become ``errors`` entries.

    Each provider gets its own deadline; a slow or broken provider is
    reported, not fatal. Results are deduplicated and interleaved.
    """
    selected = list(providers) if providers is not None else default_providers()

    async def run(provider: SearchProvider) -> list[SearchResult]:
        async with asyncio.timeout(timeout):
            return await provider.search(query, limit)

    gathered = await asyncio.gather(
        *(run(provider) for provider in selected), return_exceptions=True
    )
    errors: dict[str, str] = {}
    batches: list[list[SearchResult]] = []
    for provider, outcome in zip(selected, gathered, strict=True):
        if isinstance(outcome, BaseException):
            if isinstance(outcome, TimeoutError):
                errors[provider.name] = f"timed out after {timeout:g}s"
            elif isinstance(outcome, SearchError):
                errors[provider.name] = outcome.message
            else:
                errors[provider.name] = str(outcome) or type(outcome).__name__
            continue
        batches.append(outcome)
    return CombinedSearch(results=_merge(batches), errors=errors)


def as_dict(result: SearchResult) -> dict[str, str]:
    """Plain dict form for logs and model prompts."""
    return dataclasses.asdict(result)
