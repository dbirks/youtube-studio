"""Tests for current_guidance_for: the accepted text production prompts read.

Guarantees: nothing changes before the owner accepts; after accepting, the
new text and version number are returned; "Only for this project" additions
apply to that project only and never change the global version number.
"""

from __future__ import annotations

import uuid

from studio.core.models import GuidanceProposal, GuidanceVersion, Project
from studio.core.services.guidance import (
    accept_proposal,
    current_guidance_for,
    project_only_proposal,
    reject_proposal,
)


async def _seed_version(db_session, version: int = 1) -> GuidanceVersion:
    row = GuidanceVersion(
        version=version,
        teaching_guide="Speak slowly.",
        visual_guide="Label the diagrams.",
        pronunciation_glossary={"vLLM": "vee L L M"},
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def _seed_project(db_session, title: str) -> Project:
    row = Project(slug=f"proj-{uuid.uuid4().hex[:8]}", title=title, goal="G")
    db_session.add(row)
    await db_session.flush()
    return row


async def _seed_proposal(
    db_session, *, kind: str = "teaching_guide", text: str = "Leave a pause between points."
) -> GuidanceProposal:
    row = GuidanceProposal(
        kind=kind,
        title="Slow the narration",
        reason="You said 'too fast' 3 times in 3 projects",
        diff_text=f"+ {text}",
        proposed_content={"text": text}
        if kind != "pronunciation_glossary"
        else {
            "term": "PLE",
            "pronunciation": "P L E",
        },
        evidence=[],
        state="pending",
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def test_nothing_accepted_yet_returns_empty(db_session):
    out = await current_guidance_for(db_session)
    assert out == {
        "version": None,
        "version_id": None,
        "teaching_guide": "",
        "visual_guide": "",
        "pronunciation_glossary": {},
        "project_only_applied": [],
    }


async def test_text_changes_only_after_the_owner_accepts(db_session):
    version = await _seed_version(db_session)
    prop = await _seed_proposal(db_session)
    await db_session.commit()

    # Before acceptance production still reads the old version.
    before = await current_guidance_for(db_session)
    assert before["version"] == 1
    assert before["version_id"] == str(version.id)
    assert before["teaching_guide"] == "Speak slowly."

    await accept_proposal(db_session, prop.id)
    await db_session.commit()

    after = await current_guidance_for(db_session)
    assert after["version"] == 2
    assert after["version_id"] != str(version.id)
    assert after["teaching_guide"] == "Speak slowly.\nLeave a pause between points."
    assert after["visual_guide"] == "Label the diagrams."
    assert after["pronunciation_glossary"] == {"vLLM": "vee L L M"}


async def test_rejected_proposal_never_reaches_production(db_session):
    await _seed_version(db_session)
    prop = await _seed_proposal(db_session)
    await db_session.commit()

    await reject_proposal(db_session, prop.id)
    await db_session.commit()

    out = await current_guidance_for(db_session)
    assert out["version"] == 1
    assert out["teaching_guide"] == "Speak slowly."


async def test_project_only_applies_to_that_project_only(db_session):
    await _seed_version(db_session)
    proj_a = await _seed_project(db_session, "First video")
    proj_b = await _seed_project(db_session, "Second video")
    prop = await _seed_proposal(db_session)
    await db_session.commit()

    await project_only_proposal(db_session, prop.id, project_id=proj_a.id)
    await db_session.commit()

    for_a = await current_guidance_for(db_session, project_id=proj_a.id)
    assert for_a["version"] == 1  # project-only never bumps the global version
    assert for_a["teaching_guide"] == "Speak slowly.\nLeave a pause between points."
    assert for_a["project_only_applied"] == [str(prop.id)]

    for_b = await current_guidance_for(db_session, project_id=proj_b.id)
    assert for_b["teaching_guide"] == "Speak slowly."
    assert for_b["project_only_applied"] == []

    everywhere = await current_guidance_for(db_session)
    assert everywhere["teaching_guide"] == "Speak slowly."
    assert everywhere["project_only_applied"] == []


async def test_glossary_project_only_addition(db_session):
    await _seed_version(db_session)
    proj = await _seed_project(db_session, "First video")
    prop = await _seed_proposal(db_session, kind="pronunciation_glossary", text="")
    prop.proposed_content = {"term": "PLE", "pronunciation": "P L E"}
    await db_session.commit()

    await project_only_proposal(db_session, prop.id, project_id=proj.id)
    await db_session.commit()

    out = await current_guidance_for(db_session, project_id=proj.id)
    assert out["pronunciation_glossary"] == {"vLLM": "vee L L M", "PLE": "P L E"}
    assert out["version"] == 1


async def _seed_candidate_with_ready(db_session, *, guidance_version_id=None):
    from studio.core.models import Candidate, Revision

    proj = await _seed_project(db_session, "First video")
    cand = Candidate(project_id=proj.id, title="Video one", idea="I", position=0)
    db_session.add(cand)
    await db_session.flush()
    vis = Revision(
        candidate_id=cand.id, project_id=proj.id, number=1, state="ready", title="Visuals"
    )
    scr = Revision(
        candidate_id=cand.id,
        project_id=proj.id,
        number=2,
        state="ready",
        title="Script",
        guidance_version_id=guidance_version_id,
    )
    db_session.add_all([vis, scr])
    await db_session.flush()
    return proj, cand, vis, scr


class _StubLauncher:
    """JobLauncher stand-in: combine only needs start_produce to exist."""

    async def start_produce(self, session, project_id, candidate_id, revision_id, run_id=None):
        return uuid.uuid4()


async def test_combine_stamps_the_current_guidance_version(db_session):
    from sqlalchemy import select

    from studio.core.models import Revision
    from studio.core.services.revisions import combine_revisions

    old = await _seed_version(db_session, version=1)
    current = await _seed_version(db_session, version=4)
    proj, cand, vis, scr = await _seed_candidate_with_ready(db_session, guidance_version_id=old.id)
    await db_session.commit()

    summary = await combine_revisions(db_session, _StubLauncher(), proj.id, vis.id, scr.id)
    await db_session.commit()

    new_rev = (
        await db_session.execute(select(Revision).where(Revision.id == uuid.UUID(summary["id"])))
    ).scalar_one()
    # A NEW revision made by combine records the version current at combine time.
    assert new_rev.guidance_version_id == current.id


async def test_restore_keeps_the_source_guidance_version(db_session):
    from sqlalchemy import select

    from studio.core.models import Revision
    from studio.core.services.revisions import restore_revision

    old = await _seed_version(db_session, version=1)
    await _seed_version(db_session, version=4)
    proj, cand, vis, scr = await _seed_candidate_with_ready(db_session, guidance_version_id=old.id)
    await db_session.commit()

    summary = await restore_revision(db_session, scr.id, "revision")
    await db_session.commit()

    new_rev = (
        await db_session.execute(select(Revision).where(Revision.id == uuid.UUID(summary["id"])))
    ).scalar_one()
    # Restore recreates the source, so it keeps the version the source was made with.
    assert new_rev.guidance_version_id == old.id
