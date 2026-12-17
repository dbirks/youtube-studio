"""Exceptions raised by the research tools.

All research errors share :class:`ResearchError` so callers (the director's
task runner) can tell library failures apart from application errors without
catching broad exception types.
"""

from __future__ import annotations


class ResearchError(Exception):
    """Base class for every error raised by ``studio.research``."""


class SSRFBlocked(ResearchError):
    """A URL or resolved address was refused by the SSRF guard.

    Raised before any connection is made (bad scheme, embedded credentials,
    private/loopback/link-local/multicast/CGNAT/metadata address) and again
    on every redirect hop.
    """

    def __init__(
        self, message: str, *, host: str | None = None, address: str | None = None
    ) -> None:
        super().__init__(message)
        self.host = host
        self.address = address


class FetchError(ResearchError):
    """A fetch failed for a reason other than the SSRF guard."""


class FetchTimeout(FetchError):
    """The whole fetch exceeded its time limit."""


class TooManyRedirects(FetchError):
    """More than the allowed number of redirects were followed."""


class UnsupportedContent(FetchError):
    """The response body could not be turned into readable text."""


class SearchError(ResearchError):
    """A search provider failed.

    Combined search collects these per provider instead of failing the whole
    query; the error message is plain words for the task log.
    """

    def __init__(self, provider: str, message: str) -> None:
        super().__init__(f"{provider}: {message}")
        self.provider = provider
        self.message = message
