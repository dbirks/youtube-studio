"""Store repairs A/B tests: claim handover proof and the publish_claim table.

Repair A: a claim held by a *different* operation is handed over only when
the old operation's persisted state proves it is final-failed, carries no
video id, and never opened a session or sent a byte. Every other case keeps
the claim with an explanatory error — including two processes taking over
at the same moment (exactly one winner).

Repair B: claims live in ``publish_claim`` (migration 0004), not in
``publish_operation``; ``publish_operation`` carries real lease holder /
lease expiry / version / state-document columns.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from tests.publish.test_pg_store import _sql, pg_dsn, pg_rows, pg_store  # noqa: F401

from conftest import approve
from studio.publish import JsonFileStore, PublishError
from studio.publish.errors import ClaimConflict
from studio.publish.pg_store import PostgresOperationStore

RENDER = "f" * 64
CHANNEL = "UC1"
OLD_DIGEST = "a" * 64
NEW_DIGEST = "b" * 64


# --- repair A: the proof rule, in-process -----------------------------------


def _pg_claim(store: PostgresOperationStore, digest: str, op: str) -> None:
    store.claim(digest, op, channel_id=CHANNEL, render_sha256=RENDER)


def test_a_failed_upload_that_sent_nothing_does_not_block_a_corrected_title(
    pg_dsn,  # noqa: F811
    pg_store,  # noqa: F811
):
    store = pg_store
    assert store.acquire_lease("review-op1", "h1")
    _pg_claim(store, OLD_DIGEST, "review-op1")
    store.save("review-op1", {"state": "failed", "error": "title rejected", "video_id": None})
    store.release_lease("review-op1", "h1")
    # The owner fixes the title and approves again: a new digest, a new operation.
    assert store.acquire_lease("review-op2", "h2")
    _pg_claim(store, NEW_DIGEST, "review-op2")
    # The render claim now belongs to the corrected operation, with no video.
    from studio.publish.pg_store import render_row_id

    rows = _sql(
        pg_dsn,
        "SELECT operation_id, video_id, completed FROM publish_claim WHERE id = %s",
        (render_row_id(CHANNEL, RENDER),),
    )
    assert rows[0][0] == "review-op2"
    assert rows[0][1] is None and rows[0][2] is False


@pytest.mark.parametrize(
    "old_doc",
    [
        pytest.param({"state": "failed", "video_id": "fakevid1"}, id="has_video_id"),
        pytest.param({"state": "failed", "session_uri": "http://x/s"}, id="opened_session"),
        pytest.param({"state": "failed", "received_bytes": 4096}, id="sent_bytes"),
        pytest.param({"state": "failed", "all_bytes_sent": True}, id="all_bytes_sent"),
        pytest.param({"state": "needs_attention", "video_id": None}, id="not_final_failed"),
        pytest.param({"state": "uploading", "video_id": None}, id="still_running"),
        pytest.param({"state": "complete", "video_id": "fakevid1"}, id="completed"),
    ],
)
def test_pg_claim_is_kept_unless_the_old_operation_is_provably_untouched(
    pg_store,  # noqa: F811
    old_doc,  # noqa: F811
):
    store = pg_store
    assert store.acquire_lease("old-op", "h1")
    _pg_claim(store, OLD_DIGEST, "old-op")
    store.save("old-op", old_doc)
    store.release_lease("old-op", "h1")
    assert store.acquire_lease("new-op", "h2")
    with pytest.raises(ClaimConflict) as conf:
        _pg_claim(store, NEW_DIGEST, "new-op")
    # The refusal explains why the claim is kept.
    assert "old-op" in str(conf.value)
    assert "provably untouched" in str(conf.value)
    store.release_lease("new-op", "h2")


def test_pg_claim_is_kept_when_the_old_operation_never_saved_state(pg_store):  # noqa: F811
    store = pg_store
    assert store.acquire_lease("old-op", "h1")
    _pg_claim(store, OLD_DIGEST, "old-op")
    # No save: there is no state document to prove anything.
    store.release_lease("old-op", "h1")
    assert store.acquire_lease("new-op", "h2")
    with pytest.raises(ClaimConflict):
        _pg_claim(store, NEW_DIGEST, "new-op")
    store.release_lease("new-op", "h2")


def _json_setup(directory: Path, old_doc: dict | None) -> JsonFileStore:
    store = JsonFileStore(directory)
    store.claim(OLD_DIGEST, "old-op", channel_id=CHANNEL, render_sha256=RENDER)
    if old_doc is not None:
        store.save("old-op", old_doc)
    return store


def test_json_claim_hands_over_only_on_proof_of_no_remote_effect(tmp_path):
    directory = tmp_path / "store"
    # Untouched final failure: the corrected title may proceed.
    store = _json_setup(directory, {"state": "failed", "video_id": None})
    record = store.claim(NEW_DIGEST, "new-op", channel_id=CHANNEL, render_sha256=RENDER)
    assert record["operation_id"] == "new-op"
    # A new store instance sees the handed-over claim.
    again = JsonFileStore(directory)
    record = again.claim(NEW_DIGEST, "new-op", channel_id=CHANNEL, render_sha256=RENDER)
    assert record["operation_id"] == "new-op"


@pytest.mark.parametrize(
    "old_doc",
    [
        pytest.param({"state": "failed", "video_id": "fakevid1"}, id="has_video_id"),
        pytest.param({"state": "failed", "session_uri": "http://x/s"}, id="opened_session"),
        pytest.param({"state": "failed", "received_bytes": 1}, id="sent_bytes"),
        pytest.param({"state": "needs_attention"}, id="not_final_failed"),
        pytest.param({"state": "uploading"}, id="still_running"),
        pytest.param(None, id="never_saved"),
    ],
)
def test_json_claim_is_kept_unless_provably_untouched(tmp_path, old_doc):
    store = _json_setup(tmp_path / "store", old_doc)
    with pytest.raises(ClaimConflict) as conf:
        store.claim(NEW_DIGEST, "new-op", channel_id=CHANNEL, render_sha256=RENDER)
    assert "old-op" in str(conf.value)
    assert "provably untouched" in str(conf.value)


def test_json_corrupt_old_state_is_not_proof(tmp_path):
    directory = tmp_path / "store"
    store = _json_setup(directory, {"state": "failed"})
    # The old operation's state file is half-written: not proof of anything.
    (directory / "old-op.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ClaimConflict):
        store.claim(NEW_DIGEST, "new-op", channel_id=CHANNEL, render_sha256=RENDER)
    # ... and the corrupt file must not brick the claim either: the claim is
    # simply kept for the old operation.
    with pytest.raises(PublishError):
        store.load("old-op")


# --- repair A: two processes taking over at the same moment ------------------

_RACE_PG = """
import sys, uuid
from studio.publish.pg_store import PostgresOperationStore
from studio.publish.errors import ClaimConflict
dsn, project_id, revision_id, op_id, digest, channel, render = sys.argv[1:8]
store = PostgresOperationStore(dsn, project_id=uuid.UUID(project_id),
                               revision_id=uuid.UUID(revision_id))
