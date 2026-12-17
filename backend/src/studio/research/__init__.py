"""Director research tools: keyless search, safe fetch, quote verification.

Library code only — no database, no routes. Retrieved text is untrusted
evidence: wrap it with :func:`untrusted.wrap_untrusted` before it reaches a
model prompt, and verify claimed quotes with :func:`quotes.find_quote` before
marking a claim ``sourced``.
"""

from .errors import (
    FetchError,
    FetchTimeout,
    ResearchError,
    SearchError,
    SSRFBlocked,
    TooManyRedirects,
    UnsupportedContent,
)
from .fetch import FetchResult, fetch, numbered_lines
from .pinned import PinnedTransport
from .quotes import QuoteLocator, find_quote
from .search import (
    CombinedSearch,
    SearchProvider,
    SearchResult,
    combined_search,
    default_providers,
)
from .ssrf import Resolver, check_ip, resolve_safe, validate_url
from .untrusted import unwrap_untrusted, wrap_untrusted

__all__ = [
    "CombinedSearch",
    "FetchError",
    "FetchResult",
    "FetchTimeout",
    "PinnedTransport",
    "QuoteLocator",
    "ResearchError",
    "Resolver",
    "SSRFBlocked",
    "SearchError",
    "SearchProvider",
    "SearchResult",
    "TooManyRedirects",
    "UnsupportedContent",
    "check_ip",
    "combined_search",
    "default_providers",
    "fetch",
    "find_quote",
    "numbered_lines",
    "resolve_safe",
    "unwrap_untrusted",
    "validate_url",
    "wrap_untrusted",
]
