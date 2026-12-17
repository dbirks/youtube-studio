"""Events never deadlock with the rows they report: they are written last, at commit."""

import threading
import uuid

import pytest
from sqlalchemy import create_engine, text

from studio.director.db import append_event_sync, sqlalchemy_sync_url


@pytest.fixture
def engine(database_url: str):
    eng = create_engine(sqlalchemy_sync_url(database_url))
    yield eng
    eng.dispose()


def _project(engine) -> uuid.UUID:
    pid = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project (id, slug, title, goal, state, status_line, needs_you, "
                "created_at, updated_at) "
                "VALUES (:id, :slug, 'A project', '', 'idle', '', false, now(), now())"
            ),
            {"id": pid, "slug": str(pid)},
        )
    return pid


def _touch(conn, pid: uuid.UUID) -> None:
    conn.execute(text("UPDATE project SET updated_at = now() WHERE id = :id"), {"id": pid})


def test_event_before_row_and_row_before_event_do_not_deadlock(engine):
    """One action reports first and then changes the row, the other the reverse."""
    pid = _project(engine)
    reported, changed = threading.Event(), threading.Event()
    failures: list[BaseException] = []

    def report_then_change() -> None:
        try:
            with engine.begin() as conn:
                append_event_sync(conn, "project.updated", pid, pid)
                reported.set()
                assert changed.wait(10)
                _touch(conn, pid)
        except BaseException as exc:
            failures.append(exc)

    def change_then_report() -> None:
        try:
            with engine.begin() as conn:
                assert reported.wait(10)
                _touch(conn, pid)
                changed.set()
                append_event_sync(conn, "project.updated", pid, pid)
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=f) for f in (report_then_change, change_then_report)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not any(t.is_alive() for t in threads)
    assert failures == []
    with engine.connect() as conn:
        seqs = conn.execute(text("SELECT seq FROM event ORDER BY seq")).scalars().all()
    assert len(seqs) == 2 and seqs[1] == seqs[0] + 1


def test_a_rolled_back_action_reports_nothing(engine):
    pid = _project(engine)
    with pytest.raises(RuntimeError), engine.begin() as conn:
        append_event_sync(conn, "project.updated", pid, pid)
        raise RuntimeError("the action failed")
    with engine.begin() as conn:  # the same pooled connection must not carry it over
        _touch(conn, pid)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM event")).scalar_one() == 0
