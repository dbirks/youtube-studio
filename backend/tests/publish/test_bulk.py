"""Bulk edits: preview digest, re-fetch before write, skip-on-change, retry failures."""

from __future__ import annotations

import pytest

from studio.publish import PublishError, YouTubeAPIError
from studio.publish.bulk import BulkChange, BulkPlan, BulkReport, apply, prepare, retry_failures


@pytest.fixture()
def seeded(fake, http):
    """Two channel videos with tags/category/language to edit."""
    response = http.post(
        f"{fake.base_url}/__test/seed",
        json={
            "playlists": ["pl1"],
            "videos": [
                {
                    "id": "fakevid0001",
                    "snippet": {
                        "title": "First video",
                        "description": "Original one.",
                        "tags": ["alpha", "beta"],
                        "categoryId": "27",
                        "defaultLanguage": "en",
                    },
                },
                {
                    "id": "fakevid0002",
                    "snippet": {
                        "title": "Second video",
                        "description": "Original two.",
                        "tags": ["gamma"],
                        "categoryId": "22",
                        "defaultLanguage": "de",
                    },
                },
            ],
        },
    )
    response.raise_for_status()


def fetch_snippets(client):
    return {item["id"]: item["snippet"] for item in list_seeded(client)}


# videos.list requires an id/chart/myRating filter and accepts at most 50
# ids per call (research doc §14.5); the seeded fixture knows its ids.
SEEDED_IDS = ("fakevid0001", "fakevid0002")


def list_seeded(client):
    return client.videos_list("snippet", id=",".join(SEEDED_IDS))


FOOTER = "\n\nFooter: rendered by the studio pipeline."


def test_prepare_produces_digest_bound_changeset(seeded, client):
    videos = list_seeded(client)
    plan = prepare(videos, "append", FOOTER)
    assert plan.digest()
    change = plan.changes[0]
    assert change.video_id == "fakevid0001"
    assert change.before["description"] == "Original one."
    assert change.after["description"] == f"Original one.{FOOTER}"
    # Tags/category/language are carried through untouched in the change set.
    assert change.after["tags"] == ["alpha", "beta"]
    assert change.after["categoryId"] == "27"
    assert change.after["defaultLanguage"] == "en"
    # Any edit to the plan changes its digest.
    other = prepare(videos, "append", FOOTER + " extra")
    assert other.digest() != plan.digest()


@pytest.mark.parametrize("operation", ["append", "prepend", "replace"])
def test_apply_keeps_tags_category_language(seeded, client, operation):
    videos = list_seeded(client)
    plan = prepare(videos, operation, "NEWTEXT")
    report = apply(plan, plan.digest(), client)
    assert len(report.ok) == 2
    snippets = fetch_snippets(client)
    expected = {
        "append": lambda old: f"{old}NEWTEXT",
        "prepend": lambda old: f"NEWTEXT{old}",
        "replace": lambda _old: "NEWTEXT",
    }[operation]
    assert snippets["fakevid0001"]["description"] == expected("Original one.")
    assert snippets["fakevid0002"]["description"] == expected("Original two.")
    # Unrelated snippet fields survive the whole-part update.
    assert snippets["fakevid0001"]["tags"] == ["alpha", "beta"]
    assert snippets["fakevid0001"]["categoryId"] == "27"
    assert snippets["fakevid0001"]["defaultLanguage"] == "en"
    assert snippets["fakevid0002"]["tags"] == ["gamma"]
    assert snippets["fakevid0002"]["categoryId"] == "22"
    assert snippets["fakevid0002"]["defaultLanguage"] == "de"


def test_apply_requires_the_approved_digest(seeded, client, fake):
    videos = list_seeded(client)
    plan = prepare(videos, "append", FOOTER)
    with pytest.raises(PublishError, match="digest"):
        apply(plan, "0" * 64, client)
    # Nothing was written.
    snippets = fetch_snippets(client)
    assert snippets["fakevid0001"]["description"] == "Original one."


def test_apply_skips_video_changed_since_preview(seeded, client):
    videos = list_seeded(client)
    plan = prepare(videos, "append", FOOTER)
    # Someone edits video 2 after the owner saw the preview.
    client.videos_update(
        {
            "id": "fakevid0002",
            "snippet": {
                "title": "Second video",
                "description": "Changed underneath us.",
                "tags": ["gamma"],
                "categoryId": "22",
            },
        },
        "snippet",
    )
    report = apply(plan, plan.digest(), client)
    assert [r.video_id for r in report.ok] == ["fakevid0001"]
    assert [r.video_id for r in report.skipped] == ["fakevid0002"]
    snippets = fetch_snippets(client)
    assert snippets["fakevid0001"]["description"].endswith(FOOTER)
    assert snippets["fakevid0002"]["description"] == "Changed underneath us."


def test_retry_failures_only_retries_failures(seeded, client, fake):
    videos = list_seeded(client)
    plan = prepare(videos, "append", FOOTER)
    fake.faults["conflict_409"] = {"times": 2}  # first two updates conflict
    report = apply(plan, plan.digest(), client)
    assert len(report.failed) == 2
    assert all("conflict" in r.detail or "409" in r.detail for r in report.failed)
    assert not report.ok
    # Clear the fault and retry only the failed videos.
    fake.faults.clear()
    report2 = retry_failures(report, plan, plan.digest(), client)
    assert len(report2.ok) == 2
    snippets = fetch_snippets(client)
    assert snippets["fakevid0001"]["description"].endswith(FOOTER)
    assert snippets["fakevid0002"]["description"].endswith(FOOTER)


def test_retry_failures_still_bound_by_digest(seeded, client):
    videos = list_seeded(client)
    plan = prepare(videos, "append", FOOTER)
    with pytest.raises(PublishError, match="digest"):
        retry_failures(BulkReport(plan_digest=plan.digest(), results=()), plan, "wrong", client)
    snippets = fetch_snippets(client)
    assert snippets["fakevid0001"]["description"] == "Original one."


def test_missing_video_reported_as_failure(seeded, client):
    videos = list_seeded(client)
    plan = prepare(videos, "append", FOOTER)
    # Remove video 2 behind the plan's back by appending an unknown id: the
    # applier must report it as a per-video failure, not crash.
    extended = BulkPlan(
        operation="append",
        text=FOOTER,
        changes=plan.changes
        + (BulkChange(video_id="fakevid9999", before={}, after={"title": "x"}),),
    )
    report = apply(extended, extended.digest(), client)
    failed = [r for r in report.results if r.outcome == "failed"]
    assert len(failed) == 1
    assert failed[0].video_id == "fakevid9999"


def test_bulk_update_clears_omitted_fields_proves_why_whole_parts_needed(seeded, client):
    # Demonstrates the hazard: a partial snippet update wipes description/tags.
    # The publisher never does this; the fake proves the API semantics.
    client.videos_update(
        {"id": "fakevid0001", "snippet": {"title": "Only title", "categoryId": "27"}},
        "snippet",
    )
    with pytest.raises(YouTubeAPIError):
        client.videos_update(
            {"id": "fakevid0001", "snippet": {"title": "x"}}, "snippet"
        )  # no categoryId
    snippet = fetch_snippets(client)["fakevid0001"]
    assert snippet["description"] is None  # cleared when omitted
    assert snippet["tags"] is None