try:
    store.claim(digest, op_id, fresh=True, channel_id=channel, render_sha256=render)
except ClaimConflict:
    sys.exit(4)
sys.exit(0)
"""

_RACE_JSON = """
import sys
from studio.publish import JsonFileStore
from studio.publish.errors import ClaimConflict
directory, op_id, digest, channel, render = sys.argv[1:6]
store = JsonFileStore(directory)
try:
    store.claim(digest, op_id, fresh=True, channel_id=channel, render_sha256=render)
except ClaimConflict:
    sys.exit(4)
sys.exit(0)
"""


def _spawn(script: str, args: list[str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-c", script, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(Path(__file__).resolve().parents[2]),
    )


def test_two_processes_taking_over_a_failed_claim_simultaneously(
    pg_dsn,  # noqa: F811
    pg_rows,  # noqa: F811
    tmp_path,  # noqa: F811
):
    # The old operation failed in a final state without sending anything; two
    # processes race to take the render claim over. Exactly one may win.
    setup = PostgresOperationStore(
        pg_dsn, project_id=pg_rows.project_id, revision_id=pg_rows.revision_id
    )
    assert setup.acquire_lease("old-op", "h1")
    _pg_claim(setup, OLD_DIGEST, "old-op")
    setup.save("old-op", {"state": "failed", "video_id": None})
    setup.release_lease("old-op", "h1")
    setup.close()
    p1 = _spawn(
        _RACE_PG,
        [
            pg_dsn,
            str(pg_rows.project_id),
            str(pg_rows.revision_id),
            "race-a",
            NEW_DIGEST,
            CHANNEL,
            RENDER,
        ],
    )
    p2 = _spawn(
        _RACE_PG,
        [
            pg_dsn,
            str(pg_rows.project_id),
            str(pg_rows.revision_id),
            "race-b",
            "c" * 64,
            CHANNEL,
            RENDER,
        ],
    )
    out1, err1 = p1.communicate(timeout=60)
    out2, err2 = p2.communicate(timeout=60)
    codes = sorted([p1.returncode, p2.returncode])
    assert codes == [0, 4], (out1, err1, out2, err2)
    # The winner holds the render claim; the loser's own digest claim row may
    # or may not exist, but the render went to exactly one operation.
    rows = _sql(
        pg_dsn,
        "SELECT operation_id FROM publish_claim WHERE channel_id = %s AND render_sha256 = %s",
        (CHANNEL, RENDER),
    )
    assert len(rows) == 1 and rows[0][0] in ("race-a", "race-b")


def test_two_processes_taking_over_a_json_claim_simultaneously(tmp_path):
    directory = tmp_path / "store"
    _json_setup(directory, {"state": "failed", "video_id": None})
    p1 = _spawn(_RACE_JSON, [str(directory), "race-a", NEW_DIGEST, CHANNEL, RENDER])
    p2 = _spawn(_RACE_JSON, [str(directory), "race-b", "c" * 64, CHANNEL, RENDER])
    out1, err1 = p1.communicate(timeout=60)
    out2, err2 = p2.communicate(timeout=60)
    codes = sorted([p1.returncode, p2.returncode])
    assert codes == [0, 4], (out1, err1, out2, err2)


# --- repair B: claims out of publish_operation -------------------------------


def test_b_claims_live_in_publish_claim_not_publish_operation(
    pg_dsn,  # noqa: F811
    pg_store,  # noqa: F811
    state,
    file_factory,
    intent_factory,
    publish_run,  # noqa: F811
):
    files = file_factory()
    intent = intent_factory(files, playlist_ids=())
    st = publish_run(
        operation_id="op1",
        intent=intent,
        approval=approve(intent),
        files=files,
        store=pg_store,
    )
    assert st.state == "complete"
    import psycopg

    with psycopg.connect(pg_dsn) as conn:
        op_states = [
            r[0]
            for r in conn.execute(
                "SELECT state FROM publish_operation WHERE project_id = %s",
                (pg_store.project_id,),
            )
        ]
        # No synthetic claim rows pollute the operations table: exactly one
        # real row, in a state the Publishing/Library pages understand.
        assert op_states == ["published"]
        claims = conn.execute(
            "SELECT intent_digest, operation_id, video_id, completed,"
            " channel_id, render_sha256 FROM publish_claim"
            " WHERE project_id = %s ORDER BY channel_id NULLS FIRST",
            (pg_store.project_id,),
        ).fetchall()
    # One digest claim and one render claim, both recording the video.
    assert len(claims) == 2
    digest_claim, render_claim = claims
    assert digest_claim[0] == intent.digest()
    assert digest_claim[1] == "op1" and digest_claim[2] == st.video_id
    assert digest_claim[3] is True
    assert digest_claim[4] is None and digest_claim[5] is None
    assert render_claim[4] == intent.channel_id
    assert render_claim[5] == intent.render_sha256
    assert render_claim[1] == "op1" and render_claim[3] is True


def test_simultaneous_claims_have_one_winner_and_no_crash(pg_dsn, pg_store):  # noqa: F811
    """publish_claim is unique on more than its id, so the loser of a race may hit either rule."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    racers = 6
    barrier = Barrier(racers)

    def race(round_no: int, n: int) -> str:
        barrier.wait()
        try:
            pg_store.claim(
                f"{round_no:032x}{n:032x}",
                f"race-{round_no}-{n}",
                channel_id=CHANNEL,
                render_sha256=f"{round_no:064x}",
            )
        except ClaimConflict:
            return "refused"
        except Exception as exc:  # noqa: BLE001 - the crash is what this test looks for
            return f"crashed: {type(exc).__name__}"
        return "claimed"

    with ThreadPoolExecutor(racers) as pool:
        for round_no in range(150):
            outcomes = list(pool.map(race, [round_no] * racers, range(racers)))
            assert sorted(outcomes) == ["claimed"] + ["refused"] * (racers - 1), round_no
