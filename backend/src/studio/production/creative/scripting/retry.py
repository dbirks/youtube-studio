"""Retry wrapper for every model call in this package.

The inference backend answers 429 ``backend at capacity`` when busy; that
killed a live run on 2026-12-17. Every call therefore waits and tries again
(5, 15, 30, 60 seconds with jitter, up to 5 minutes) before it fails.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable

import httpx
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError

#: Backoff ladder in seconds; after the last entry the last delay repeats
#: until MAX_RETRY_S has elapsed since the first attempt.
RETRY_DELAYS_S = (5.0, 15.0, 30.0, 60.0)
MAX_RETRY_S = 300.0
#: Added to every delay so concurrent callers do not retry in lockstep.
JITTER_S = 2.0


def is_temporary(exc: BaseException) -> bool:
    """True when waiting can help: service busy or failing, timeout, connection."""
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, ModelHTTPError):
            return seen.status_code in (408, 429) or seen.status_code >= 500
        if isinstance(seen, ModelAPIError | httpx.TransportError | TimeoutError | ConnectionError):
            return True
        seen = seen.__cause__
    return False


async def retry_call[T](make_call: Callable[[], Awaitable[T]], *, label: str) -> T:
    """Run ``make_call`` until it returns or the retry budget is exhausted.

    Only temporary failures (429, 5xx, timeouts, connection errors) are retried
    on the ladder above. Anything else, such as a bad request, an unusable answer
    or a bug, is raised at once: waiting would only hide it.
    ``label`` names the step for the traceback.
    """
    started = time.monotonic()
    attempt = 0
    while True:
        try:
            return await make_call()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not is_temporary(exc):
                raise
            elapsed = time.monotonic() - started
            if elapsed >= MAX_RETRY_S:
                raise RuntimeError(
                    f"scripting step '{label}' kept failing for {elapsed:.0f}s"
                ) from exc
            index = min(attempt, len(RETRY_DELAYS_S) - 1)
            delay = RETRY_DELAYS_S[index] + random.uniform(0.0, JITTER_S)
            attempt += 1
            await asyncio.sleep(delay)
