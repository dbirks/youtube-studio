"""YouTube publisher: approval-bound, crash-safe uploads and bulk edits.

Modules:
- ``intent``: immutable PublishIntent + owner Approval, canonical-JSON digest.
- ``validate``: YouTube metadata limits (official docs, re-checked 2026-12-17).
- ``client``: loopback-guarded HTTP client; tokens never leave the callable.
- ``operation``: resumable publish state machine (persisted around effects).
- ``pg_store``: Postgres-backed store (claims as unique rows, leases on the
  database clock, compare-and-set saves).
- ``bulk``: previewable, re-fetch-before-write bulk metadata edits.
"""

from .bulk import BulkChange, BulkPlan, BulkReport, BulkResult, apply, prepare, retry_failures
from .client import LOOPBACK_HOSTS, UploadStatus, YouTubeClient
from .errors import (
    ApprovalStale,
    ClaimConflict,
    IntentMismatch,
    LiveYouTubeDisabled,
    OperationBusy,
    PublishError,
    SessionExpired,
    WrongChannel,
    YouTubeAPIError,
)
from .intent import (
    PRIVACY_STATUSES,
    Approval,
    PublishIntent,
    canonical_json,
    hash_file,
    sha256_hex,
)
from .operation import (
    DEFAULT_LEASE_TTL_S,
    STATE_ORDER,
    TERMINAL_STATES,
    JsonFileStore,
    OperationState,
    OperationStore,
    PublishOperation,
)
from .pg_store import PostgresOperationStore

__all__ = [
    "DEFAULT_LEASE_TTL_S",
    "LOOPBACK_HOSTS",
    "PRIVACY_STATUSES",
    "STATE_ORDER",
    "TERMINAL_STATES",
    "Approval",
    "ApprovalStale",
    "BulkChange",
    "BulkPlan",
    "BulkReport",
    "BulkResult",
    "ClaimConflict",
    "IntentMismatch",
    "JsonFileStore",
    "LiveYouTubeDisabled",
    "OperationBusy",
    "OperationState",
    "OperationStore",
    "PostgresOperationStore",
    "PublishError",
    "PublishIntent",
    "PublishOperation",
    "SessionExpired",
    "UploadStatus",
    "WrongChannel",
    "YouTubeAPIError",
    "YouTubeClient",
    "apply",
    "canonical_json",
    "hash_file",
    "prepare",
    "retry_failures",
    "sha256_hex",
]
