"""Immutable publish intent and owner approval (docs/adr/0009).

The intent captures every decision the owner approved for one publish: the
exact rendered bytes, captions, metadata, visibility, schedule and playlist
choices. ``PublishIntent.digest()`` covers *every* field via canonical JSON,
so any changed field or byte changes the digest and invalidates an
:class:`Approval` issued for an earlier version.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

#: Privacy values accepted by videos.insert/update. ``privacy`` has no default
#: on PublishIntent because YouTube makes a video public when it is omitted
#: from an insert (research doc section 5).
PRIVACY_STATUSES: tuple[str, ...] = ("public", "unlisted", "private")


def _canonical(value: Any) -> Any:
    """Recursively normalize to JSON-compatible, order-stable structures."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _canonical(value[key]) for key in sorted(value)}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    return value


def canonical_json(payload: Any) -> bytes:
    """Deterministic UTF-8 JSON bytes: sorted keys, compact separators."""
    return json.dumps(
        _canonical(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hash_file(path: str | Path, *, chunk_size: int = 1024 * 1024) -> str:
    """SHA-256 of a file's exact bytes, read in chunks."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class PublishIntent:
    """Everything the owner approved for one publish, immutable."""

    revision_id: str
    render_sha256: str
    captions_sha256: str | None  # None: this intent carries no caption track
    title: str
    description: str
    tags: tuple[str, ...]
    category_id: str
    language: str
    channel_id: str
    privacy: str  # required, no default: omission makes YouTube default to public
    publish_at: datetime | None  # only valid with privacy == "private"
    playlist_ids: tuple[str, ...]
    contains_synthetic_media: bool
    #: Explicit owner override: the same render for the same channel may be
    #: uploaded again even though a claim for it already exists. Part of the
    #: digest, so an approval covers the override itself.
    allow_duplicate_render: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "tags", tuple(self.tags))
        object.__setattr__(self, "playlist_ids", tuple(self.playlist_ids))
        if self.privacy not in PRIVACY_STATUSES:
            raise ValueError(f"privacy must be one of {PRIVACY_STATUSES}, got {self.privacy!r}")
        if self.publish_at is not None and self.privacy != "private":
            raise ValueError(
                "publish_at requires privacy == 'private'; a past schedule publishes at once"
            )
        if self.publish_at is not None and self.publish_at.tzinfo is None:
            raise ValueError("publish_at must be timezone-aware")

    @property
    def has_captions(self) -> bool:
        return self.captions_sha256 is not None

    def _fields(self) -> dict[str, Any]:
        return {
            "revision_id": self.revision_id,
            "render_sha256": self.render_sha256,
            "captions_sha256": self.captions_sha256,
            "title": self.title,
            "description": self.description,
            "tags": list(self.tags),
            "category_id": self.category_id,
            "language": self.language,
            "channel_id": self.channel_id,
            "privacy": self.privacy,
            "publish_at": self.publish_at,
            "playlist_ids": list(self.playlist_ids),
            "contains_synthetic_media": self.contains_synthetic_media,
            "allow_duplicate_render": self.allow_duplicate_render,
        }

    def digest(self) -> str:
        """Digest over every field; any changed field or byte changes it."""
        return sha256_hex(canonical_json(self._fields()))

    def video_resource(self) -> dict[str, Any]:
        """The ``Video`` metadata body for a resumable session start.

        ``status.privacyStatus`` is always included: YouTube makes a video
        public when it is omitted from an insert. ``publish_at`` travels with
        it only when set (and the constructor forces privacy == "private").
        """
        status: dict[str, Any] = {
            "privacyStatus": self.privacy,
            "containsSyntheticMedia": self.contains_synthetic_media,
        }
        if self.publish_at is not None:
            status["publishAt"] = self.publish_at.isoformat()
        snippet = {
            "title": self.title,
            "description": self.description,
            "tags": list(self.tags),
            "categoryId": self.category_id,
            "defaultLanguage": self.language,
        }
        return {"snippet": snippet, "status": status}


@dataclass(frozen=True, slots=True)
class Approval:
    """Owner approval bound to one exact intent digest."""

    intent_digest: str
    approved_at: datetime

    def covers(self, intent: PublishIntent) -> bool:
        return self.intent_digest == intent.digest()
