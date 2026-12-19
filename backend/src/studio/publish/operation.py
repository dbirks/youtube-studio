"""Durable publish operation: a resumable state machine around one upload.

Saves state before and after every remote effect, so a crash or restart
continues exactly where it left off and never creates a second video:

- First step: re-hash the actual render/caption files and compare with the
  approved intent; a mismatch stops with :class:`ApprovalStale` before
  anything is sent.
- The resumable session URI is persisted before any bytes are sent.
- A lost final response is resolved by a status query (the server replays
  the original 201), never by re-uploading.
- If the session expired after all bytes were sent and the result is
  unknown, the operation halts in ``needs_attention`` and never uploads
  again by itself.
- Caption and playlist 409s mean "already done" only after a membership
  check confirms the track/item exists.
- The channel the token belongs to is read (channels.list, mine=true)
  before any session exists; a different channel refuses with no upload.
- Upload and caption bytes are hashed and sent from one open file handle,
  so a file swapped after the approval check cannot be uploaded.
- The privacy YouTube returns is compared with the approved one as soon as
  the video id is known and again at the end; missing or different means
  ``needs_attention`` with both values in the message.

Storage is behind :class:`OperationStore` so the app can connect Postgres
later; :class:`JsonFileStore` is the simple file-backed implementation used
by tests and the crash-recovery worker.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, Protocol

import httpx

from .client import YouTubeClient
from .errors import (
    ApprovalStale,
    ClaimConflict,
    IntentMismatch,
    OperationBusy,
    PublishError,
    WrongChannel,
    YouTubeAPIError,
)
from .intent import hash_file
from .validate import assert_publish_at_future, validate_intent

#: Ordered pipeline states. ``failed`` and ``needs_attention`` are terminal.
STATE_ORDER = (
    "verified",
    "session_created",
    "uploading",
    "uploaded",
    "processing",
    "captions_done",
    "playlists_done",
    "complete",
)
TERMINAL_STATES = frozenset({"complete", "failed", "needs_attention"})

#: After this many session recreations the operation refuses to continue.
MAX_SESSION_ATTEMPTS = 2

#: pending_step -> persisted state to re-enter from on resume(). Steps are
#: idempotent (status queries, membership checks, 409 handling), so
#: re-entering a step is always safe; a known video_id pins the upload as
#: finished, and a video that may exist is never re-uploaded blindly.
_RESUME_ENTRY = {
    "upload": "uploaded",  # only valid when a video id is known
    "processing": "processing",
    "captions": "processing",  # redo the wait, then captions (409-safe)
    "playlists": "captions_done",
    "complete": "playlists_done",
}


#: Default seconds a lease stays valid without a heartbeat renewal.
DEFAULT_LEASE_TTL_S = 30.0


def state_proves_untouched_failure(state_doc: Any) -> bool:
    """Store repair A: may a claim held by a *different* operation be handed over?

    Only when the old operation's persisted state document proves it is
    final-failed, carries no video id, and never opened a session or sent a
    byte. A missing, corrupt, live or ambiguous document is not proof — the
    claim is kept and the refusal explains why. Both stores
    (:class:`JsonFileStore` and
    :class:`~studio.publish.pg_store.PostgresOperationStore`) apply this one
    rule.
    """
    return (
        isinstance(state_doc, dict)
        and state_doc.get("state") == "failed"
        and not state_doc.get("video_id")
        and not state_doc.get("session_uri")
        and not state_doc.get("all_bytes_sent")
        and (state_doc.get("received_bytes") or 0) == 0
    )


class OperationStore(Protocol):
    """Durable key-value storage for operation state (Postgres in the app).

    ``load``/``save`` are the basics. ``claim``, ``acquire_lease``,
    ``renew_lease`` and ``release_lease`` are **required**: :class:
    `PublishOperation` refuses a store that lacks any of them at
    construction (``TypeError``). There is deliberately no weaker fallback
    (no in-process claim ledger, no same-host flock): a store that cannot
    guard duplicates and concurrency must not be able to run an upload at
    all. ``JsonFileStore`` and ``PostgresOperationStore`` implement all of
    them.

    What an implementation must guarantee (exactly):

    1. **Claim**: a unique claim per intent digest (and per
       ``(channel_id, render_sha256)`` unless the intent allows duplicates).
       A digest already held by a *different* operation_id must fail with
       :class:`ClaimConflict` — unless the holding operation provably never
       opened an upload session and sent no byte and is in a final failed
       state, in which case the claim may pass to the new operation (the
       owner fixed the intent and re-approved). Re-claiming by the same
       operation_id must succeed; ``fresh=True`` (saved state lost) must
       fail when the claim already produced a video. One approval is one
       upload: the claim is the unique row.
    2. **Lease**: one row per operation with ``(holder, expires_at)``.
       Acquire must be a single atomic compare-and-set guarded by the row
       lock: two concurrent acquires must never both succeed. A lease may be
       taken over only when it has expired or the holder released it.
       Expiry is evaluated with the database clock.
    3. **Heartbeat**: renew extends ``expires_at`` only for the current
       holder and fails once the lease was taken over or expired. A holder
       that dies must become takeover-able after expiry, with no operator
       action.
    4. **Release**: clears the lease only for the current holder.
    5. **Save**: compare-and-set on (lease holder, version): a save whose
       holder or version moved on must fail, never clobber the new holder's
       state.

    A runner that discovers its lease was lost must stop working on the
    operation; the state it last saved is the resume point for the new
    holder. Postgres cannot check holder liveness the way a same-host file
    store can, so expiry + heartbeat is the only takeover mechanism there.
    """

    def load(self, operation_id: str) -> dict[str, Any] | None: ...

    def save(self, operation_id: str, state: dict[str, Any]) -> None: ...

    def claim(
        self,
        intent_digest: str,
        operation_id: str,
        *,
        fresh: bool = False,
        video_id: str | None = None,
        completed: bool = False,
        channel_id: str | None = None,
        render_sha256: str | None = None,
        allow_duplicate_render: bool = False,
    ) -> dict[str, Any]: ...

    def acquire_lease(
        self, operation_id: str, holder: str, ttl_s: float = DEFAULT_LEASE_TTL_S
    ) -> bool: ...

    def renew_lease(
        self, operation_id: str, holder: str, ttl_s: float = DEFAULT_LEASE_TTL_S
    ) -> bool: ...

    def release_lease(self, operation_id: str, holder: str) -> None: ...


#: Sentinel: a claim/lease file exists but cannot be read as JSON.
_CORRUPT_CLAIM = object()


def _pid_alive(holder: str) -> bool:
    """Best-effort holder liveness for same-host lease takeover.

    Only used when the holder id starts with a PID. A PID that cannot be
    signalled with 0 is gone (or reused, which errs on the safe side);
    a PID that belongs to someone else's process counts as alive.
    """
    head = holder.split(":", 1)[0]
    if not head.isdigit():
        return True  # unknown holder shape: fall back to expiry only
    try:
        os.kill(int(head), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (ValueError, OSError):
        return True
    return True


class JsonFileStore:
    """File-backed store: one JSON document per operation, atomic replaces.

    Tests-only convenience store. Same-host cross-process truth comes from
    three layers: short flocks around every check-and-write, a per-instance
    registry of leases this store holds (so a deleted or half-written lease
    file cannot hand the operation to a second runner while the first is
    alive), and expiry checked against both wall and monotonic clocks (plus
    the boot id), so a wall-clock jump cannot steal a live holder's lease.
    """

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        #: operation_id -> (holder, wall_expires, mono_expires, boot_id)
        self._held_leases: dict[str, tuple[str, float, float, str | None]] = {}
        self._boot: str | None = None
        self._boot_read = False

    def _path(self, operation_id: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in operation_id)
        return self.directory / f"{safe}.json"

    def load(self, operation_id: str) -> dict[str, Any] | None:
        path = self._path(operation_id)
        if not path.exists():
            return None
        try:
            with open(path, encoding="utf-8") as handle:
                data: Any = json.load(handle)
        except (ValueError, OSError) as exc:
            # Fail closed: an unreadable state file is not "no state"; a
            # fresh run would re-upload an intent that may already exist.
            raise PublishError(
                f"state file {path} is unreadable or corrupt; refusing to treat "
                f"operation {operation_id!r} as fresh"
            ) from exc
        if not isinstance(data, dict):
            raise PublishError(
                f"state file {path} does not hold an operation document; "
                f"refusing to treat operation {operation_id!r} as fresh"
            )
        return data

    def save(self, operation_id: str, state: dict[str, Any]) -> None:
        path = self._path(operation_id)
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(state, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)

    # --- claims -------------------------------------------------------------

    def _claims_dir(self) -> Path:
        path = self.directory / "claims"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _renders_dir(self) -> Path:
        path = self.directory / "renders"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _leases_dir(self) -> Path:
        path = self.directory / "leases"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @staticmethod
    def _safe(name: str) -> str:
        return "".join(c if c.isalnum() or c in "-_" else "_" for c in name)

    def claim(
        self,
        intent_digest: str,
        operation_id: str,
        *,
        fresh: bool = False,
        video_id: str | None = None,
        completed: bool = False,
        channel_id: str | None = None,
        render_sha256: str | None = None,
        allow_duplicate_render: bool = False,
    ) -> dict[str, Any]:
        """One approval is one upload, enforced by two unique claim records.

        The digest claim keys on the intent digest; the render claim keys on
        ``(channel_id, render_sha256)`` so the same approved render cannot be
        uploaded twice for one channel under a new title or description (a
        new digest) unless the approved intent itself carries
        ``allow_duplicate_render``. Records are created atomically (unique
        temp file + ``os.link``), so the path only ever holds complete JSON;
        a record held by a different operation raises :class:`ClaimConflict`
        naming the earlier upload, and ``fresh=True`` (the saved operation
        state is lost) refuses any claim that already produced a video.
        """
        record = self._claim_record(
            self._claims_dir(),
            f"{self._safe(intent_digest)}.json",
            "intent digest",
            intent_digest[:16],
            operation_id,
            fresh=fresh,
            video_id=video_id,
            completed=completed,
        )
        if channel_id and render_sha256 and not allow_duplicate_render:
            self._claim_record(
                self._renders_dir(),
                f"{self._safe(channel_id)}-{self._safe(render_sha256)}.json",
                f"render for channel {channel_id!r}",
                render_sha256[:16],
                operation_id,
                fresh=fresh,
                video_id=video_id,
                completed=completed,
            )
        return record

    def _claim_record(
        self,
        directory: Path,
        filename: str,
        what: str,
        what_label: str,
        operation_id: str,
        *,
        fresh: bool,
        video_id: str | None,
        completed: bool,
    ) -> dict[str, Any]:
        path = directory / filename
        with open(path.with_suffix(".lock"), "a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                raw_existing = self._read_claim(path)
                corrupt = raw_existing is _CORRUPT_CLAIM
                # Half-written or tampered record. This code only ever
                # links complete files into place, so a corrupt file
                # means a crashed or foreign writer: recover by
                # replacing it instead of bricking the owning operation.
                existing: dict[str, Any] | None = (
                    raw_existing if isinstance(raw_existing, dict) else None
                )
                if existing is None:
                    payload: dict[str, Any] = {
                        "operation_id": operation_id,
                        "claimed_at": datetime.now(UTC).isoformat(),
                        "video_id": None,
                        "completed": False,
                    }
                    if corrupt:
                        self._replace_claim(path, payload)
                    else:
                        self._write_new_claim(path, payload)
                    return payload
                holder = existing.get("operation_id")
                prior = self._prior_link(existing)
                if holder != operation_id:
                    if not isinstance(holder, str) or not self._can_hand_over(holder):
                        raise ClaimConflict(
                            f"{what} ({what_label}…) is already claimed by operation "
                            f"{holder!r}{'; earlier upload: ' + prior if prior else ''}; "
                            "one approval is one upload"
                            f"; operation {holder!r} is not provably untouched — no "
                            "final-failed state document without a video id, an opened "
                            "session or a sent byte — so the claim is kept"
                        )
                    # Repair A handover: the old operation failed in a final
                    # state without ever opening a session or sending a byte,
                    # so the claim passes to this operation.
                    existing = {
                        "operation_id": operation_id,
                        "claimed_at": datetime.now(UTC).isoformat(),
                        "video_id": None,
                        "completed": False,
                    }
                    self._replace_claim(path, existing)
                    return existing
                if fresh and (existing.get("video_id") or existing.get("completed")):
                    raise ClaimConflict(
                        f"operation {operation_id!r} already uploaded for this {what} "
                        f"({what_label}…){'; earlier upload: ' + prior if prior else ''}; "
                        "the saved state is lost and a second upload is refused"
                    )
                if video_id is not None and existing.get("video_id") not in (None, video_id):
                    raise ClaimConflict(
                        f"claim for {what} ({what_label}…) already carries video "
                        f"{existing.get('video_id')!r}; refusing to record {video_id!r}"
                    )
                changed = False
                if video_id is not None and not existing.get("video_id"):
                    existing["video_id"] = video_id
                    existing["youtube_url"] = self._watch_url(video_id)
                    changed = True
                if completed and not existing.get("completed"):
                    existing["completed"] = True
                    changed = True
                if changed:
                    self._replace_claim(path, existing)
                return existing
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)

    @staticmethod
    def _read_claim(path: Path) -> dict[str, Any] | None | object:
        try:
            data: Any = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (ValueError, OSError):
            return _CORRUPT_CLAIM
        return data if isinstance(data, dict) else _CORRUPT_CLAIM

    def _can_hand_over(self, old_operation_id: str) -> bool:
        """Store repair A: only the old operation's own persisted state can
        prove it never opened a session or sent a byte. A missing, corrupt
        or non-failed document is not proof; the claim is kept."""
        try:
            doc = self.load(old_operation_id)
        except PublishError:
            return False
        return state_proves_untouched_failure(doc)

    @staticmethod
    def _write_new_claim(path: Path, payload: dict[str, Any]) -> None:
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(tmp, path)  # atomic: complete JSON or nothing
            except FileExistsError:
                raise
            except OSError:
                os.replace(tmp, path)  # filesystem without hardlinks
        finally:
            tmp.unlink(missing_ok=True)

    @staticmethod
    def _replace_claim(path: Path, payload: dict[str, Any]) -> None:
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)

    @staticmethod
    def _watch_url(video_id: str) -> str:
        return f"https://www.youtube.com/watch?v={video_id}"

    @classmethod
    def _prior_link(cls, record: Mapping[str, Any]) -> str | None:
        url = record.get("youtube_url")
        if isinstance(url, str) and url:
            return url
        video_id = record.get("video_id")
        if isinstance(video_id, str) and video_id:
            return cls._watch_url(video_id)
        return None

    def _locked_lease(self, operation_id: str, mutate: Callable[[dict | None, bool], bool | None]):
        """Run ``mutate(lease, corrupt)`` under an exclusive flock on a lock file.

        The flock serialises the check-and-write of the lease document on
        this host; expiry plus heartbeat (not the flock) is what allows a
        dead holder's lease to be taken over later. ``corrupt`` is True when
        the lease file exists but cannot be read: callers must fail closed.
        """
        lock_path = self._leases_dir() / f"{self._safe(operation_id)}.lock"
        with open(lock_path, "a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                lease_path = self._leases_dir() / f"{self._safe(operation_id)}.json"
                lease: dict | None = None
                corrupt = False
                if lease_path.exists():
                    try:
                        loaded: Any = json.loads(lease_path.read_text(encoding="utf-8"))
                    except (ValueError, OSError):
                        loaded = None
                        corrupt = True
                    if isinstance(loaded, dict):
                        lease = loaded
                return mutate(lease, corrupt)
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)

    def _boot_id(self) -> str | None:
        """Boot identity, so a monotonic expiry cannot survive a reboot."""
        if not self._boot_read:
            self._boot_read = True
            try:
                self._boot = (
                    Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
                )
            except OSError:
                self._boot = None
        return self._boot

    @staticmethod
    def _mono_holds(lease: Mapping[str, Any], now_mono: float, boot: str | None) -> bool:
        expires = lease.get("expires_at_mono")
        if boot is None or not isinstance(expires, (int, float)):
            return False
        return lease.get("boot") == boot and now_mono < float(expires)

    @staticmethod
    def _entry_holds(
        entry: tuple[str, float, float, str | None],
        now_wall: float,
        now_mono: float,
        boot: str | None,
    ) -> bool:
        _, wall_expires, mono_expires, entry_boot = entry
        return now_wall < wall_expires or (
            boot is not None and entry_boot == boot and now_mono < mono_expires
        )

    def _write_lease(
        self,
        operation_id: str,
        holder: str,
        ttl_s: float,
        now_wall: float,
        now_mono: float,
        boot: str | None,
    ) -> None:
        path = self._leases_dir() / f"{self._safe(operation_id)}.json"
        payload = {
            "holder": holder,
            "acquired_at": now_wall,
            "expires_at": now_wall + ttl_s,
            "expires_at_mono": now_mono + ttl_s,
            "boot": boot,
        }
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)

    def acquire_lease(
        self, operation_id: str, holder: str, ttl_s: float = DEFAULT_LEASE_TTL_S
    ) -> bool:
        """Take the exclusive lease for one operation; False if held by another.

        Takes over when the lease is expired (wall **and** monotonic), the
        holder process is gone, or the lease file is gone but this store
        instance still knows it holds the operation. A corrupt lease file
        fails closed: without a readable holder there is no safe takeover.
        """
        now_wall = time.time()
        now_mono = time.monotonic()
        boot = self._boot_id()

        def mutate(lease: dict | None, corrupt: bool) -> bool:
            entry = self._held_leases.get(operation_id)
            if entry is not None and entry[0] != holder:
                # This store instance holds the operation for a different
                # holder in this process; that knowledge outranks a deleted
                # or stale lease file.
                if self._entry_holds(entry, now_wall, now_mono, boot):
                    return False
            if corrupt:
                return False
            if lease is not None and lease.get("holder") != holder:
                file_holds = now_wall < float(lease.get("expires_at", 0)) or self._mono_holds(
                    lease, now_mono, boot
                )
                if file_holds and _pid_alive(str(lease.get("holder", ""))):
                    return False
            self._write_lease(operation_id, holder, ttl_s, now_wall, now_mono, boot)
            self._held_leases[operation_id] = (holder, now_wall + ttl_s, now_mono + ttl_s, boot)
            return True

        result = self._locked_lease(operation_id, mutate)
        return bool(result)

    def renew_lease(
        self, operation_id: str, holder: str, ttl_s: float = DEFAULT_LEASE_TTL_S
    ) -> bool:
        """Heartbeat: extend the lease, only while this holder still holds it.

        An expired lease cannot be renewed (it may already be taken over):
        renewal fails instead of extending it, which is how a holder that was
        paused past its expiry learns it lost the lease.
        """
        now_wall = time.time()
        now_mono = time.monotonic()
        boot = self._boot_id()

        def mutate(lease: dict | None, corrupt: bool) -> bool:
            if corrupt or lease is None or lease.get("holder") != holder:
                self._held_leases.pop(operation_id, None)
                return False
            holds = now_wall < float(lease.get("expires_at", 0)) or self._mono_holds(
                lease, now_mono, boot
            )
            if not holds:
                self._held_leases.pop(operation_id, None)
                return False
            self._write_lease(operation_id, holder, ttl_s, now_wall, now_mono, boot)
            self._held_leases[operation_id] = (holder, now_wall + ttl_s, now_mono + ttl_s, boot)
            return True

        result = self._locked_lease(operation_id, mutate)
        return bool(result)

    def release_lease(self, operation_id: str, holder: str) -> None:
        """Give up the lease; only the current holder may release it."""

        def mutate(lease: dict | None, corrupt: bool) -> bool | None:
            entry = self._held_leases.get(operation_id)
            if entry is not None and entry[0] == holder:
                self._held_leases.pop(operation_id, None)
                (self._leases_dir() / f"{self._safe(operation_id)}.json").unlink(missing_ok=True)
                return None
            if lease is not None and lease.get("holder") == holder:
                (self._leases_dir() / f"{self._safe(operation_id)}.json").unlink(missing_ok=True)
            return None

        self._locked_lease(operation_id, mutate)


@dataclass
class OperationState:
    """Persisted state of one publish operation."""

    operation_id: str
    state: str = "verified"
    intent_digest: str = ""
    session_uri: str | None = None
    received_bytes: int = 0
    #: True once we have sent the chunk that ends at the last byte, even
    #: before the server confirmed it. Conservative recovery information.
    all_bytes_sent: bool = False
    #: Total render bytes, recorded when the upload starts, so resume() can
    #: confirm or continue a video-less operation even when the render file
    #: is gone (review finding 13).
    total_bytes: int | None = None
    #: Which pipeline step the state was last working on. Survives halts so
    #: the state says which step is unfinished (and resume() can re-enter it).
    pending_step: str | None = None
    video_id: str | None = None
    video: dict[str, Any] | None = None
    privacy_mismatch: bool = False
    actual_privacy: str | None = None
    error: str | None = None
    session_attempts: int = 0
    updated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        self.updated_at = datetime.now(UTC).isoformat()
        return {
            "operation_id": self.operation_id,
            "state": self.state,
            "intent_digest": self.intent_digest,
            "session_uri": self.session_uri,
            "received_bytes": self.received_bytes,
            "all_bytes_sent": self.all_bytes_sent,
            "total_bytes": self.total_bytes,
            "pending_step": self.pending_step,
            "video_id": self.video_id,
            "video": self.video,
            "privacy_mismatch": self.privacy_mismatch,
            "actual_privacy": self.actual_privacy,
            "error": self.error,
            "session_attempts": self.session_attempts,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> OperationState:
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})


#: Capabilities every store must implement for PublishOperation to accept
#: it (see the OperationStore protocol). A store missing any of these gets
#: no duplicate-upload or concurrency guard, so it is refused outright.
_REQUIRED_STORE_CAPABILITIES = ("claim", "acquire_lease", "renew_lease", "release_lease")


#: Capabilities every store must implement for PublishOperation to accept
#: it (see the OperationStore protocol). A store missing any of these gets
#: no duplicate-upload or concurrency guard, so it is refused outright.
_REQUIRED_STORE_CAPABILITIES = ("claim", "acquire_lease", "renew_lease", "release_lease")


class PublishOperation:
    """Runs (or resumes) one approved publish to completion."""

    def __init__(
        self,
        *,
        operation_id: str,
        intent: Any,
        approval: Any,
        render_path: str | Path,
        captions_path: str | Path | None,
        client: YouTubeClient,
        store: OperationStore,
        chunk_size: int = 256 * 1024,
        sleep: Callable[[float], None] = time.sleep,
        max_retries: int = 5,
        max_polls: int = 60,
        poll_interval_s: float = 5.0,
        lease_ttl_s: float = DEFAULT_LEASE_TTL_S,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.operation_id = operation_id
        self.intent = intent
        self.approval = approval
        self.render_path = Path(render_path)
        self.captions_path = Path(captions_path) if captions_path else None
        self.client = client
        self.store = store
        # A store without claim/lease capability gets no duplicate-upload or
        # concurrency guard, so it is refused outright — there is no weaker
        # fallback (no in-process ledger, no same-host flock).
        for capability in _REQUIRED_STORE_CAPABILITIES:
            if not callable(getattr(store, capability, None)):
                raise TypeError(
                    f"store {type(store).__name__!r} does not implement "
                    f"{capability}(); PublishOperation requires a store with "
                    "claim, acquire_lease, renew_lease and release_lease "
                    "(see the OperationStore protocol)"
                )
        self.chunk_size = chunk_size
        self._sleep = sleep
        self.max_retries = max_retries
        self.max_polls = max_polls
        self.poll_interval_s = poll_interval_s
        self.lease_ttl_s = lease_ttl_s
        self._now = now
        #: Wall/monotonic anchor taken at run()/resume() entry (review
        #: finding 7): the scheduled-public check compares against this
        #: anchor plus monotonic elapsed time, so a wall-clock jump cannot
        #: make an early-public video look like a scheduled one.
        self._wall_anchor: datetime | None = None
        self._mono_anchor: float | None = None
        self._lease_holder: str | None = None
        self._lease_renew: Callable[[str, str, float], bool] | None = None
        self._lease_lost = threading.Event()

    # --- lifecycle ---------------------------------------------------------

    def run(self) -> OperationState:
        self._anchor_clock()
        self._acquire_lease()
        try:
            data = self.store.load(self.operation_id)
            fresh = data is None
            if fresh:
                state = OperationState(
                    operation_id=self.operation_id, intent_digest=self.intent.digest()
                )
            else:
                state = OperationState.from_dict(data)
                self._check_binding(state)
            self._claim(fresh=fresh)
            if not fresh and state.state in TERMINAL_STATES:
                return state
            self._verify(state, fresh=fresh)
            return self._drive(state)
        finally:
            self._release_lease()

    def resume(self) -> OperationState:
        """Explicitly continue a halted (failed/needs_attention) operation.

        Continues from the last safe step, only while the approval still
        covers the intent and the saved operation is bound to it. It never
        starts a new upload when a video may exist: with no video id and
        the last byte possibly sent, the only remote action attempted is a
        read-only status query on the existing session; anything less than
        a confirmed outcome is refused. Verification runs before any saved
        state changes; a privacy-mismatched operation is only re-read, never
        continued.
        """
        self._anchor_clock()
        self._acquire_lease()
        try:
            data = self.store.load(self.operation_id)
            if data is None:
                raise PublishError(f"nothing to resume: no saved operation {self.operation_id!r}")
            state = OperationState.from_dict(data)
            if not self.approval.covers(self.intent):
                raise ApprovalStale("approval does not cover the current intent")
            self._check_binding(state)
            self._claim(fresh=False)
            if state.state == "complete":
                return state
            if state.state not in TERMINAL_STATES:
                raise PublishError(
                    f"operation {self.operation_id!r} is in state {state.state!r}; "
                    "resume() continues failed or needs_attention operations "
                    "(use run() to continue an in-progress one)"
                )
            if state.privacy_mismatch:
                # Review finding 8: after a privacy mismatch resume only
                # re-reads the privacy; it never adds captions or playlists.
                return self._reread_privacy(state)
            # Review finding 13: verify before changing anything. The saved
            # state is touched only after verification succeeds, so a resume
            # that fails verification (e.g. WrongChannel) leaves the
            # persisted terminal state intact instead of overwriting it with
            # an optimistic one.
            self._verify(state, fresh=False)
            state.error = None
            if state.video_id:
                # The video exists: re-enter the last unfinished step.
                state.state = _RESUME_ENTRY.get(state.pending_step or "upload", "uploaded")
            else:
                self._reset_for_retry_upload(state)
            self._save(state)
            return self._drive(state)
        finally:
            self._release_lease()

    def _reset_for_retry_upload(self, state: OperationState) -> None:
        """Point a video-less halted state back at the upload step.

        Raises when a video may exist and its outcome cannot be confirmed;
        never lets the caller start a second upload for the same approval.
        """
        # Review finding 13: the recorded byte total, not the render file,
        # drives this decision — a deleted render must not crash the
        # query-and-refuse path below.
        total = state.total_bytes
        if total is None:
            # State saved before total_bytes was recorded: fall back to the
            # file; with neither, the outcome cannot be confirmed.
            try:
                total = self.render_path.stat().st_size
            except OSError as exc:
                raise PublishError(
                    "cannot resume: the render file is gone and no byte total "
                    "was recorded; check the channel manually"
                ) from exc
        if not (state.all_bytes_sent or state.received_bytes >= total):
            # No completed video can exist from these bytes. Repeated session
            # expiry must stay recoverable (review finding 13): resume() is
            # an explicit owner action, so it gets a fresh session budget and
            # drops the (expired) session anchor instead of halting again.
            state.session_attempts = 0
            state.session_uri = None
            state.state = "uploading"
            return
        # A video may exist: confirm or refuse, never re-upload blindly.
        if not state.session_uri:
            raise PublishError(
                "cannot resume: a video may exist and there is no session left "
                "to confirm the outcome; check the channel manually"
            )
        try:
            status = self.client.query_upload_status(state.session_uri, total)
        except (YouTubeAPIError, httpx.TransportError) as exc:
            raise PublishError(
                f"cannot resume: a video may exist but the outcome is unconfirmed "
                f"({type(exc).__name__}); check the channel manually"
            ) from exc
        if status.completed:
            self._adopt_video(state, status.video)
            if state.state not in TERMINAL_STATES:
                # The video exists now; continue from the last unfinished
                # step (unless a privacy check already halted the operation).
                state.state = _RESUME_ENTRY.get(state.pending_step or "processing", "processing")
            return
        # The server confirmed fewer bytes than the total: no video can
        # exist, so continuing the (re-)upload is safe.
        state.state = "uploading"

    def _drive(self, state: OperationState) -> OperationState:
        """Run the persisted state machine until a terminal state."""
        while state.state not in TERMINAL_STATES:
            step = state.state
            if step in ("verified", "session_created", "uploading"):
                self._upload(state)
            elif step in ("uploaded", "processing"):
                self._wait_processing(state)
                if state.state == "processing":
                    self._captions(state)
                if state.state == "captions_done":
                    self._playlists(state)
                if state.state == "playlists_done":
                    self._complete(state)
            elif step == "captions_done":
                self._playlists(state)
                if state.state == "playlists_done":
                    self._complete(state)
            elif step == "playlists_done":
                self._complete(state)
            else:
                self._halt(state, "failed", f"unknown state {step!r}")
                break
        return state

    def _save(self, state: OperationState) -> None:
        # Re-verify the lease synchronously before every write: a holder
        # paused past its expiry must not clobber the new holder's state.
        self._check_lease()
        self.store.save(self.operation_id, state.to_dict())

    def _claim(self, *, fresh: bool) -> None:
        """One approval is one upload.

        The store's claim is the durable and only guard (a store without it
        was refused at construction): a unique claim per intent digest and
        per (channel, render). A claim held by a different operation passes
        to this one only when the store can prove the old operation failed
        in a final state without ever opening a session or sending a byte;
        otherwise the store raises :class:`ClaimConflict`.
        """
        self.store.claim(
            self.intent.digest(),
            self.operation_id,
            fresh=fresh,
            channel_id=self.intent.channel_id,
            render_sha256=self.intent.render_sha256,
            allow_duplicate_render=self.intent.allow_duplicate_render,
        )

    def _record_video_claim(self, video_id: str | None, *, completed: bool = False) -> None:
        """Record the produced video in the claim, so a lost operation state
        cannot be re-uploaded as if nothing existed."""
        if not video_id:
            return
        self.store.claim(
            self.intent.digest(),
            self.operation_id,
            fresh=False,
            video_id=video_id,
            completed=completed,
            channel_id=self.intent.channel_id,
            render_sha256=self.intent.render_sha256,
            allow_duplicate_render=self.intent.allow_duplicate_render,
        )

    def _acquire_lease(self) -> None:
        """Take the store's exclusive lease; renewals are synchronous.

        The store is required to implement the lease (the constructor
        refused anything else). There is deliberately no background
        heartbeat thread: renewal happens inside :meth:`_check_lease`, which
        the client calls before every request and every save. A holder that
        is paused (or stopped) therefore stops renewing, its lease expires
        on schedule and another runner can take over — and on waking it
        fails its next lease check before sending anything.
        """
        holder = f"{os.getpid()}:{threading.get_ident()}:{uuid.uuid4().hex[:8]}"
        if not self.store.acquire_lease(self.operation_id, holder, self.lease_ttl_s):
            raise OperationBusy(
                f"operation {self.operation_id!r} is already being worked on by another runner"
            )
        self._lease_holder = holder
        self._lease_renew = self.store.renew_lease
        set_guard = getattr(self.client, "set_lease_guard", None)
        if callable(set_guard):
            set_guard(self._check_lease)

    def _release_lease(self) -> None:
        holder, self._lease_holder = self._lease_holder, None
        self._lease_renew = None
        if holder is not None:
            self.store.release_lease(self.operation_id, holder)

    def _check_lease(self) -> None:
        """Verify synchronously that this runner still holds the lease.

        Called by the client before every request it sends (the lease guard)
        and inside every :meth:`_save`, so a holder paused past its expiry
        can send nothing and write nothing after the lease was taken over.
        """
        if self._lease_lost.is_set():
            raise OperationBusy(
                "lease on this operation was lost or taken over mid-run; "
                "stopping to avoid racing the new holder"
            )
        holder = self._lease_holder
        renew = self._lease_renew
        if holder is not None and renew is not None:
            if not renew(self.operation_id, holder, self.lease_ttl_s):
                self._lease_lost.set()
                raise OperationBusy(
                    f"lease on operation {self.operation_id!r} expired or was "
                    "taken over; stopping to avoid racing the new holder"
                )

    def _anchor_clock(self) -> None:
        """Anchor the scheduled-public check at this moment (finding 7)."""
        self._wall_anchor = self._now()
        self._mono_anchor = time.monotonic()

    def _effective_now(self) -> datetime:
        """Wall time as it really advanced: anchor + monotonic elapsed.

        A jump of the wall clock (injected or local) does not move this;
        only real elapsed time does, so a forward jump cannot make an
        early-public video look like a scheduled one.
        """
        if self._wall_anchor is None or self._mono_anchor is None:
            return self._now()
        return self._wall_anchor + timedelta(seconds=time.monotonic() - self._mono_anchor)

    def _schedule_problem(self) -> str | None:
        """Plain-words reason the approved schedule is no longer in the
        future, or None. Review finding 7 re-checks this right before a
        session starts and right before the last chunk."""
        if self.intent.publish_at is None:
            return None
        try:
            assert_publish_at_future(self.intent.publish_at, self._now())
        except ValueError as exc:
            return str(exc)
        return None

    def _bytes_sent_proven(self, state: OperationState) -> bool:
        """True when the saved state proves the approved bytes were all sent.

        Review finding 13: once that is so the upload's outcome is confirmed
        by the session (or refused), so the local render file is no longer
        needed and a deleted render must not crash the resume query path.
        """
        if state.all_bytes_sent:
            return True
        return state.total_bytes is not None and state.received_bytes >= state.total_bytes

    def _check_binding(self, state: OperationState) -> None:
        """Refuse to continue a saved operation bound to a different intent.

        A saved operation is bound to its intent digest: any intent whose
        digest differs is refused here, before any request is made. A state
        with no digest recorded is refused too, never adopted: every state
        this code saves carries the digest, so a digest-less state is
        hand-written or corrupt and must not inherit an intent.
        """
        digest = self.intent.digest()
        if not state.intent_digest:
            raise IntentMismatch(
                f"saved operation {self.operation_id!r} has no intent digest; "
                "refusing to continue it with any intent"
            )
        if state.intent_digest != digest:
            raise IntentMismatch(
                f"operation {self.operation_id!r} is bound to intent digest "
                f"{state.intent_digest[:12]}…; refusing to continue it with another intent"
            )

    def _halt(self, state: OperationState, outcome: str, error: str) -> OperationState:
        state.state = outcome
        state.error = error
        self._save(state)
        return state

    def _give_up(self, state: OperationState, error: str) -> OperationState:
        """Halt a give-up path, classified by whether a video may exist.

        Once the last byte may have been sent, every way of giving up
        (retries used up, auth error, unexpected status) is
        ``needs_attention``, never ``failed``: the video may exist, and
        "failed" would invite a second upload. With nothing sent, the
        outcome is ``failed``.
        """
        if state.all_bytes_sent:
            return self._halt(state, "needs_attention", error)
        return self._halt(state, "failed", error)

    def _verify(self, state: OperationState, *, fresh: bool) -> None:
        """Re-check approval and re-hash the actual files. Nothing is sent.

        Once the video id is known the upload is finished: the remaining
        caption and playlist steps do not depend on the local render file or
        on the schedule still being in the future, so a deleted render or a
        passed publish_at cannot fail them.
        """
        if not self.approval.covers(self.intent):
            self._halt(state, "failed", "approval does not cover the current intent")
            raise ApprovalStale("approval does not cover the current intent")
        if state.video_id is None:
            if self.render_path.exists():
                render_actual = hash_file(self.render_path)
                if render_actual != self.intent.render_sha256:
                    self._halt(state, "failed", "render bytes changed after approval")
                    raise ApprovalStale("render bytes changed after approval")
            elif not self._bytes_sent_proven(state):
                # Review finding 13: the render is gone and nothing was sent;
                # it can never be verified or uploaded again.
                self._halt(state, "failed", "render file is missing")
                raise PublishError("render file is missing; cannot verify or upload")
        if self.intent.has_captions:
            if self.captions_path is None:
                self._halt(state, "failed", "intent has captions but no caption file given")
                raise ApprovalStale("intent has captions but no caption file given")
            captions_actual = hash_file(self.captions_path)
            if captions_actual != self.intent.captions_sha256:
                self._halt(state, "failed", "caption bytes changed after approval")
                raise ApprovalStale("caption bytes changed after approval")
        try:
            validate_intent(self.intent)
            if state.video_id is None:
                assert_publish_at_future(self.intent.publish_at, self._now())
        except ValueError as exc:
            self._halt(state, "failed", str(exc))
            raise
        if not self._check_channel(state):
            return
        state.intent_digest = self.intent.digest()
        if fresh:
            state.state = "verified"
            self._save(state)

    def _check_channel(self, state: OperationState) -> bool:
        """Read the channel the token belongs to; refuse if it is not approved.

        channels.list (mine=true) is read-only and happens before any upload
        session exists, so a wrong channel sends no media. Transient failures
        are retried like every other call; a non-retriable API failure halts
        the operation as ``failed`` (surfaced, like the other fault paths)
        instead of raising; a confirmed different channel raises
        :class:`WrongChannel`.
        """
        attempts = 0
        while True:
            try:
                items = self.client.channels_list(mine=True)
            except YouTubeAPIError as exc:
                if exc.retriable and attempts < self.max_retries:
                    attempts += 1
                    self._backoff(attempts)
                    continue
                self._halt(state, "failed", f"channel check failed: {exc.reason}")
                return False
            except httpx.TransportError:
                if attempts < self.max_retries:
                    attempts += 1
                    self._backoff(attempts)
                    continue
                self._halt(state, "failed", "channel check failed: network error")
                return False
            break
        actual = next(
            (item.get("id") for item in items if isinstance(item, dict) and item.get("id")),
            None,
        )
        if actual != self.intent.channel_id:
            raise WrongChannel(
                f"token belongs to channel {actual!r}, not the approved "
                f"{self.intent.channel_id!r}; refusing to upload"
            )
        return True

    # --- upload ------------------------------------------------------------

    def _upload(self, state: OperationState) -> None:
        try:
            render_file = open(self.render_path, "rb")
        except OSError as exc:
            self._halt(state, "failed", f"render file cannot be opened: {exc}")
            return
        try:
            render_file.seek(0, os.SEEK_END)
            total = render_file.tell()
            if total == 0:
                self._halt(state, "failed", "render file is empty")
                return
            # Review finding 13: record the byte total so a later resume can
            # confirm or continue even when the render file is gone.
            state.total_bytes = total
            self._save(state)
            # Hash from the very handle the bytes are sent from, streaming in
            # chunks, so a file swapped after the approval check cannot be
            # uploaded and a large render is never read into memory.
            self._rehash_matches(state, render_file, self.intent.render_sha256, "render")
            self._upload_loop(state, render_file, total)
        finally:
            render_file.close()

    def _rehash_matches(
        self, state: OperationState, handle: BinaryIO, expected: str | None, label: str
    ) -> None:
        """Hash an open handle's current bytes; refuse on any mismatch.

        The upload and caption steps call this on the same handle they send
        from, so the bytes transmitted are exactly the approved bytes.
        """
        handle.seek(0)
        digest = hashlib.sha256()
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
        if expected is not None and digest.hexdigest() != expected:
            self._halt(state, "failed", f"{label} bytes changed after approval")
            raise ApprovalStale(f"{label} bytes changed after approval")

    def _upload_loop(self, state: OperationState, render_file: BinaryIO, total: int) -> None:
        state.pending_step = "upload"
        attempts = 0
        # Progress counting: a successful status query must not reset the
        # give-up counter, or chunk uploads that keep failing while status
        # queries work would loop forever. ``stalled`` counts consecutive
        # rounds where a send was attempted and no new byte was confirmed.
        stalled = 0
        last_confirmed = state.received_bytes
        retrying = False
        while state.video_id is None and state.state not in TERMINAL_STATES:
            if state.session_uri is None:
                if state.session_attempts >= MAX_SESSION_ATTEMPTS:
                    self._halt(
                        state,
                        "needs_attention",
                        "upload sessions expired repeatedly; refusing to upload again",
                    )
                    return
                # Review finding 7: re-check the schedule right before a
                # session starts. A pause, a retry or a clock jump can push
                # now past publish_at; sending a past publishAt would publish
                # the video immediately (§4), so stop with a plain message
                # and send nothing.
                problem = self._schedule_problem()
                if problem:
                    self._halt(state, "failed", problem)
                    return
                try:
                    session_uri = self.client.create_upload_session(
                        self.intent.video_resource(), total, "video/mp4", "snippet,status"
                    )
                except YouTubeAPIError as exc:
                    if exc.retriable and attempts < self.max_retries:
                        attempts += 1
                        self._backoff(attempts)
                        continue
                    self._halt(state, "failed", f"session start failed: {exc.reason}")
                    return
                except httpx.TransportError:
                    if attempts < self.max_retries:
                        attempts += 1
                        self._backoff(attempts)
                        continue
                    self._halt(state, "failed", "session start failed: network error")
                    return
                state.session_attempts += 1
                state.session_uri = session_uri
                state.received_bytes = 0
                state.all_bytes_sent = False
                last_confirmed = 0
                retrying = False
                state.state = "session_created"
                self._save(state)
            try:
                status = self.client.query_upload_status(state.session_uri, total)
            except YouTubeAPIError as exc:
                if exc.reason == "notFound":
                    # Session gone. Recoverable only when we know the server
                    # cannot have completed the upload.
                    if state.all_bytes_sent or state.received_bytes >= total:
                        self._halt(
                            state,
                            "needs_attention",
                            "session expired after all bytes were sent; final result unknown",
                        )
                        return
                    state.session_uri = None
                    continue
                if exc.retriable and attempts < self.max_retries:
                    attempts += 1
                    self._backoff(attempts)
                    continue
                self._give_up(state, f"status query failed: {exc.reason}")
                return
            except httpx.TransportError:
                if attempts < self.max_retries:
                    attempts += 1
                    self._backoff(attempts)
                    continue
                self._give_up(state, "status query failed: network error")
                return
            attempts = 0
            if status.completed:
                self._adopt_video(state, status.video)
                return
            confirmed = status.received_bytes or 0
            if retrying:
                if confirmed > last_confirmed:
                    stalled = 0
                else:
                    stalled += 1
                    if stalled > self.max_retries:
                        # Give up counts attempts without progress; the
                        # outcome is classified by _give_up (needs_attention
                        # when the last byte may have been sent).
                        self._give_up(state, "upload kept failing; giving up")
                        return
            retrying = False
            last_confirmed = confirmed
            state.received_bytes = confirmed
            self._save(state)
            action = self._send_chunks(state, render_file, total)
            if action == "done":
                return
            if action == "retry":
                retrying = True
                self._backoff(stalled + 1)
                # "restart" falls through to the top of the loop, which
                # re-anchors with a fresh status query or a new session.

    def _send_chunks(self, state: OperationState, handle: BinaryIO, total: int) -> str:
        """Send remaining chunks from the open handle. 'done'/'restart'/'retry'."""
        while state.received_bytes < total:
            start = state.received_bytes
            end = min(start + self.chunk_size, total) - 1
            handle.seek(start)
            chunk = handle.read(end - start + 1)
            state.state = "uploading"
            # Save *before* the remote effect: if the crash lands mid-PUT the
            # persisted flag tells recovery whether the result is ambiguous.
            state.all_bytes_sent = end == total - 1
            self._save(state)
            # Review finding 7: re-check the schedule before the last chunk.
            # Once publish_at has passed, completing the upload would publish
            # it immediately; stop with a plain message and send nothing more.
            if end == total - 1:
                problem = self._schedule_problem()
                if problem:
                    self._give_up(state, problem)
                    return "done"
            try:
                assert state.session_uri is not None
                status = self.client.put_chunk(state.session_uri, chunk, start, total)
            except YouTubeAPIError as exc:
                if exc.reason == "notFound":
                    if state.all_bytes_sent:
                        self._halt(
                            state,
                            "needs_attention",
                            "session expired after all bytes were sent; final result unknown",
                        )
                        return "done"
                    state.session_uri = None
                    return "restart"
                if exc.retriable:
                    return "retry"
                if exc.status_code == 400 and self._server_moved_on(state, start, total):
                    return "restart"
                self._give_up(state, f"chunk upload failed: {exc.reason}")
                return "done"
            except httpx.TransportError:
                # Connection lost mid-body or before the response: re-anchor
                # with a status query, never assume what the server received.
                return "retry"
            if status.completed:
                self._adopt_video(state, status.video)
                return "done"
            # 308: trust the Range header exclusively for the resume position.
            # Review finding 9: the server answer must make progress grow —
            # a Range that confirms nothing beyond this chunk's start (or
            # nothing at all) re-anchors with a status query instead of
            # spinning; the stalled counter in _upload_loop bounds the rounds.
            confirmed = status.received_bytes
            if confirmed is None or confirmed <= start:
                return "retry"
            state.received_bytes = confirmed
            self._save(state)
        return "done"

    def _server_moved_on(self, state: OperationState, start: int, total: int) -> bool:
        """True when the server's position is no longer where the refused chunk began.

        After a restart, the last chunk of the stopped process may still reach
        the server after our status query. Our next chunk then overlaps and is
        refused. That is not a fault of the upload: the caller re-anchors. With
        an unchanged position the refusal is final.
        """
        if state.session_uri is None:
            return False
        try:
            status = self.client.query_upload_status(state.session_uri, total)
        except (YouTubeAPIError, httpx.TransportError):
            return False
        return status.completed or (status.received_bytes or 0) > start

    def _adopt_video(self, state: OperationState, video: dict[str, Any] | None) -> None:
        video_id = video.get("id") if isinstance(video, dict) else None
        if not video_id:
            self._give_up(state, "upload completed without a video id")
            return
        state.video_id = video_id
        state.video = video
        # The video exists: record it in the claim right away, so a lost
        # operation state cannot be re-uploaded as if nothing existed.
        self._record_video_claim(video_id)
        # Check privacy as soon as the video id is known (review item 7).
        problem = self._privacy_problem(video)
        if problem:
            state.actual_privacy = self._actual_privacy_of(video)
            state.privacy_mismatch = True
            self._halt(state, "needs_attention", problem)
            return
        state.state = "uploaded"
        self._save(state)

    def _backoff(self, attempt: int) -> None:
        self._sleep(min(0.5 * (2 ** min(attempt - 1, 4)), 4.0))

    def _list_items(self, call: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]]:
        """Run a list call with the same retry handling as every other call:
        retriable API errors and transport errors back off up to max_retries;
        anything else (and exhaustion) is raised for the caller to classify."""
        attempts = 0
        while True:
            try:
                return call()
            except YouTubeAPIError as exc:
                if exc.retriable and attempts < self.max_retries:
                    attempts += 1
                    self._backoff(attempts)
                    continue
                raise
            except httpx.TransportError:
                if attempts < self.max_retries:
                    attempts += 1
                    self._backoff(attempts)
                    continue
                raise

    # --- processing --------------------------------------------------------

    def _wait_processing(self, state: OperationState) -> None:
        state.pending_step = "processing"
        if state.state == "uploaded":
            state.state = "processing"
            self._save(state)
        for attempt in range(1, self.max_polls + 1):
            try:
                assert state.video_id is not None
                items = self.client.videos_list("id,status,processingDetails", id=state.video_id)
            except YouTubeAPIError as exc:
                if exc.retriable and attempt <= self.max_retries:
                    self._backoff(attempt)
                    continue
                self._halt(state, "failed", f"status poll failed: {exc.reason}")
                return
            except httpx.TransportError:
                if attempt <= self.max_retries:
                    self._backoff(attempt)
                    continue
                self._halt(state, "failed", "status poll failed: network error")
                return
            video = items[0] if items else {}
            status = video.get("status", {}) if isinstance(video, dict) else {}
            processing = video.get("processingDetails", {}) if isinstance(video, dict) else {}
            upload_status = status.get("uploadStatus")
            processing_status = processing.get("processingStatus")
            if upload_status in ("failed", "rejected"):
                reason = status.get("failureReason") or status.get("rejectionReason") or "unknown"
                self._halt(state, "failed", f"upload {upload_status}: {reason}")
                return
            if processing_status in ("failed", "terminated"):
                reason = processing.get("processingFailureReason") or "unknown"
                self._halt(state, "failed", f"processing {processing_status}: {reason}")
                return
            if upload_status == "processed" and processing_status in (None, "succeeded"):
                return  # stays "processing"; the captions step follows
            if upload_status not in ("uploaded", "processed"):
                self._halt(state, "failed", f"unexpected uploadStatus {upload_status!r}")
                return
            self._sleep(self.poll_interval_s)
        self._halt(state, "needs_attention", "processing did not complete within the poll budget")

    # --- captions ----------------------------------------------------------

    def _captions(self, state: OperationState) -> None:
        state.pending_step = "captions"
        if not self.intent.has_captions:
            state.state = "captions_done"
            self._save(state)
            return
        assert self.captions_path is not None  # verified at start
        try:
            captions_file = open(self.captions_path, "rb")
        except OSError as exc:
            self._halt(state, "failed", f"caption file cannot be opened: {exc}")
            return
        with captions_file:
            # Hash and send from one handle, like the render (review item 6).
            self._rehash_matches(state, captions_file, self.intent.captions_sha256, "caption")
            captions_file.seek(0)
            media = captions_file.read()
        metadata = {
            "snippet": {
                "videoId": state.video_id,
                "language": self.intent.language,
                "name": "studio-captions",
            }
        }
        for attempt in range(1, self.max_retries + 2):
            try:
                self.client.captions_insert(metadata, media)
                break
            except YouTubeAPIError as exc:
                if exc.status_code == 409 and exc.reason == "captionExists":
                    # "Already done" only after the membership check.
                    try:
                        exists = self._caption_track_exists(state.video_id)
                    except YouTubeAPIError as list_exc:
                        self._halt(
                            state, "failed", f"caption membership check failed: {list_exc.reason}"
                        )
                        return
                    except httpx.TransportError:
                        self._halt(
                            state, "failed", "caption membership check failed: network error"
                        )
                        return
                    if exists:
                        state.state = "captions_done"
                        self._save(state)
                        return
                    self._halt(state, "failed", "caption 409 captionExists but no matching track")
                    return
                if exc.retriable and attempt <= self.max_retries:
                    self._backoff(attempt)
                    continue
                self._halt(state, "failed", f"caption insert failed: {exc.reason}")
                return
            except httpx.TransportError:
                # Response lost: a retry hits 409 captionExists and the
                # membership check decides, so no duplicate track.
                if attempt <= self.max_retries:
                    self._backoff(attempt)
                    continue
                self._halt(state, "failed", "caption insert failed: network error")
                return
        state.state = "captions_done"
        self._save(state)

    def _caption_track_exists(self, video_id: str | None) -> bool:
        assert video_id is not None
        for track in self.client.captions_list(video_id):
            snippet = track.get("snippet", {}) if isinstance(track, dict) else {}
            if (
                snippet.get("language") == self.intent.language
                and snippet.get("name") == "studio-captions"
            ):
                return True
        return False

    # --- playlists ---------------------------------------------------------

    def _playlists(self, state: OperationState) -> None:
        state.pending_step = "playlists"
        for playlist_id in self.intent.playlist_ids:
            try:
                member = self._playlist_member(state.video_id, playlist_id)
            except YouTubeAPIError as exc:
                self._halt(state, "failed", f"playlist membership check failed: {exc.reason}")
                return
            except httpx.TransportError:
                self._halt(state, "failed", "playlist membership check failed: network error")
                return
            if member:
                continue
            if not self._insert_playlist(state, playlist_id):
                return
        state.state = "playlists_done"
        self._save(state)

    def _insert_playlist(self, state: OperationState, playlist_id: str) -> bool:
        assert state.video_id is not None
        for attempt in range(1, self.max_retries + 2):
            try:
                self.client.playlist_items_insert(playlist_id, state.video_id)
                return True
            except YouTubeAPIError as exc:
                if exc.status_code == 409 and exc.reason == "videoAlreadyInPlaylist":
                    # Deterministic 409: retry after a lost response is safe.
                    try:
                        exists = self._playlist_member(state.video_id, playlist_id)
                    except YouTubeAPIError as list_exc:
                        self._halt(
                            state,
                            "failed",
                            f"playlist membership check failed: {list_exc.reason}",
                        )
                        return False
                    except httpx.TransportError:
                        self._halt(
                            state, "failed", "playlist membership check failed: network error"
                        )
                        return False
                    if exists:
                        return True
                    self._halt(
                        state,
                        "failed",
                        f"playlist 409 for {playlist_id} but video is not a member",
                    )
                    return False
                if exc.retriable and attempt <= self.max_retries:
                    self._backoff(attempt)
                    continue
                self._halt(state, "failed", f"playlist insert failed: {exc.reason}")
                return False
            except httpx.TransportError:
                if attempt <= self.max_retries:
                    self._backoff(attempt)
                    continue
                self._halt(state, "failed", "playlist insert failed: network error")
                return False
        self._halt(state, "failed", "playlist insert exhausted retries")
        return False

    def _playlist_member(self, video_id: str | None, playlist_id: str) -> bool:
        # videoId filter server-side; every page is read, so membership
        # beyond the first page is found too.
        for item in self.client.playlist_items_list(playlist_id, video_id):
            snippet = item.get("snippet", {}) if isinstance(item, dict) else {}
            resource = snippet.get("resourceId", {}) if isinstance(snippet, dict) else {}
            if isinstance(resource, dict) and resource.get("videoId") == video_id:
                return True
        return False

    # --- completion --------------------------------------------------------

    def _complete(self, state: OperationState) -> None:
        state.pending_step = "complete"
        video_id = state.video_id
        assert video_id is not None
        try:
            items = self._list_items(lambda: self.client.videos_list("id,status", id=video_id))
        except YouTubeAPIError as exc:
            self._halt(state, "failed", f"final status check failed: {exc.reason}")
            return
        except httpx.TransportError:
            self._halt(state, "failed", "final status check failed: network error")
            return
        video = items[0] if items and isinstance(items[0], dict) else {}
        actual = self._actual_privacy_of(video)
        state.actual_privacy = actual
        # Compare the privacy/publishAt YouTube returns with the approved
        # ones again at the end; missing or different is needs_attention
        # with both values in the message, never a silent "complete".
        problem = self._privacy_problem(video)
        if problem:
            state.privacy_mismatch = True
            self._halt(state, "needs_attention", problem)
            return
        state.privacy_mismatch = False
        state.state = "complete"
        self._record_video_claim(state.video_id, completed=True)
        self._save(state)

    @staticmethod
    def _actual_privacy_of(video: dict[str, Any] | None) -> str | None:
        status = video.get("status") if isinstance(video, dict) else None
        if isinstance(status, dict):
            value = status.get("privacyStatus")
            return value if isinstance(value, str) else None
        return None

    def _privacy_problem(self, video: dict[str, Any] | None) -> str | None:
        """Deviation of the video's privacy/publishAt from the intent, or None.

        A scheduled video that has gone public at or after its approved time
        is not a mismatch (YouTube publishes it on schedule).
        """
        approved = self.intent.privacy
        actual = self._actual_privacy_of(video)
        if actual is None:
            return f"privacy missing: approved {approved!r}, actual <missing>"
        if actual != approved and not self._scheduled_public_ok(actual):
            return f"privacy mismatch: approved {approved!r}, actual {actual!r}"
        if self.intent.publish_at is not None:
            expected = self.intent.publish_at.isoformat()
            status = video.get("status") if isinstance(video, dict) else None
            actual_at = status.get("publishAt") if isinstance(status, dict) else None
            if actual_at != expected:
                return f"publishAt mismatch: approved {expected!r}, actual {actual_at!r}"
        return None

    def _scheduled_public_ok(self, actual: str) -> bool:
        # Review finding 7: compare against the anchored monotonic clock, so
        # a forward wall-clock jump cannot make an early-public video look
        # like a scheduled one.
        return (
            self.intent.publish_at is not None
            and actual == "public"
            and self._effective_now() >= self.intent.publish_at
        )

    def _reread_privacy(self, state: OperationState) -> OperationState:
        """Re-read the video's privacy; keep the mismatch halt in place.

        Review finding 8: the only remote action of a resume over a
        privacy-mismatched video. A fresh videos.list updates the saved
        observation so the operator sees the current privacy, then the
        operation stays in needs_attention: captions and playlists are never
        added to a video whose privacy deviated from the approved intent,
        and clearing that deviation is an explicit owner decision, not
        something resume() assumes.
        """
        error = state.error or "privacy mismatch; refusing to continue"
        assert state.video_id is not None
        try:
            items = self.client.videos_list("id,status", id=state.video_id)
        except (YouTubeAPIError, httpx.TransportError) as exc:
            error = f"{error}; privacy re-read failed ({type(exc).__name__})"
        else:
            video = items[0] if items and isinstance(items[0], dict) else {}
            if video:
                state.video = video
                actual = self._actual_privacy_of(video)
                state.actual_privacy = actual
                problem = self._privacy_problem(video)
                error = problem or (
                    f"{error}; a fresh read now reports {actual!r}, but the "
                    "recorded privacy mismatch is not cleared by resume()"
                )
        state.privacy_mismatch = True
        self._halt(state, "needs_attention", error)
        return state
