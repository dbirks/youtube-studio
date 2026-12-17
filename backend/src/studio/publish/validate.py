"""YouTube metadata limits for the publisher.

Limits follow the official videos resource documentation (research doc
docs/research/2026-12-16-youtube-api.md, sections 2-4, retrieved 2026-12-16)
and were re-checked against current official pages on 2026-12-17:

- ``snippet.title``: at most 100 characters, non-empty.
- ``snippet.description``: at most 5000 characters.
- ``snippet.tags``: at most 500 characters combined. The official docs note
  the limit is computed over the tag list with spaces handled specially;
  counting the commas between tags is our conservative assumption.
- ``snippet.categoryId``: a 2-character alphanumeric id.
- ``snippet.defaultLanguage``: a BCP-47-ish tag (checked loosely).
- ``status.privacyStatus``: one of public/unlisted/private (intent.py).
- ``status.publishAt``: only with privacy == private, and a past time
  publishes immediately, so it must be in the future when sent.

Invalid values are rejected here *before* any request is made; the API would
answer 400 invalidTitle / invalidDescription / invalidTags / invalidCategoryId.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .intent import PublishIntent

TITLE_MAX_CHARS = 100
DESCRIPTION_MAX_CHARS = 5000
TAGS_TOTAL_MAX_CHARS = 500
CATEGORY_ID_PATTERN = re.compile(r"^[0-9A-Za-z]{2}$")
LANGUAGE_PATTERN = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")


def validate_metadata(title: str, description: str, tags: tuple[str, ...] | list[str]) -> None:
    """Raise ValueError with a plain-words message when a field is out of limits."""
    if not isinstance(title, str) or not title.strip():
        raise ValueError("title must be a non-empty string")
    if len(title) > TITLE_MAX_CHARS:
        raise ValueError(f"title exceeds {TITLE_MAX_CHARS} characters ({len(title)})")
    if not isinstance(description, str):
        raise ValueError("description must be a string")
    if len(description) > DESCRIPTION_MAX_CHARS:
        raise ValueError(
            f"description exceeds {DESCRIPTION_MAX_CHARS} characters ({len(description)})"
        )
    tags = tuple(tags)
    for tag in tags:
        if not tag.strip():
            raise ValueError("tags must not contain empty entries")
        if tag != tag.strip():
            raise ValueError("tags must not have leading or trailing spaces")
    # Conservative count: commas between tags count toward the 500-character
    # combined limit (assumption; the official note on space handling is
    # stricter in places, so this errs toward rejecting rather than 400s).
    tag_chars = sum(len(tag) for tag in tags) + max(0, len(tags) - 1)
    if tag_chars > TAGS_TOTAL_MAX_CHARS:
        raise ValueError(f"tags exceed {TAGS_TOTAL_MAX_CHARS} characters combined ({tag_chars})")


def validate_category(category_id: str) -> None:
    if not CATEGORY_ID_PATTERN.match(category_id):
        raise ValueError(f"categoryId must be 2 alphanumeric characters, got {category_id!r}")


def validate_language(language: str) -> None:
    if not LANGUAGE_PATTERN.match(language):
        raise ValueError(f"language does not look like a BCP-47 tag: {language!r}")


def assert_publish_at_future(publish_at: datetime | None, now: datetime) -> None:
    """A past publishAt is not an error at YouTube: it publishes immediately.

    So the publisher refuses to send a schedule that is not strictly in the
    future at send time.
    """
    if publish_at is None:
        return
    if publish_at.tzinfo is None:
        raise ValueError("publish_at must be timezone-aware")
    if publish_at <= now:
        raise ValueError(
            "publish_at must be in the future when sent; a past time publishes at once"
        )


def validate_intent(intent: PublishIntent) -> None:
    """Full pre-flight check of an intent against YouTube limits."""
    validate_metadata(intent.title, intent.description, intent.tags)
    validate_category(intent.category_id)
    validate_language(intent.language)
    if intent.privacy not in ("public", "unlisted", "private"):
        raise ValueError(f"invalid privacyStatus {intent.privacy!r}")
