"""PublishIntent/Approval: digest binds every field; privacy has no default."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from studio.publish import Approval, PublishIntent, canonical_json, hash_file

FUTURE = datetime.now(UTC) + timedelta(hours=2)


@pytest.fixture()
def intent(file_factory, intent_factory):
    return intent_factory(file_factory())


def test_digest_changes_with_every_field(intent):
    base = intent.digest()
    replacements = {
        "revision_id": "rev-9999",
        "render_sha256": "0" * 64,
        "captions_sha256": "1" * 64,
        "title": "A different title",
        "description": "A different description.",
        "tags": ("other",),
        "category_id": "22",
        "language": "de",
        "channel_id": "chan2",
        "privacy": "unlisted",
        "publish_at": FUTURE,
        "playlist_ids": ("plX",),
        "contains_synthetic_media": False,
    }
    assert intent.publish_at is None
    for field_name, value in replacements.items():
        changed = replace(intent, **{field_name: value})
        assert changed.digest() != base, f"digest did not change for {field_name}"


def test_digest_is_stable_for_equivalent_construction(intent, file_factory):
    files = file_factory()
    a = PublishIntent(
        revision_id="r",
        render_sha256=files.render_sha,
        captions_sha256=None,
        title="t",
        description="d",
        tags=["x", "y"],
        category_id="27",
        language="en",
        channel_id="c",
        privacy="private",
        publish_at=None,
        playlist_ids=["p1"],
        contains_synthetic_media=True,
    )
    b = PublishIntent(
        revision_id="r",
        render_sha256=files.render_sha,
        captions_sha256=None,
        title="t",
        description="d",
        tags=("x", "y"),
        category_id="27",
        language="en",
        channel_id="c",
        privacy="private",
        publish_at=None,
        playlist_ids=("p1",),
        contains_synthetic_media=True,
    )
    assert a.digest() == b.digest()
    # Tag *order* is significant: a changed order changes the digest.
    c = replace(a, tags=("y", "x"))
    assert c.digest() != a.digest()


def test_approval_covers_exact_intent_only(intent):
    approval = Approval(intent_digest=intent.digest(), approved_at=datetime.now(UTC))
    assert approval.covers(intent)
    assert not approval.covers(replace(intent, title="changed"))
    assert not Approval(intent_digest="0" * 64, approved_at=datetime.now(UTC)).covers(intent)


def test_privacy_is_required(intent):
    with pytest.raises(TypeError):
        PublishIntent(  # type: ignore[call-overload]
            revision_id="r",
            render_sha256="0" * 64,
            captions_sha256=None,
            title="t",
            description="d",
            tags=(),
            category_id="27",
            language="en",
            channel_id="c",
            publish_at=None,
            playlist_ids=(),
            contains_synthetic_media=True,
        )


def test_invalid_privacy_rejected(intent):
    with pytest.raises(ValueError, match="privacy"):
        replace(intent, privacy="everyone")


def test_publish_at_requires_private(intent):
    with pytest.raises(ValueError, match="publish_at"):
        replace(intent, privacy="public", publish_at=FUTURE)


def test_publish_at_must_be_timezone_aware(intent):
    naive = datetime(2030, 1, 1)
    with pytest.raises(ValueError, match="timezone"):
        replace(intent, privacy="private", publish_at=naive)


def test_video_resource_always_sends_privacy(intent):
    resource = intent.video_resource()
    assert resource["status"]["privacyStatus"] == intent.privacy
    assert "publishAt" not in resource["status"]
    scheduled = replace(intent, privacy="private", publish_at=FUTURE)
    assert scheduled.video_resource()["status"]["publishAt"] == FUTURE.isoformat()


def test_hash_file_matches_manual_digest(tmp_path):
    path = tmp_path / "blob.bin"
    payload = b"x" * (3 * 1024 * 1024 + 7)
    path.write_bytes(payload)
    assert hash_file(path) == hashlib.sha256(payload).hexdigest()


def test_canonical_json_is_sorted_and_compact():
    first = canonical_json({"b": 1, "a": [2, {"d": 3, "c": 4}]})
    second = canonical_json({"a": [2, {"c": 4, "d": 3}], "b": 1})
    assert first == second
    assert json.loads(first) == {"a": [2, {"c": 4, "d": 3}], "b": 1}
