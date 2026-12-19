"""Owner-facing names: videos are named by title, never by revision id.

Covers the two places the UI names a video (ui-screens-fit items 1 and 6):
the Home ready card's director line and the Publish page's headings and
default Title. A pick-first sentence may leak the revision id the model was
told to name ("Watch 4bbc8b63 first…"); the stored suggestion and the API
response must read as the video's title instead.
"""

from __future__ import annotations

import uuid

import pytest

from studio.core.models import Candidate, Project, Revision
from studio.core.services.serializers import name_revision_ids

PROJECT_TITLE = "Lookup tables in DeepSeek and Qwen models"
VIDEO_TITLE = "Engram: A Modernized N-Gram Lookup"


def test_name_revision_ids_replaces_full_ids_and_prefixes():
    revision_id = "4bbc8b63-74b9-546e-8219-e6fb59c47791"
    titles = {revision_id: VIDEO_TITLE}
    assert (
        name_revision_ids(f"Watch {revision_id} first because the frames contrast.", titles)
        == f"Watch {VIDEO_TITLE} first because the frames contrast."
    )
    assert name_revision_ids("Watch 4bbc8b63 first.", titles) == f"Watch {VIDEO_TITLE} first."
    # Text without ids, None and empty titles pass through untouched.
    assert name_revision_ids("No ids here.", titles) == "No ids here."
    assert name_revision_ids(None, titles) is None
    assert name_revision_ids("Watch 4bbc8b63 first.", {}) == "Watch 4bbc8b63 first."


async def _seed_project(db_session, *, revision_title: str | None) -> uuid.UUID:
    """One project, one ready candidate revision; returns the revision id."""
    project = Project(
        id=uuid.uuid4(),
        slug=f"title-test-{uuid.uuid4().hex[:10]}",
        title=PROJECT_TITLE,
        state="producing",
    )
    db_session.add(project)
    await db_session.flush()
    candidate_id = uuid.uuid4()
    candidate = Candidate(
        id=candidate_id,
        project_id=project.id,
        title=VIDEO_TITLE,
        idea="Mental model: The librarian pulls the matching card in one step.",
        position=0,
    )
    db_session.add(candidate)
    revision = Revision(
        id=uuid.uuid4(),
        candidate_id=candidate_id,
        project_id=project.id,
        number=1,
        state="ready",
        title=PROJECT_TITLE if revision_title is None else revision_title,
        detail="Render finished.",
    )
    db_session.add(revision)
    await db_session.flush()
    candidate.latest_ready_revision_id = revision.id
    project.suggested_revision_id = revision.id
    rid = str(revision.id)
    project.suggestion = f"Watch {rid.split('-')[0]} first because the frames contrast."
    await db_session.commit()
    return revision.id


async def test_home_ready_suggestion_names_the_video(core_client, db_session):
    revision_id = await _seed_project(db_session, revision_title=None)

    home = (await core_client.get("/api/home")).json()

    ready = home["ready"]
    assert ready is not None
    assert ready["project"]["suggested_revision_id"] == str(revision_id)
    suggestion = ready["project"]["suggestion"]
    assert str(revision_id).split("-")[0] not in suggestion
    assert str(revision_id) not in suggestion
    assert suggestion == f"Watch {VIDEO_TITLE} first because the frames contrast."


async def test_publish_page_names_the_video_not_the_project(core_client, db_session):
    # An older row stored the project title on the revision: the page must
    # fall back to the candidate's title for the headings and the default
    # Title field.
    revision_id = await _seed_project(db_session, revision_title=None)

    response = await core_client.get(f"/api/revisions/{revision_id}/publish")
    assert response.status_code == 200, response.text
    page = response.json()
    assert page["revision"]["title"] == VIDEO_TITLE
    assert page["fields"]["title"] == VIDEO_TITLE


async def test_publish_page_keeps_a_revision_title_of_its_own(core_client, db_session):
    # A revision that carries its own title keeps it: only a title that is
    # just the project's (the older rows' symptom) yields to the candidate.
    own_title = "Growing shelf · rev 3"
    revision_id = await _seed_project(db_session, revision_title=own_title)

    response = await core_client.get(f"/api/revisions/{revision_id}/publish")
    assert response.status_code == 200, response.text
    page = response.json()
    assert page["revision"]["title"] == own_title
    assert page["fields"]["title"] == own_title


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-m", "not live"]))
