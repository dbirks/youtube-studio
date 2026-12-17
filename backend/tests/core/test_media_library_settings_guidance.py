"""Tests for media path traversal & Range, library FTS, settings masking, and guidance."""

import uuid

import pytest
from sqlalchemy import select
from tests.core.seed import seed_all

from studio.core.media import resolve_artifact_path, store_bytes
from studio.core.models import Artifact, GuidanceProposal, Project
from studio.errors import ApiError


async def test_media_path_traversal_and_range_edge_cases(
    core_client, core_settings, db_session, tmp_path
):
    payload = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"  # 36 bytes
    blob = store_bytes(core_settings.media_dir, payload)
    empty_blob = store_bytes(core_settings.media_dir, b"")

    good_art = Artifact(
        kind="video",
        title="good",
        mime_type="video/mp4",
        path=blob.rel_path,
        size_bytes=blob.size_bytes,
        sha256=blob.sha256,
    )
    empty_art = Artifact(
        kind="video",
        title="empty",
        mime_type="video/mp4",
        path=empty_blob.rel_path,
        size_bytes=0,
        sha256=empty_blob.sha256,
    )
    traversal_art = Artifact(
        kind="video",
        title="evil",
        mime_type="video/mp4",
        path="../../etc/passwd",
        size_bytes=10,
        sha256="0" * 64,
    )
    abs_art = Artifact(
        kind="video",
        title="abs",
        mime_type="video/mp4",
        path="/etc/passwd",
        size_bytes=10,
        sha256="0" * 64,
    )
    db_session.add_all([good_art, empty_art, traversal_art, abs_art])
    await db_session.commit()

    # Path traversal checks (direct helper + HTTP endpoint)
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")
    symlink_path = core_settings.media_dir / "blobs" / "link.txt"
    symlink_path.parent.mkdir(parents=True, exist_ok=True)
    symlink_path.symlink_to(outside)

    for bad_rel in ("../../etc/passwd", "/etc/passwd", "blobs/link.txt", "a\x00b", ""):
        with pytest.raises(ApiError) as exc_info:
            resolve_artifact_path(core_settings.media_dir, bad_rel)
        assert exc_info.value.status_code == 403

    assert (await core_client.get(f"/api/media/{traversal_art.id}")).status_code == 403
    assert (await core_client.get(f"/api/media/{abs_art.id}")).status_code == 403
    assert (await core_client.get("/api/media/../../etc/passwd")).status_code == 404

    # Full response (200)
    full = await core_client.get(f"/api/media/{good_art.id}")
    assert full.status_code == 200
    assert full.headers["accept-ranges"] == "bytes"
    assert full.headers["content-length"] == "36"
    assert full.content == payload

    # Single ranges (206)
    r1 = await core_client.get(f"/api/media/{good_art.id}", headers={"Range": "bytes=0-9"})
    assert r1.status_code == 206
    assert r1.headers["content-range"] == "bytes 0-9/36"
    assert r1.content == b"0123456789"

    r2 = await core_client.get(f"/api/media/{good_art.id}", headers={"Range": "bytes=30-"})
    assert r2.status_code == 206
    assert r2.headers["content-range"] == "bytes 30-35/36"
    assert r2.content == b"UVWXYZ"

    r3 = await core_client.get(f"/api/media/{good_art.id}", headers={"Range": "bytes=-6"})
    assert r3.status_code == 206
    assert r3.headers["content-range"] == "bytes 30-35/36"
    assert r3.content == b"UVWXYZ"

    r4 = await core_client.get(f"/api/media/{good_art.id}", headers={"Range": "bytes=30-9999"})
    assert r4.status_code == 206
    assert r4.headers["content-range"] == "bytes 30-35/36"
    assert r4.content == b"UVWXYZ"

    # Multi-range falls back cleanly to 200 full body
    r_multi = await core_client.get(f"/api/media/{good_art.id}", headers={"Range": "bytes=0-2,4-6"})
    assert r_multi.status_code == 200
    assert r_multi.content == payload

    # Unsatisfiable / malformed ranges -> 416 with Content-Range: bytes */N
    for bad_range in ("bytes=36-", "bytes=10-5", "bytes=abc", "bytes=-0", "items=0-5", "bytes=-"):
        r_bad = await core_client.get(f"/api/media/{good_art.id}", headers={"Range": bad_range})
        assert r_bad.status_code == 416, bad_range
        assert r_bad.headers["content-range"] == "bytes */36"

    # Empty file with Range -> 416
    r_empty = await core_client.get(f"/api/media/{empty_art.id}", headers={"Range": "bytes=0-0"})
    assert r_empty.status_code == 416
    assert r_empty.headers["content-range"] == "bytes */0"


