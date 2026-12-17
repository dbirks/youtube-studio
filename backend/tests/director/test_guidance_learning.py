"""Learning guidance proposals from repeated remarks: counts, quotes, dedup, cap.

Covers the guarantees from ADR 0010: a wish needs 3 remarks from 2 projects or
a direct instruction; quotes must be verbatim in the stored remark; nothing is
proposed twice (also after Reject, unless 3 newer remarks arrive); at most 2
open proposals; and the write is exactly-once under SIGKILL and two workers.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from studio.director.db import get_sync_engine, utcnow
from studio.director.explore_steps import set_runtime_settings
from studio.director.guidance_learning import learn_guidance_proposals
from studio.director.schemas import (
    GuidanceGrouping,
    GuidanceWishEvidence,
    GuidanceWishGroup,
)

BACKEND_DIR = Path(__file__).resolve().parents[2]

TOO_FAST_GROUP_TEXT = "Speak the narration slowly and leave a pause between points."


@pytest.fixture
def runtime(database_url, director_settings):
    set_runtime_settings(director_settings)
    return director_settings


def _seed_project(eng, title: str) -> dict[str, str]:
    pid, cid, rid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    now = utcnow()
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project (id, slug, title, goal, state, status_line, needs_you, "
                "created_at, updated_at) "
                "VALUES (:id, :slug, :title, 'G', 'producing', '', false, :now, :now)"
            ),
            {"id": pid, "slug": f"p-{pid.hex[:8]}", "title": title, "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO candidate (id, project_id, title, idea, position) "
                "VALUES (:id, :pid, 'Video one', 'I', 0)"
            ),
            {"id": cid, "pid": pid},
        )
        conn.execute(
            text(
                "INSERT INTO revision (id, candidate_id, project_id, number, state, scenes) "
                "VALUES (:id, :cid, :pid, 1, 'ready', CAST(:scenes AS jsonb))"
            ),
            {
                "id": rid,
                "cid": cid,
                "pid": pid,
                "scenes": json.dumps(
                    [{"id": "s1", "title": "Scene", "start_ms": 0, "end_ms": 5000}]
                ),
            },
        )
    return {"project_id": str(pid), "candidate_id": str(cid), "revision_id": str(rid)}


def _seed_remark(
    eng, *, revision_id: str, text_: str, at_ms: int = 1000, created_at: datetime | None = None
) -> str:
    rid = uuid.uuid4()
    short = " ".join(text_.split()[:4])[:128]
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO remark (id, revision_id, capture_id, at_ms, text, short, panel, "
                "created_at) VALUES (:id, :rid, NULL, :at, :text, :short, NULL, :now)"
            ),
            {
                "id": rid,
                "rid": uuid.UUID(revision_id),
                "at": at_ms,
                "text": text_,
                "short": short,
                "now": created_at or utcnow(),
            },
        )
    return str(rid)


def _proposal_rows(eng) -> list[dict]:
    with eng.connect() as conn:
        return [
            dict(row)
            for row in conn.execute(
                text(
                    "SELECT id, kind, title, reason, diff_text, proposed_content, evidence, "
                    "state, created_at FROM guidance_proposal ORDER BY created_at, id"
                )
            ).mappings()
        ]


def _evidence_group(
    kind: str,
    wish: str,
    remarks: dict[str, str],
    *,
    title: str = "Slow the narration",
    text_: str = TOO_FAST_GROUP_TEXT,
    term: str = "",
    pronunciation: str = "",
    standing_instruction: bool = False,
    same_as: str = "",
) -> GuidanceWishGroup:
    return GuidanceWishGroup(
        wish=wish,
        kind=kind,
        title=title,
        text=text_,
        term=term,
        pronunciation=pronunciation,
        standing_instruction=standing_instruction,
        same_as=same_as,
        evidence=[
            GuidanceWishEvidence(remark_id=rid, quote=quote) for rid, quote in remarks.items()
        ],
    )


def _seed_three_too_fast(eng) -> dict[str, str]:
    """Three 'too fast' remarks in three projects plus one one-off remark."""
    p1 = _seed_project(eng, "First video")
    p2 = _seed_project(eng, "Second video")
    p3 = _seed_project(eng, "Third video")
    return {
        "p1": p1,
        "p2": p2,
        "p3": p3,
        "r1": _seed_remark(eng, revision_id=p1["revision_id"], text_="The narration is too fast."),
        "r2": _seed_remark(eng, revision_id=p2["revision_id"], text_="Slow the narration down."),
        "r3": _seed_remark(eng, revision_id=p3["revision_id"], text_="It is too fast again."),
        "one_off": _seed_remark(eng, revision_id=p1["revision_id"], text_="The intro felt long."),
    }


def _too_fast_group(ids: dict[str, str]) -> GuidanceWishGroup:
    # Each quote is a fragment of that remark's own stored text.
    return _evidence_group(
        "teaching_guide",
        "narration too fast",
        {
            ids["r1"]: "too fast",
            ids["r2"]: "slow the narration down",
            ids["r3"]: "too fast",
        },
    )


async def test_three_remarks_two_projects_propose_once(runtime, database_url):
    eng = get_sync_engine(database_url)
    ids = await asyncio.to_thread(_seed_three_too_fast, eng)
    result = await learn_guidance_proposals(
        "msg-1", grouping=GuidanceGrouping(groups=[_too_fast_group(ids)])
    )
    assert result["ok"] is True
    assert len(result["proposed"]) == 1
    assert result["skipped"] == []
    rows = _proposal_rows(eng)
    assert len(rows) == 1
    row = rows[0]
    assert row["state"] == "pending"
    assert row["kind"] == "teaching_guide"
    assert row["title"] == "Slow the narration"
    assert row["reason"] == "You asked for this 3 times in 3 projects, for example: 'too fast'"
    assert row["proposed_content"]["remark_ids"] == [ids["r1"], ids["r2"], ids["r3"]]
    evidence = row["evidence"]
    assert len(evidence) == 3
    quotes_by_rev = {item["revision_id"]: item["quote"] for item in evidence}
    assert quotes_by_rev == {
        ids["p1"]["revision_id"]: "too fast",
        ids["p2"]["revision_id"]: "slow the narration down",
        ids["p3"]["revision_id"]: "too fast",
    }
    assert all("at_ms" in item and "label" not in item for item in evidence)
    assert row["diff_text"].startswith("+ Speak the narration slowly")
    assert row["proposed_content"]["text"] == TOO_FAST_GROUP_TEXT
    assert row["proposed_content"]["wish_key"]

    # A second run (different trigger) must not propose the same wish twice.
    again = await learn_guidance_proposals(
        "msg-2", grouping=GuidanceGrouping(groups=[_too_fast_group(ids)])
    )
    assert again["proposed"] == []
    assert len(again["skipped"]) == 1
    assert "already" in again["skipped"][0]["reason"]
    assert len(_proposal_rows(eng)) == 1


async def test_counts_need_three_remarks_from_two_projects(runtime, database_url):
    eng = get_sync_engine(database_url)
    p1 = _seed_project(eng, "First video")
    p2 = _seed_project(eng, "Second video")

    def seed() -> dict[str, str]:
        return {
            "r1": _seed_remark(
                eng, revision_id=p1["revision_id"], text_="The narration is too fast."
            ),
            "r2": _seed_remark(
                eng, revision_id=p1["revision_id"], text_="Narration too fast again."
            ),
            "r3": _seed_remark(
                eng, revision_id=p2["revision_id"], text_="Slow the narration down."
            ),
        }

    ids = await asyncio.to_thread(seed)

    # Two remarks from two projects: not enough.
    two = GuidanceGrouping(
        groups=[
            _evidence_group(
                "teaching_guide",
                "narration too fast",
                {ids["r1"]: "too fast", ids["r3"]: "slow the narration"},
            )
        ]
    )
    res = await learn_guidance_proposals("msg-1", grouping=two)
    assert res["proposed"] == []
    assert "2 remark(s) from 2 project(s)" in res["skipped"][0]["reason"]

    # Three remarks but all from one project: still not enough.
    one_project = GuidanceGrouping(
        groups=[
            _evidence_group(
                "teaching_guide",
                "narration too fast",
                {ids["r1"]: "too fast", ids["r2"]: "too fast"},
            )
        ]
    )
    res = await learn_guidance_proposals("msg-2", grouping=one_project)
    assert res["proposed"] == []
    assert "from 1 project(s)" in res["skipped"][0]["reason"]

    # Three remarks from two projects: proposed.
    res = await learn_guidance_proposals(
        "msg-3",
        grouping=GuidanceGrouping(
            groups=[
                _evidence_group(
                    "teaching_guide",
                    "narration too fast",
                    {ids["r1"]: "too fast", ids["r2"]: "too fast", ids["r3"]: "slow the narration"},
                )
            ]
        ),
    )
    assert len(res["proposed"]) == 1
    assert res["proposed"][0]["reason"] == (
        "You asked for this 3 times in 2 projects, for example: 'too fast'"
    )


async def test_direct_instruction_one_remark_suffices(runtime, database_url):
    eng = get_sync_engine(database_url)
    p1 = _seed_project(eng, "First video")
    body = "From now on, always end every script with a short summary."
    rid = _seed_remark(eng, revision_id=p1["revision_id"], text_=body)
    group = _evidence_group(
        "teaching_guide",
        "end with a summary",
        {rid: body},
        title="End scripts with a summary",
        text_="End every script with a short summary.",
        standing_instruction=True,
    )
    result = await learn_guidance_proposals("msg-1", grouping=GuidanceGrouping(groups=[group]))
    assert len(result["proposed"]) == 1
    assert result["proposed"][0]["reason"] == f"Direct instruction you gave: '{body}'"

    # A remark without a directive phrase and alone is left alone.
    p2 = _seed_project(eng, "Second video")
    other = _seed_remark(eng, revision_id=p2["revision_id"], text_="The intro felt long.")
    res = await learn_guidance_proposals(
        "msg-2",
        grouping=GuidanceGrouping(
            groups=[
                _evidence_group(
                    "teaching_guide",
                    "shorter intros",
                    {other: "intro felt long"},
                    title="Shorter intros",
                    text_="Keep intros short.",
                )
            ]
        ),
    )
    assert res["proposed"] == []
    assert "needs 3 from 2 projects" in res["skipped"][0]["reason"]


async def test_quotes_must_really_be_in_the_stored_remark(runtime, database_url):
    eng = get_sync_engine(database_url)
    ids = await asyncio.to_thread(_seed_three_too_fast, eng)
    # One fabricated quote that is not in any stored remark.
    fake = GuidanceGrouping(
        groups=[
            _evidence_group(
                "teaching_guide",
                "narration too fast",
                {
                    ids["r1"]: "too fast",
                    ids["r2"]: "slow the narration down",
                    ids["r3"]: "the pacing drags badly",
                },
            )
        ]
    )
    res = await learn_guidance_proposals("msg-1", grouping=fake)
    # The fabricated quote drops the group below three verified remarks.
    assert res["proposed"] == []
    assert "2 remark(s)" in res["skipped"][0]["reason"]

    good = GuidanceGrouping(
        groups=[
            _evidence_group(
                "teaching_guide",
                "narration too fast",
                {
                    ids["r1"]: "too fast",
                    ids["r2"]: "slow the narration down",
                    ids["r3"]: "the pacing drags badly",
                },
            )
        ]
    )
    res = await learn_guidance_proposals("msg-2", grouping=good)
    assert res["proposed"] == []  # same fabricated quote, still only two verified

    # Unknown remark ids are dropped too.
    unknown = GuidanceGrouping(
        groups=[
            _evidence_group(
                "teaching_guide",
                "narration too fast",
                {str(uuid.uuid4()): "too fast", ids["r1"]: "too fast", ids["r2"]: "too fast"},
            )
        ]
    )
    res = await learn_guidance_proposals("msg-3", grouping=unknown)
    assert res["proposed"] == []
    assert len(_proposal_rows(eng)) == 0


async def test_pronunciation_correction_goes_to_glossary(runtime, database_url):
    eng = get_sync_engine(database_url)
    p1 = _seed_project(eng, "First video")
    body = "By the way, vLLM is said 'vee L L M', not vulture."
    rid = _seed_remark(eng, revision_id=p1["revision_id"], text_=body)
    group = GuidanceWishGroup(
        wish="how to say vLLM",
        kind="pronunciation_glossary",
        title="How to say vLLM",
        term="vLLM",
        pronunciation="vee L L M",
        evidence=[GuidanceWishEvidence(remark_id=rid, quote="is said 'vee L L M'")],
    )
    result = await learn_guidance_proposals("msg-1", grouping=GuidanceGrouping(groups=[group]))
    assert len(result["proposed"]) == 1
    assert result["proposed"][0]["kind"] == "pronunciation_glossary"
    row = _proposal_rows(eng)[0]
    assert row["proposed_content"]["term"] == "vLLM"
    assert row["proposed_content"]["pronunciation"] == "vee L L M"
    assert row["diff_text"] == "+ vLLM: vee L L M"
    assert result["proposed"][0]["reason"].startswith("Pronunciation correction you gave:")

    # A glossary group without term/pronunciation is skipped.
    incomplete = GuidanceGrouping(
        groups=[
            GuidanceWishGroup(
                wish="how to say vLLM",
                kind="pronunciation_glossary",
                title="How to say vLLM",
                evidence=[GuidanceWishEvidence(remark_id=rid, quote="is said")],
            )
        ]
    )
    res = await learn_guidance_proposals("msg-2", grouping=incomplete)
    assert res["proposed"] == []
    assert "missing" in res["skipped"][0]["reason"]


async def test_rejected_returns_only_with_three_newer_remarks(runtime, database_url):
    eng = get_sync_engine(database_url)
    ids = await asyncio.to_thread(_seed_three_too_fast, eng)
    result = await learn_guidance_proposals(
        "msg-1", grouping=GuidanceGrouping(groups=[_too_fast_group(ids)])
    )
    assert len(result["proposed"]) == 1
    proposal_id = result["proposed"][0]["id"]

    with eng.begin() as conn:
        conn.execute(
            text(
                "UPDATE guidance_proposal SET state = 'rejected', resolved_at = :now WHERE id = :id"
            ),
            {"id": uuid.UUID(proposal_id), "now": utcnow()},
        )

    # Same remarks again: the rejected proposal does not come back.
    res = await learn_guidance_proposals(
        "msg-2", grouping=GuidanceGrouping(groups=[_too_fast_group(ids)])
    )
    assert res["proposed"] == []
    assert "rejected before" in res["skipped"][0]["reason"]
    assert len(_proposal_rows(eng)) == 1

    # Three newer remarks: it returns, and says so.
    p1, p2, p3 = ids["p1"], ids["p2"], ids["p3"]
    newer = {
        "r1": _seed_remark(
            eng,
            revision_id=p1["revision_id"],
            text_="The narration is too fast again.",
            created_at=datetime.now(UTC) + timedelta(minutes=5),
        ),
        "r2": _seed_remark(
            eng,
            revision_id=p2["revision_id"],
            text_="Still too fast for me.",
            created_at=datetime.now(UTC) + timedelta(minutes=6),
        ),
        "r3": _seed_remark(
            eng,
            revision_id=p3["revision_id"],
            text_="Slow it, too fast.",
            created_at=datetime.now(UTC) + timedelta(minutes=7),
        ),
    }
    group = GuidanceGrouping(
        groups=[
            _evidence_group(
                "teaching_guide",
                "narration too fast",
                {
                    newer["r1"]: "too fast",
                    newer["r2"]: "too fast",
                    newer["r3"]: "too fast",
                },
            )
        ]
    )
    res = await learn_guidance_proposals("msg-3", grouping=group)
    assert len(res["proposed"]) == 1
    assert res["proposed"][0]["reason"].startswith(
        "You rejected this before; since then you've asked 3 more times."
    )
    rows = _proposal_rows(eng)
    assert len(rows) == 2
    assert rows[1]["id"] != rows[0]["id"]
    assert rows[1]["state"] == "pending"


async def test_max_two_open_proposals(runtime, database_url):
    eng = get_sync_engine(database_url)
    projects = [_seed_project(eng, f"Video {i}") for i in range(3)]
    wishes = [
        ("alpha", "p0", "p1", "Narration too fast.", "Slow the narration down."),
        ("beta", "p1", "p2", "Labels are missing.", "Put labels on the diagram."),
        ("gamma", "p0", "p2", "Numbers need units.", "Add units to the numbers."),
    ]
    ids: dict[str, dict[str, str]] = {}
    for name, pa, pb, text_a, text_b in wishes:
        ids[name] = {
            "a": _seed_remark(eng, revision_id=projects[int(pa[1])]["revision_id"], text_=text_a),
            "b": _seed_remark(eng, revision_id=projects[int(pb[1])]["revision_id"], text_=text_b),
            "c": _seed_remark(
                eng,
                revision_id=projects[0]["revision_id"],
                text_=text_a,
            ),
        }
    fragments = {
        "Narration too fast.": "too fast",
        "Slow the narration down.": "slow the narration down",
        "Labels are missing.": "labels are missing",
        "Put labels on the diagram.": "labels on the diagram",
        "Numbers need units.": "units",
        "Add units to the numbers.": "add units",
    }
    groups = []
    for name, _pa, _pb, text_a, text_b in wishes:
        groups.append(
            _evidence_group(
                "teaching_guide",
                name,
                {
                    ids[name]["a"]: fragments[text_a],
                    ids[name]["b"]: fragments[text_b],
                    ids[name]["c"]: fragments[text_a],
                },
                title=name.title(),
                text_=f"Guide text for {name}.",
            )
        )
    result = await learn_guidance_proposals("msg-1", grouping=GuidanceGrouping(groups=groups))
    assert len(result["proposed"]) == 2
    assert len(result["skipped"]) == 1
    assert "at most 2 open proposals" in result["skipped"][0]["reason"]

    # Resolve one proposal: the waiting wish gets its turn on the next run.
    resolved_id = result["proposed"][0]["id"]
    with eng.begin() as conn:
        conn.execute(
            text(
                "UPDATE guidance_proposal SET state = 'rejected', resolved_at = :now WHERE id = :id"
            ),
            {"id": uuid.UUID(resolved_id), "now": utcnow()},
        )
    result = await learn_guidance_proposals("msg-2", grouping=GuidanceGrouping(groups=groups))
    assert len(result["proposed"]) == 1
    assert len(_proposal_rows(eng)) == 3


def _grouping_file(tmp_path: Path, groups: list[dict]) -> Path:
    path = tmp_path / "grouping.json"
    path.write_text(json.dumps({"groups": groups}))
    return path


def _spawn_runner(
    *,
    database_url: str,
    media_dir: Path,
    hook_dir: Path,
    trigger: str,
    grouping_file: Path,
    pause_step: str,
) -> subprocess.Popen:
    env = os.environ.copy()
    env.update(
        {
            "STUDIO_DATABASE_URL": database_url,
            "STUDIO_MEDIA_DIR": str(media_dir),
            "STUDIO_DIRECTOR_HOOK_DIR": str(hook_dir),
            "STUDIO_DIRECTOR_PAUSE_STEP": pause_step,
            "GUIDANCE_TRIGGER": trigger,
            "GUIDANCE_GROUPING_FILE": str(grouping_file),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    log_path = hook_dir / f"runner-{trigger}.log"
    fh = open(log_path, "wb")  # noqa: SIM115 - closed by the caller
    proc = subprocess.Popen(
        [sys.executable, "-c", "from tests.director.guidance_crash_runner import main; main()"],
        cwd=BACKEND_DIR,
        env=env,
        stdout=fh,
        stderr=subprocess.STDOUT,
    )
    proc._test_log_fh = fh  # type: ignore[attr-defined]
    proc._test_log_path = log_path  # type: ignore[attr-defined]
    return proc


def _wait_marker(hook_dir: Path, name: str, proc: subprocess.Popen, timeout_s: float = 30.0):
    safe = name.replace("/", "_").replace(":", "_")
    target = hook_dir / f"{safe}.json"
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if target.is_file():
            return json.loads(target.read_text(encoding="utf-8"))
        if proc.poll() is not None:
            raise RuntimeError(_proc_log(proc, "exited unexpectedly"))
        time.sleep(0.05)
    raise TimeoutError(_proc_log(proc, "marker not seen in time"))


def _proc_log(proc: subprocess.Popen, why: str) -> str:
    log = Path(proc._test_log_path).read_text(encoding="utf-8", errors="replace")  # noqa: ASYNC240
    return f"runner {why} ({proc.returncode}):\n{log}"


def _runner_group(rids: dict[str, str]) -> list[dict]:
    return [
        {
            "wish": "narration too fast",
            "kind": "teaching_guide",
            "title": "Slow the narration",
            "text": TOO_FAST_GROUP_TEXT,
            "evidence": [
                {"remark_id": rids["r1"], "quote": "too fast"},
                {"remark_id": rids["r2"], "quote": "slow the narration down"},
                {"remark_id": rids["r3"], "quote": "too fast"},
            ],
        }
    ]


async def test_sigkill_inside_the_write_never_duplicates(runtime, database_url, tmp_path):
    eng = get_sync_engine(database_url)
    ids = await asyncio.to_thread(_seed_three_too_fast, eng)
    groups = _runner_group(ids)
    grouping_file = _grouping_file(tmp_path, groups)
    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir()

    # Kill the runner inside the write transaction (after the effect-key insert).
    proc = _spawn_runner(
        database_url=database_url,
        media_dir=tmp_path / "media",
        hook_dir=hook_dir,
        trigger="kill-msg",
        grouping_file=grouping_file,
        pause_step="guidance.before_write",
    )
    try:
        _wait_marker(hook_dir, "paused:guidance.before_write", proc)
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=10)
    finally:
        proc._test_log_fh.close()  # type: ignore[attr-defined]
    assert len(_proposal_rows(eng)) == 0  # the killed transaction rolled back

    # Restart with the release file: the same trigger completes exactly once.
    (hook_dir / "release_guidance.before_write").write_text("")
    proc = _spawn_runner(
        database_url=database_url,
        media_dir=tmp_path / "media",
        hook_dir=hook_dir,
        trigger="kill-msg",
        grouping_file=grouping_file,
        pause_step="guidance.before_write",
    )
    try:
        proc.wait(timeout=60)
        assert proc.returncode == 0, _proc_log(proc, "failed")
    finally:
        proc._test_log_fh.close()  # type: ignore[attr-defined]
    assert len(_proposal_rows(eng)) == 1

    # A second worker with the same trigger: the effect ledger returns the result.
    proc = _spawn_runner(
        database_url=database_url,
        media_dir=tmp_path / "media",
        hook_dir=hook_dir,
        trigger="kill-msg",
        grouping_file=grouping_file,
        pause_step="",
    )
    try:
        proc.wait(timeout=60)
        assert proc.returncode == 0, _proc_log(proc, "failed")
    finally:
        proc._test_log_fh.close()  # type: ignore[attr-defined]
    assert len(_proposal_rows(eng)) == 1


async def test_two_workers_race_exactly_once(runtime, database_url, tmp_path):
    eng = get_sync_engine(database_url)
    ids = await asyncio.to_thread(_seed_three_too_fast, eng)
    groups = _runner_group(ids)
    grouping_file = _grouping_file(tmp_path, groups)
    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir()

    def run(trigger: str) -> None:
        proc = _spawn_runner(
            database_url=database_url,
            media_dir=tmp_path / "media",
            hook_dir=hook_dir,
            trigger=trigger,
            grouping_file=grouping_file,
            pause_step="",
        )
        try:
            proc.wait(timeout=60)
            assert proc.returncode == 0, _proc_log(proc, "failed")
        finally:
            proc._test_log_fh.close()  # type: ignore[attr-defined]

    # Two workers, the same fresh trigger: the effect ledger runs the write once.
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run, "race-same"), pool.submit(run, "race-same")]
        for future in futures:
            future.result()
    assert len(_proposal_rows(eng)) == 1

    # Two workers, two fresh triggers, same wish: the open-proposal dedup holds.
    # In-process race: two threads on two connections hit the same DB-level
    # guarantees (advisory lock + open dedup) as two processes would.
    grouping = GuidanceGrouping.model_validate(json.loads(grouping_file.read_text()))

    def run_in_process(trigger: str) -> None:
        asyncio.run(learn_guidance_proposals(trigger, grouping=grouping))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run_in_process, "race-x"), pool.submit(run_in_process, "race-y")]
        for future in futures:
            future.result()
    assert len(_proposal_rows(eng)) == 1


def _reject(eng, proposal_id: str) -> None:
    with eng.begin() as conn:
        conn.execute(
            text(
                "UPDATE guidance_proposal SET state = 'rejected', resolved_at = :now WHERE id = :id"
            ),
            {"id": uuid.UUID(proposal_id), "now": utcnow()},
        )


def _accept(eng, proposal_id: str) -> None:
    with eng.begin() as conn:
        conn.execute(
            text(
                "UPDATE guidance_proposal SET state = 'accepted', resolved_at = :now WHERE id = :id"
            ),
            {"id": uuid.UUID(proposal_id), "now": utcnow()},
        )


async def test_same_remarks_other_phrase_after_reject_not_proposed(runtime, database_url):
    eng = get_sync_engine(database_url)
    ids = await asyncio.to_thread(_seed_three_too_fast, eng)
    result = await learn_guidance_proposals(
        "msg-1", grouping=GuidanceGrouping(groups=[_too_fast_group(ids)])
    )
    _reject(eng, result["proposed"][0]["id"])

    # Same remarks, other words: still a twin, and no newer remark arrived.
    other = _evidence_group(
        "teaching_guide",
        "slow the narration for easy following",
        {
            ids["r1"]: "too fast",
            ids["r2"]: "slow the narration down",
            ids["r3"]: "too fast",
        },
        title="Slow down the narration",
    )
    res = await learn_guidance_proposals("msg-2", grouping=GuidanceGrouping(groups=[other]))
    assert res["proposed"] == []
    assert "rejected before" in res["skipped"][0]["reason"]
    assert len(_proposal_rows(eng)) == 1


async def test_pending_twin_by_remark_id_not_proposed_twice(runtime, database_url):
    eng = get_sync_engine(database_url)
    ids = await asyncio.to_thread(_seed_three_too_fast, eng)
    await learn_guidance_proposals(
        "msg-1", grouping=GuidanceGrouping(groups=[_too_fast_group(ids)])
    )
    other = _evidence_group(
        "teaching_guide",
        "narration pacing",
        {
            ids["r1"]: "too fast",
            ids["r2"]: "slow the narration down",
            ids["r3"]: "too fast",
        },
        title="Fix narration pacing",
    )
    res = await learn_guidance_proposals("msg-2", grouping=GuidanceGrouping(groups=[other]))
    assert res["proposed"] == []
    assert "already" in res["skipped"][0]["reason"]
    assert len(_proposal_rows(eng)) == 1


async def test_other_phrase_three_newer_remarks_returns_once_and_says_so(runtime, database_url):
    eng = get_sync_engine(database_url)
    ids = await asyncio.to_thread(_seed_three_too_fast, eng)
    result = await learn_guidance_proposals(
        "msg-1", grouping=GuidanceGrouping(groups=[_too_fast_group(ids)])
    )
    proposal_id = result["proposed"][0]["id"]
    _reject(eng, proposal_id)

    p1, p2, p3 = ids["p1"], ids["p2"], ids["p3"]
    later = datetime.now(UTC) + timedelta(minutes=5)
    newer = {
        "r1": _seed_remark(
            eng,
            revision_id=p1["revision_id"],
            text_="Please make the narration easier to follow.",
            created_at=later,
        ),
        "r2": _seed_remark(
            eng,
            revision_id=p2["revision_id"],
            text_="The voice is hard to keep up with.",
            created_at=later + timedelta(minutes=1),
        ),
        "r3": _seed_remark(
            eng,
            revision_id=p3["revision_id"],
            text_="Slow the voice, please.",
            created_at=later + timedelta(minutes=2),
        ),
    }
    # Other words, new remark ids: the model links them via same_as.
    group = _evidence_group(
        "teaching_guide",
        "narration easier to follow",
        {
            newer["r1"]: "easier to follow",
            newer["r2"]: "hard to keep up with",
            newer["r3"]: "slow the voice",
        },
        title="Make the narration easier to follow",
        same_as=proposal_id,
    )
    res = await learn_guidance_proposals("msg-2", grouping=GuidanceGrouping(groups=[group]))
    assert len(res["proposed"]) == 1
    assert res["proposed"][0]["reason"].startswith(
        "You rejected this before; since then you've asked 3 more times."
    )
    rows = _proposal_rows(eng)
    assert len(rows) == 2
    assert rows[1]["id"] != proposal_id


async def test_same_as_id_only_accepted_when_it_exists(runtime, database_url):
    eng = get_sync_engine(database_url)
    ids = await asyncio.to_thread(_seed_three_too_fast, eng)
    other = _evidence_group(
        "teaching_guide",
        "narration pacing",
        {
            ids["r1"]: "too fast",
            ids["r2"]: "slow the narration down",
            ids["r3"]: "too fast",
        },
        title="Fix narration pacing",
        same_as=str(uuid.uuid4()),  # does not exist: ignored, not treated as a twin
    )
    res = await learn_guidance_proposals("msg-1", grouping=GuidanceGrouping(groups=[other]))
    assert len(res["proposed"]) == 1
    assert len(_proposal_rows(eng)) == 1


async def test_accepted_wish_in_other_words_not_proposed(runtime, database_url):
    eng = get_sync_engine(database_url)
    ids = await asyncio.to_thread(_seed_three_too_fast, eng)
    result = await learn_guidance_proposals(
        "msg-1", grouping=GuidanceGrouping(groups=[_too_fast_group(ids)])
    )
    _accept(eng, result["proposed"][0]["id"])

    p1, p2 = ids["p1"], ids["p2"]
    new_remarks = {
        "a": _seed_remark(
            eng, revision_id=p1["revision_id"], text_="The speaking rate is hard to follow."
        ),
        "b": _seed_remark(eng, revision_id=p2["revision_id"], text_="Slow the speaking rate."),
        "c": _seed_remark(
            eng, revision_id=p1["revision_id"], text_="Hard to keep up with the speaking rate."
        ),
    }
    group = _evidence_group(
        "teaching_guide",
        "speaking rate",
        {
            new_remarks["a"]: "hard to follow",
            new_remarks["b"]: "slow the speaking rate",
            new_remarks["c"]: "hard to keep up with",
        },
        title="Slow the speaking rate",
        same_as=result["proposed"][0]["id"],
    )
    res = await learn_guidance_proposals("msg-2", grouping=GuidanceGrouping(groups=[group]))
    assert res["proposed"] == []
    assert "already in the guidance" in res["skipped"][0]["reason"]
    assert len(_proposal_rows(eng)) == 1


async def test_standing_instruction_needs_both_mark_and_words(runtime, database_url):
    eng = get_sync_engine(database_url)
    p1 = _seed_project(eng, "First video")
    p2 = _seed_project(eng, "Second video")

    # (a) The model marks a standing instruction, but the words are not there.
    r1 = _seed_remark(
        eng, revision_id=p1["revision_id"], text_="Repeat the same point three times."
    )
    group = _evidence_group(
        "teaching_guide",
        "repeat points",
        {r1: "repeat the same point"},
        title="Repeat points",
        standing_instruction=True,
    )
    res = await learn_guidance_proposals("msg-1", grouping=GuidanceGrouping(groups=[group]))
    assert res["proposed"] == []
    assert "needs 3 from 2 projects" in res["skipped"][0]["reason"]

    # (b) The words are there, but the model did not mark a standing instruction.
    body = "From now on, always end every script with a short summary."
    r2 = _seed_remark(eng, revision_id=p2["revision_id"], text_=body)
    group = _evidence_group(
        "teaching_guide",
        "end with a summary",
        {r2: body},
        title="End scripts with a summary",
        text_="End every script with a short summary.",
    )
    res = await learn_guidance_proposals("msg-2", grouping=GuidanceGrouping(groups=[group]))
    assert res["proposed"] == []
    assert "needs 3 from 2 projects" in res["skipped"][0]["reason"]

    # (c) "no more than three labels" describes a quantity, not an instruction.
    r3 = _seed_remark(
        eng, revision_id=p1["revision_id"], text_="There are no more than three labels per diagram."
    )
    group = _evidence_group(
        "visual_guide",
        "at most three labels",
        {r3: "no more than three labels"},
        title="At most three labels",
        text_="Use at most three labels per diagram.",
        standing_instruction=True,
    )
    res = await learn_guidance_proposals("msg-3", grouping=GuidanceGrouping(groups=[group]))
    assert res["proposed"] == []
    assert "needs 3 from 2 projects" in res["skipped"][0]["reason"]

    # (d) Both the mark and the words: proposed as a direct instruction.
    r4 = _seed_remark(
        eng, revision_id=p2["revision_id"], text_="Never again show me a wall of text."
    )
    group = _evidence_group(
        "teaching_guide",
        "no walls of text",
        {r4: "never again"},
        title="No walls of text",
        text_="Never show a wall of text.",
        standing_instruction=True,
    )
    res = await learn_guidance_proposals("msg-4", grouping=GuidanceGrouping(groups=[group]))
    assert len(res["proposed"]) == 1
    assert res["proposed"][0]["reason"] == (
        "Direct instruction you gave: 'Never again show me a wall of text.'"
    )


async def test_glossary_twin_by_term_case_insensitive(runtime, database_url):
    eng = get_sync_engine(database_url)
    p1 = _seed_project(eng, "First video")
    body = "By the way, vLLM is said 'vee L L M', not vulture."
    rid = _seed_remark(eng, revision_id=p1["revision_id"], text_=body)
    group = GuidanceWishGroup(
        wish="how to say vLLM",
        kind="pronunciation_glossary",
        title="Say vLLM",
        term="vLLM",
        pronunciation="vee L L M",
        evidence=[GuidanceWishEvidence(remark_id=rid, quote="is said")],
    )
    result = await learn_guidance_proposals("msg-1", grouping=GuidanceGrouping(groups=[group]))
    _reject(eng, result["proposed"][0]["id"])

    p2 = _seed_project(eng, "Second video")
    rid2 = _seed_remark(
        eng,
        revision_id=p2["revision_id"],
        text_="How should I pronounce vllm? It is said vee L L M.",
    )
    group2 = GuidanceWishGroup(
        wish="vllm pronunciation",
        kind="pronunciation_glossary",
        title="Pronounce vllm",
        term="vllm",
        pronunciation="vee L L M",
        evidence=[GuidanceWishEvidence(remark_id=rid2, quote="pronounce vllm")],
    )
    res = await learn_guidance_proposals("msg-2", grouping=GuidanceGrouping(groups=[group2]))
    assert res["proposed"] == []
    assert "rejected before" in res["skipped"][0]["reason"]
    assert len(_proposal_rows(eng)) == 1
