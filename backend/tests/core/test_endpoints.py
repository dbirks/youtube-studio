"""Endpoint tests covering success, not found, invalid state, CLI, and seeding."""

import json
import subprocess
import sys
import time
import uuid
from pathlib import Path

from sqlalchemy import select
from tests.core.seed import seed_all

from studio.core.models import REVISION_STATES, Card, JobOutbox, Project, Revision


async def test_shell_home_projects_and_seed(core_client, core_settings, db_session):
    empty_shell = (await core_client.get("/api/shell")).json()
    assert empty_shell == {
        "badge": 0,
        "active_projects": [],
        "running_tasks": 0,
        "activity": [],
        "expectation": None,
    }

    empty_home = (await core_client.get("/api/home")).json()
    assert empty_home["ready"] is None
    assert empty_home["banners"] == []

    await seed_all(db_session, media_dir=core_settings.media_dir)
    await db_session.commit()

    # Verify every seeded project/candidate/proposal title starts with "Sample: "
    projects = (await db_session.execute(select(Project))).scalars().all()
    assert len(projects) == 5
    assert all(p.title.startswith("Sample: ") for p in projects)

    # Verify all 7 card kinds and all 8 revision states exist in seeded data
    card_kinds = set((await db_session.execute(select(Card.kind))).scalars().all())
    assert card_kinds == {
        "question",
        "candidate_gallery",
        "evidence",
        "change_to_approve",
        "work_row",
        "idea",
        "fallback",
    }
    rev_states = set((await db_session.execute(select(Revision.state))).scalars().all())
    assert rev_states == set(REVISION_STATES)

    shell = (await core_client.get("/api/shell")).json()
    assert shell["badge"] == 3  # question + change_to_approve + idea open
    assert shell["running_tasks"] == 3  # 2 running + 1 queued
    assert len(shell["active_projects"]) == 5

    home = (await core_client.get("/api/home")).json()
    assert home["ready"] is not None
    assert home["ready"]["project"]["title"] == "Sample: KV cache growth"
    assert len(home["ready"]["candidates"]) == 4
    assert len(home["questions"]) == 1
    assert len(home["ideas"]) == 1
    assert any(b["code"] == "sample_data" for b in home["banners"])

    proj_list = (await core_client.get("/api/projects")).json()
    assert len(proj_list) == 5

    proj_id = home["ready"]["project"]["id"]
    detail = await core_client.get(f"/api/projects/{proj_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["project"]["id"] == proj_id
    assert len(body["candidates"]) == 4

    rev_id = body["candidates"][0]["latest_ready_revision_id"]
    rev = await core_client.get(f"/api/revisions/{rev_id}")
    assert rev.status_code == 200
    rev_body = rev.json()
    assert rev_body["video_url"].startswith("/api/media/")
    assert len(rev_body["claims"]) == 2
    assert len(rev_body["remarks"]) == 2


async def test_not_found_and_publish_501(core_client):
    missing = str(uuid.uuid4())
    for path in (
        f"/api/projects/{missing}",
        f"/api/revisions/{missing}",
        f"/api/media/{missing}",
    ):
        resp = await core_client.get(path)
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "not_found"

    for method, path, payload in (
        ("POST", f"/api/projects/{missing}/more", {"note": "check"}),
        ("POST", f"/api/cards/{missing}/actions", {"intent": "answer", "args": {}}),
        ("POST", f"/api/tasks/{missing}/stop", None),
        ("POST", f"/api/tasks/{missing}/retry", None),
        ("POST", f"/api/revisions/{missing}/restore", {"as": "revision"}),
    ):
        resp = await core_client.request(method, path, json=payload)
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "not_found"

    # The publish endpoints exist now: a missing revision is a plain 404.
    assert (await core_client.get(f"/api/revisions/{missing}/publish")).status_code == 404
    assert (
        await core_client.put(f"/api/revisions/{missing}/publish", json={"fields": {}})
    ).status_code == 404
    assert (
        await core_client.post(f"/api/revisions/{missing}/approve", json={"intent_digest": "x"})
    ).status_code == 404


async def test_messages_pagination_create_and_more_tasks(core_client, db_session):
    seeded = await seed_all(db_session)
    await db_session.commit()
    p_kv = seeded["p_kv"]
    t_sweep, t_hunt, t_render = seeded["tasks"][1], seeded["tasks"][2], seeded["tasks"][0]

    # Create message (empty -> 422, missing project -> 404, valid -> 201 + outbox)
    bad = await core_client.post("/api/messages", json={"text": "   "})
    assert bad.status_code == 422
    not_found = await core_client.post(
        "/api/messages", json={"text": "hi", "project_id": str(uuid.uuid4())}
    )
    assert not_found.status_code == 404

    for i in range(3):
        res = await core_client.post(
            "/api/messages", json={"text": f"Owner note {i}", "project_id": str(p_kv.id)}
        )
        assert res.status_code == 201
        assert res.json()["role"] == "owner"

    page1 = (await core_client.get(f"/api/messages?project_id={p_kv.id}&limit=2")).json()
    assert len(page1["messages"]) == 2
    assert page1["has_more"] is True
    oldest_id = page1["messages"][0]["id"]

    page2 = (
        await core_client.get(f"/api/messages?project_id={p_kv.id}&before={oldest_id}&limit=5")
    ).json()
    assert len(page2["messages"]) >= 2
    assert page2["messages"][-1]["id"] != oldest_id

    # Invalid before cursor
    assert (await core_client.get("/api/messages?before=not-a-uuid")).status_code == 422
    assert (await core_client.get(f"/api/messages?before={uuid.uuid4()}")).status_code == 404

    # Request more
    assert (
        await core_client.post(f"/api/projects/{p_kv.id}/more", json={"note": " "})
    ).status_code == 422
    more = await core_client.post(f"/api/projects/{p_kv.id}/more", json={"note": "Add FP8 math"})
    assert more.status_code == 202
    assert "run_id" in more.json()

    # Task stop & retry state transitions
    stopped = await core_client.post(f"/api/tasks/{t_sweep.id}/stop")
    assert stopped.status_code == 200
    assert stopped.json()["state"] == "cancelled"
    assert (await core_client.post(f"/api/tasks/{t_sweep.id}/stop")).status_code == 409

    retried = await core_client.post(f"/api/tasks/{t_hunt.id}/retry")
    assert retried.status_code == 200
    assert retried.json()["state"] == "queued"
    assert (await core_client.post(f"/api/tasks/{t_render.id}/retry")).status_code == 409

    outbox_rows = (await db_session.execute(select(JobOutbox))).scalars().all()
    assert len(outbox_rows) >= 6


def test_cli_openapi_and_worker_role(database_url, tmp_path):
    res = subprocess.run(
        ["uv", "run", "studio", "openapi"],
        capture_output=True,
        text=True,
        check=True,
    )
    schema = json.loads(res.stdout)
    assert "/api/shell" in schema["paths"]
    assert "/api/events" in schema["paths"]

    worker = subprocess.Popen(
        [str(Path(sys.executable).with_name("studio")), "serve"],
        env={
            "PATH": subprocess.os.environ["PATH"],
            "STUDIO_ROLES": "worker",
            "STUDIO_DATABASE_URL": database_url,
            "STUDIO_MEDIA_DIR": str(tmp_path),
            "STUDIO_EXECUTOR_ID": "cli-role-test-worker",
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        # Worker-only roles run the worker in-process (no HTTP server); it
        # logs when the DBOS worker is up and stops cleanly on SIGTERM.
        started = False
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            line = worker.stdout.readline()
            if not line:
                break
            if "director worker started" in line:
                started = True
                break
        assert started, "worker-only `studio serve` did not start the worker"
    finally:
        worker.terminate()
        worker.wait(timeout=30)
    assert worker.returncode == 0, "worker-only serve should exit cleanly on SIGTERM"


def test_seed_cli(database_url, tmp_path):
    subprocess.run(
        [sys.executable, "-m", "tests.core.seed", "--reset"],
        env={
            "PATH": subprocess.os.environ["PATH"],
            "STUDIO_DATABASE_URL": database_url,
            "STUDIO_MEDIA_DIR": str(tmp_path / "seed_media"),
        },
        check=True,
    )