async def test_library_fts_and_filters(core_client, db_session):
    await seed_all(db_session)
    await db_session.commit()

    # Search for "paged" (matches research note and voice transcript "pages" via stemming!)
    res = (await core_client.get("/api/library?q=paged")).json()
    assert len(res["hits"]) >= 2
    assert any(h["kind"] == "research" and h["match"].lower() == "paged" for h in res["hits"])
    assert any(h["kind"] == "voice_note" and h["match"].lower() == "pages" for h in res["hits"])
    for hit in res["hits"]:
        assert "before" in hit and "match" in hit and "after" in hit
        assert hit["match"] != ""

    # Every card carries what the screen shows; a spoken line opens at its time.
    cards = {p["title"]: p for p in (await core_client.get("/api/library")).json()["projects"]}
    assert cards["Sample: KV cache growth"]["action_label"] == "Review"
    assert "4 candidates" in cards["Sample: KV cache growth"]["meta"]
    assert cards["Sample: What GQA actually shares"]["action_external"] is True
    assert cards["Sample: Paged attention, drawn"]["category"] == "research"
    script = (await core_client.get("/api/library?q=allocators")).json()["hits"]
    spoken = [h for h in script if h["kind"] == "script"]
    assert spoken and spoken[0]["at_ms"] == 12000 and spoken[0]["revision_id"]

    # Filter modes
    pub = (await core_client.get("/api/library?filter=published")).json()
    assert [p["title"] for p in pub["projects"]] == ["Sample: What GQA actually shares"]

    res_only = (await core_client.get("/api/library?filter=research")).json()
    assert {p["title"] for p in res_only["projects"]} == {
        "Sample: Quantization",
        "Sample: Paged attention, drawn",
    }

    pl = (await core_client.get("/api/library?filter=playlist:LLM inference")).json()
    assert len(pl["projects"]) == 2

    # The filter chips are named per playlist (handoff 07): the response
    # carries the distinct playlist names, with or without a query (usage
    # review 2026-12).
    assert (await core_client.get("/api/library")).json()["playlists"] == ["LLM inference"]
    assert (await core_client.get("/api/library?q=allocators")).json()["playlists"] == [
        "LLM inference",
    ]

    bad_filter = await core_client.get("/api/library?filter=bogus")
    assert bad_filter.status_code == 422

    # A studio without playlists gets no playlist chip at all.
    projects = (await db_session.execute(select(Project))).scalars().all()
    for project in projects:
        project.playlist = None
    await db_session.commit()
    assert (await core_client.get("/api/library")).json()["playlists"] == []


async def test_settings_secret_masking(core_client, core_app):
    core_app.state.settings.inference_api_key = None
    assert (await core_client.get("/api/settings/unknown")).status_code == 404

    initial = (await core_client.get("/api/settings/models")).json()
    assert initial["secrets"]["inference_api_key"] == {"configured": False}

    # Store a secret and a data field
    updated = (
        await core_client.put(
            "/api/settings/models",
            json={
                "data": {"inference_base_url": "https://llm.internal/v1"},
                "secrets": {"inference_api_key": "super-secret-token-value"},
            },
        )
    ).json()
    assert updated["data"]["inference_base_url"] == "https://llm.internal/v1"
    assert updated["secrets"]["inference_api_key"] == {"configured": True}
    assert "super-secret-token-value" not in str(updated)

    # Echoing back the masked shape must not clobber the stored secret
    echoed = (
        await core_client.put(
            "/api/settings/models",
            json={
                "data": {"inference_base_url": "https://llm2.internal/v1"},
                "secrets": {"inference_api_key": {"configured": True}},
            },
        )
    ).json()
    assert echoed["secrets"]["inference_api_key"] == {"configured": True}

    # Clearing secret with null sets configured=False
    cleared = (
        await core_client.put(
            "/api/settings/models",
            json={"secrets": {"inference_api_key": None}},
        )
    ).json()
    assert cleared["secrets"]["inference_api_key"] == {"configured": False}


