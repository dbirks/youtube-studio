"""Tests for card intents, stale cards, revision state machine, restore, and combine."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from tests.core.seed import seed_all

from studio.core.media import store_bytes
from studio.core.models import Artifact, Candidate, Project, Revision
from studio.core.services import revisions as revision_service
from studio.errors import ApiError


async def test_card_intents_and_stale_card_errors(core_client, db_session):
    seeded = await seed_all(db_session)
    await db_session.commit()

    cards_by_kind = {c.kind: c for c in seeded["cards"]}

    # 1. question: invalid intent -> 409 stale_card
    q_card = cards_by_kind["question"]
    bad_intent = await core_client.post(
        f"/api/cards/{q_card.id}/actions", json={"intent": "approve", "args": {}}
    )
    assert bad_intent.status_code == 409
    assert bad_intent.json()["error"]["code"] == "stale_card"

    # Invalid choice -> 422
    bad_choice = await core_client.post(
        f"/api/cards/{q_card.id}/actions", json={"intent": "answer", "args": {"choice_id": "nope"}}
    )
    assert bad_choice.status_code == 422

    # Valid answer -> 200 answered; repeating -> 409 stale_card
    ok = await core_client.post(
        f"/api/cards/{q_card.id}/actions", json={"intent": "answer", "args": {"choice_id": "int4"}}
    )
    assert ok.status_code == 200
    assert ok.json()["state"] == "answered"

    stale = await core_client.post(
        f"/api/cards/{q_card.id}/actions", json={"intent": "answer", "args": {"choice_id": "w8a8"}}
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "stale_card"

    # 2. change_to_approve: mismatched change_id -> 409 stale_card, matching -> answered
    chg = cards_by_kind["change_to_approve"]
    mismatch = await core_client.post(
        f"/api/cards/{chg.id}/actions",
        json={"intent": "approve", "args": {"change_id": "wrong-id"}},
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["error"]["code"] == "stale_card"

    approved = await core_client.post(
        f"/api/cards/{chg.id}/actions",
        json={"intent": "approve", "args": {"change_id": "sample-chg-1"}},
    )
    assert approved.status_code == 200
    assert approved.json()["state"] == "answered"

    # 3. fallback card -> any action refused as 409 stale_card
    fb = cards_by_kind["fallback"]
    fb_res = await core_client.post(
        f"/api/cards/{fb.id}/actions", json={"intent": "answer", "args": {}}
    )
    assert fb_res.status_code == 409
    assert fb_res.json()["error"]["code"] == "stale_card"

    # 4. idea card: not_now -> dismissed -> subsequent draft refused 409 stale_card
    idea = cards_by_kind["idea"]
    dismiss = await core_client.post(
        f"/api/cards/{idea.id}/actions", json={"intent": "not_now", "args": {}}
    )
    assert dismiss.status_code == 200
    assert dismiss.json()["state"] == "dismissed"
    stale_idea = await core_client.post(
        f"/api/cards/{idea.id}/actions", json={"intent": "draft", "args": {}}
    )
    assert stale_idea.status_code == 409


async def test_revision_transitions_including_refused_and_ready_invariants(
    core_settings, db_session
):
    proj = Project(slug="trans-test", title="Sample: Transition", state="producing")
    db_session.add(proj)
    await db_session.flush()
    cand = Candidate(project_id=proj.id, title="Sample: Cand", position=0)
    db_session.add(cand)
    await db_session.flush()

    blob = store_bytes(core_settings.media_dir, b"FAKE_MP4_VIDEO")
    art = Artifact(
        project_id=proj.id,
        kind="video",
        title="video",
        mime_type="video/mp4",
        path=blob.rel_path,
        size_bytes=blob.size_bytes,
        sha256=blob.sha256,
    )
    db_session.add(art)
    await db_session.flush()

    rev = Revision(
        candidate_id=cand.id,
        project_id=proj.id,
        number=1,
        state="queued",
        duration_ms=10000,
        cues=[{"start_ms": 0, "end_ms": 5000, "text": "Hi"}],
        video_artifact_id=art.id,
        render_sha256=blob.sha256,
        checks=[{"code": "fmt", "label": "1080x1920", "status": "pass", "detail": "ok"}],
    )
    db_session.add(rev)
    await db_session.flush()
    rev_id = rev.id
    await db_session.commit()

    # Refused transitions: skipping or backwards
    for bad_state in ("ready", "voicing", "rendering"):
        with pytest.raises(ApiError) as exc_info:
            await revision_service.transition_revision(db_session, rev_id, bad_state)
        assert exc_info.value.status_code == 409
        assert exc_info.value.code == "invalid_transition"
        await db_session.rollback()

    # Happy path forward through checking
    for st in ("scripting", "voicing", "animating", "rendering", "checking"):
        res = await revision_service.transition_revision(db_session, rev_id, st)
        assert res["state"] == st
    await db_session.commit()

    # Refused backwards from checking -> scripting
    with pytest.raises(ApiError) as exc_info:
        await revision_service.transition_revision(db_session, rev_id, "scripting")
    assert exc_info.value.code == "invalid_transition"
    await db_session.rollback()

    # Ready passes when files & invariants hold
    ready = await revision_service.transition_revision(
        db_session, rev_id, "ready", media_dir=core_settings.media_dir
    )
    assert ready["state"] == "ready"
    assert ready["ready_at"] is not None
    await db_session.commit()

    # Ready is immutable: transitioning to failed or queued is refused
    for bad_state in ("failed", "queued", "checking"):
        with pytest.raises(ApiError) as exc_info:
            await revision_service.transition_revision(db_session, rev_id, bad_state)
        assert exc_info.value.code == "invalid_transition"
        await db_session.rollback()


async def test_restore_keeps_old_revision_untouched_and_combine(
    core_client, core_settings, db_session
):
    seeded = await seed_all(db_session, media_dir=core_settings.media_dir)
    # Mark rev4 approved to verify restore does NOT copy approval and leaves rev4 untouched
    rev4 = seeded["rev4"]
    rev4_id = rev4.id
    rev4.approved_at = datetime.now(UTC)
    orig_approved_at = rev4.approved_at
    orig_number = rev4.number
    orig_summary = rev4.change_summary
    orig_video_id = rev4.video_artifact_id
    r_bytes_id = str(seeded["c_bytes"].latest_ready_revision_id)
    p_kv_id = str(seeded["p_kv"].id)
    await db_session.commit()

    # Restore as new revision
    resp = await core_client.post(f"/api/revisions/{rev4_id}/restore", json={"as": "revision"})
    assert resp.status_code == 201
    restored = resp.json()
    assert restored["id"] != str(rev4_id)
    assert restored["number"] == orig_number + 1
    assert restored["branch"] is False
    assert restored["parent_ids"] == [str(rev4_id)]
    assert restored["approved_at"] is None  # approval never copied

    # Branch from rev4
    br_resp = await core_client.post(f"/api/revisions/{rev4_id}/restore", json={"as": "branch"})
    assert br_resp.status_code == 201
    branched = br_resp.json()
    assert branched["branch"] is True
    assert branched["number"] == orig_number + 2

    # Confirm original revision row in DB is completely untouched
    db_session.expire_all()
    orig_after = (
        await db_session.execute(select(Revision).where(Revision.id == rev4_id))
    ).scalar_one()
    assert orig_after.number == orig_number
    assert orig_after.approved_at == orig_approved_at
    assert orig_after.change_summary == orig_summary
    assert orig_after.video_artifact_id == orig_video_id

    restored_full = (await core_client.get(f"/api/revisions/{restored['id']}")).json()
    assert restored_full["video_url"] == f"/api/media/{orig_video_id}"

    # Combine visuals from rev4 and script from Bytes per token
    comb = await core_client.post(
        f"/api/projects/{p_kv_id}/combine",
        json={
            "visuals_revision_id": str(rev4_id),
            "script_revision_id": r_bytes_id,
            "note": "Combine shelf visuals with formula script",
        },
    )
    assert comb.status_code == 202
    comb_data = comb.json()
    assert comb_data["state"] == "queued"
    assert comb_data["parent_ids"] == [str(rev4.id), r_bytes_id]

    # Cannot restore a queued (non-ready) revision
    bad_restore = await core_client.post(
        f"/api/revisions/{comb_data['id']}/restore", json={"as": "revision"}
    )
    assert bad_restore.status_code == 409
    assert bad_restore.json()["error"]["code"] == "invalid_state"
