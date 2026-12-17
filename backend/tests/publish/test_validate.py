"""Metadata limits checked against the official docs (see validate.py docstring)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from studio.publish.validate import (
    assert_publish_at_future,
    validate_category,
    validate_intent,
    validate_language,
    validate_metadata,
)


def test_title_limits():
    validate_metadata("x" * 100, "d", ())
    with pytest.raises(ValueError, match="title"):
        validate_metadata("x" * 101, "d", ())
    with pytest.raises(ValueError, match="title"):
        validate_metadata("", "d", ())
    with pytest.raises(ValueError, match="title"):
        validate_metadata("   ", "d", ())


def test_description_limits():
    validate_metadata("t", "d" * 5000, ())
    with pytest.raises(ValueError, match="description"):
        validate_metadata("t", "d" * 5001, ())


def test_tags_combined_limit():
    # 249 chars * 2 tags + 1 comma separator == 499 <= 500
    validate_metadata("t", "d", ("a" * 249, "b" * 249))
    with pytest.raises(ValueError, match="tags"):
        validate_metadata("t", "d", ("a" * 250, "b" * 250))
    with pytest.raises(ValueError, match="empty"):
        validate_metadata("t", "d", ("ok", ""))
    with pytest.raises(ValueError, match="spaces"):
        validate_metadata("t", "d", (" padded ",))


def test_category_and_language():
    validate_category("27")
    validate_language("en")
    validate_language("en-US")
    with pytest.raises(ValueError):
        validate_category("270")
    with pytest.raises(ValueError):
        validate_language("english!")


def test_publish_at_future_rule():
    now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    assert_publish_at_future(None, now)
    assert_publish_at_future(now + timedelta(seconds=1), now)
    with pytest.raises(ValueError, match="future"):
        assert_publish_at_future(now - timedelta(seconds=1), now)
    with pytest.raises(ValueError, match="future"):
        assert_publish_at_future(now, now)  # exactly now is not strictly future
    with pytest.raises(ValueError, match="timezone"):
        assert_publish_at_future(datetime(2030, 1, 1), now)


def test_validate_intent_full_check(intent):
    validate_intent(intent)  # fixture intent is within limits
    from dataclasses import replace

    with pytest.raises(ValueError):
        validate_intent(replace(intent, category_id="nope"))