async def test_guidance_lifecycle(core_client, db_session):
    await seed_all(db_session)
    await db_session.commit()

    g = (await core_client.get("/api/guidance")).json()
    assert g["current"]["version"] == 7
    assert len(g["proposals"]) == 2
    p_teach, p_gloss = g["proposals"][1], g["proposals"][0]
    if p_teach["kind"] != "teaching_guide":
        p_teach, p_gloss = p_gloss, p_teach

    # Accept teaching proposal -> creates version 8
    acc = await core_client.post(f"/api/guidance/proposals/{p_teach['id']}/accept")
    assert acc.status_code == 200
    assert acc.json()["version"]["version"] == 8
    assert "6 s on screen" in acc.json()["version"]["teaching_guide"]

    # Double accept -> 409 invalid_state
    assert (
        await core_client.post(f"/api/guidance/proposals/{p_teach['id']}/accept")
    ).status_code == 409

    # Edit & apply glossary proposal -> creates version 9
    ed = await core_client.post(
        f"/api/guidance/proposals/{p_gloss['id']}/edit",
        json={"proposed_content": {"term": "vLLM", "pronunciation": "vee L L M"}, "apply": True},
    )
    assert ed.status_code == 200
    assert ed.json()["version"]["version"] == 9
    assert ed.json()["version"]["pronunciation_glossary"]["vLLM"] == "vee L L M"

    # Missing proposal -> 404
    assert (
        await core_client.post(f"/api/guidance/proposals/{uuid.uuid4()}/reject")
    ).status_code == 404


async def test_guidance_evidence_labels_and_quotes(core_client, db_session):
    """Evidence chips carry a label and a quote (usage review 2026-12).

    Stored evidence rows only have {revision_id, at_ms}; the server fills
    the label from the revision and the quote from the nearest remark, for
    old rows too. A revision that no longer exists reads as "a version that
    no longer exists" — the page must never print undefined/null/NaN.
    """
    await seed_all(db_session)
    await db_session.commit()

    g = (await core_client.get("/api/guidance")).json()
    assert len(g["proposals"]) == 2
    for prop in g["proposals"]:
        assert len(prop["evidence"]) >= 1
        for item in prop["evidence"]:
            assert isinstance(item["label"], str) and item["label"] != ""
            assert isinstance(item["quote"], str)
            assert isinstance(item["at_ms"], int)
            assert "rev" in item["label"]

    # The seeded teaching evidence points at rev 4 at 8300 ms, where the
    # owner said "Too fast when the rows stack.".
    teach = [p for p in g["proposals"] if p["kind"] == "teaching_guide"][0]
    item = teach["evidence"][0]
    assert item["at_ms"] == 8300
    assert item["quote"] == "Too fast when the rows stack."
    assert "rev 4" in item["label"]
    # The glossary evidence sits at 31000 ms; the nearest remark (32700) is
    # about something else, so no quote is shown rather than a wrong one.
    gloss = [p for p in g["proposals"] if p["kind"] == "pronunciation_glossary"][0]
    assert gloss["evidence"][0]["at_ms"] == 31000
    assert gloss["evidence"][0]["quote"] == ""

    # A deleted (never-existing) revision: the label reads as the sentence.
    db_session.add(
        GuidanceProposal(
            kind="teaching_guide",
            title="orphan evidence",
            reason="test",
            diff_text="+ x",
            proposed_content={"text": "x"},
            evidence=[{"revision_id": str(uuid.uuid4()), "at_ms": 1000}],
            state="pending",
        )
    )
    await db_session.commit()
    g2 = (await core_client.get("/api/guidance")).json()
    orphan = [p for p in g2["proposals"] if p["title"] == "orphan evidence"][0]
    assert orphan["evidence"][0]["label"] == "a version that no longer exists"
    assert orphan["evidence"][0]["quote"] == ""
