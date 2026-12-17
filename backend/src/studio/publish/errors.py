"""Error types for the publishing pipeline.

Errors here must never include credentials: no token values, no request
headers. Messages carry only status codes, documented reason enums and plain
words so they are safe for logs and audit records.
"""

from __future__ import annotations

from typing import Any

#: Statuses the resumable-upload guide marks as retriable (500/502/503/504),
#: plus rate limiting (429, and 403 rateLimitExceeded per the errors reference).
RETRIABLE_STATUSES = frozenset({500, 502, 503, 504, 429})
RETRIABLE_REASONS = frozenset({"backendError", "internalError", "rateLimitExceeded"})


class PublishError(Exception):
    """Base class for publisher failures."""


class ApprovalStale(PublishError):
    """The approved intent no longer matches the files or approval digest.

    Raised before anything is sent; the owner must re-approve.
    """


class IntentMismatch(PublishError):
    """The saved operation is bound to a different intent digest.

    Raised before any request when an operation is continued (or resumed)
    with an intent whose digest differs from the one the operation was
    created with: one operation only ever publishes its original intent.
    """


class WrongChannel(PublishError):
    """The token's channel differs from the intent's approved channel_id.

    Raised before any upload is created: publishing to the wrong channel is
    never an acceptable side effect, so nothing is sent beyond the read-only
    channel lookup that discovered the mismatch.
    """


class ClaimConflict(PublishError):
    """The intent digest is already claimed by a different operation.

    One approval is one upload: the store's claim(intent_digest,
    operation_id) is unique per digest, so a second operation id cannot
    upload the same approved intent again.
    """


class OperationBusy(PublishError):
    """Another live runner holds the exclusive lease on this operation."""


class LiveYouTubeDisabled(PublishError):
    """Refusal to construct a client pointed at a non-loopback YouTube host.

    The publisher may only talk to Google with an explicit ``allow_live=True``
    construction; nothing in the task/test path passes that.
    """


class SessionExpired(PublishError):
    """A resumable session URI returned 404 notFound.

    Recovery depends on how many bytes the server confirmed; the caller must
    decide between restarting the session and halting with needs_attention.
    """


class YouTubeAPIError(PublishError):
    """A non-2xx response from the YouTube API, in the documented envelope.

    Carries only the response envelope fields (status, domain, reason,
    message). It never echoes the request, its headers or any token.
    """

    def __init__(self, status_code: int, reason: str, domain: str, message: str) -> None:
        super().__init__(f"youtube api error {status_code} {reason}: {message}")
        self.status_code = status_code
        self.reason = reason
        self.domain = domain
        self.message = message

    @property
    def retriable(self) -> bool:
        return self.status_code in RETRIABLE_STATUSES or self.reason in RETRIABLE_REASONS

    @classmethod
    def from_response(cls, status_code: int, payload: Any) -> YouTubeAPIError:
        """Parse the core_errors envelope; fall back to the raw status."""
        reason = "unknown"
        domain = "global"
        message = ""
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                message = str(error.get("message", ""))
                errors = error.get("errors")
                if isinstance(errors, list) and errors:
                    first = errors[0]
                    if isinstance(first, dict):
                        domain = str(first.get("domain", domain))
                        reason = str(first.get("reason", reason))
        return cls(status_code, reason, domain, message)

    def __repr__(self) -> str:
        # Deliberately minimal: no request context, no headers, no tokens.
        return f"YouTubeAPIError(status={self.status_code}, reason={self.reason!r})"
