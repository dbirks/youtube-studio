"""Activity and expectation endpoints: one "what is running" list (owner obs 2-3).

These failed before services/shell.py existed: /api/shell and /api/home
carried no activity list, so the header pill, the Home panel and the sidebar
counted different things, and no honest research expectation was offered.
"""

import uuid
from datetime import UTC, datetime, timedelta

from tests.core.seed import seed_all

from studio.core.models import Message, Project, Run, Task


def _utcnow() -> datetime:
    return datetime.now(UTC)


async def _seed_work(db_session, *, with_runs: bool, with_task: bool = True):
    """Write the rows the director would write mid-run."""
    started = _utcnow() - timedelta(minutes=7)
    project = Project(
        slug=f"activity-{uuid.uuid4().hex[:8]}",
        title="Why the sky is blue",
        goal="Explain scattering.",
        state="researching",
        status_line="Planning research tasks",
        updated_at=started,
    )
    db_session.add(project)
    await db_session.flush()

    run = Run(project_id=project.id, kind="explore", state="running", started_at=started)
    db_session.add(run)
    await db_session.flush()

    task = None
    if with_task:
        task = Task(
            run_id=run.id,
            project_id=project.id,
            title="Source sweep",
            goal="Read the sources.",
            state="running",
            progress=0.4,
            detail="read 3 of 8 sources",
            started_at=started,
        )
        db_session.add(task)

    note = Message(
        role="owner",
        text="",
        spoken_ms=38_000,
        transcription_state="running",
        transcription_progress=0.5,
        created_at=started,
    )
    db_session.add(note)

    if with_runs:
        for minutes_ago in (15, 16, 14):
            done_run = Run(
                project_id=None,
                kind="explore",
                state="done",
                started_at=_utcnow() - timedelta(minutes=minutes_ago + 15),
                finished_at=_utcnow() - timedelta(minutes=minutes_ago),
            )
            db_session.add(done_run)
    await db_session.commit()
    return project, run, task, note


async def test_shell_and_home_carry_the_same_activity_list(core_client, db_session):
    await _seed_work(db_session, with_runs=False)

    shell = (await core_client.get("/api/shell")).json()
    home = (await core_client.get("/api/home")).json()

    activity = shell["activity"]
    kinds = {item["kind"] for item in activity}
    # The running task, the transcription, and the project's phase are all
    # present; the task covers the project, so no duplicate phase row.
    assert kinds == {"task", "transcription"}
    task_item = next(item for item in activity if item["kind"] == "task")
    assert task_item["label"] == "Source sweep"
    assert task_item["project_title"] == "Why the sky is blue"
    assert task_item["started_at"] is not None
    transcription_item = next(item for item in activity if item["kind"] == "transcription")
    assert transcription_item["label"] == "Transcribing your note"

    # One place, two doors: the same list on /api/home.
    assert home["activity"] == activity
    # The header pill count can now agree with the panel: both count activity.
    assert shell["running_tasks"] == 1


async def test_phase_between_tasks_shows_the_status_line(core_client, db_session):
    """A project between tasks (planning, reviewing, writing the brief) still
    appears in Working now, with the time its run began."""
    await _seed_work(db_session, with_runs=False, with_task=False)

    shell = (await core_client.get("/api/shell")).json()
    phases = [item for item in shell["activity"] if item["kind"] == "phase"]
    assert len(phases) == 1
    assert phases[0]["label"] == "Planning research tasks"
    assert phases[0]["project_title"] == "Why the sky is blue"
    assert phases[0]["started_at"] is not None


async def test_research_expectation_from_stored_runs_only(core_client, db_session):
    # No stored runs yet: no made-up number.
    empty = (await core_client.get("/api/shell")).json()
    assert empty["expectation"] is None
    empty_home = (await core_client.get("/api/home")).json()
    assert empty_home["expectation"] is None

    await _seed_work(db_session, with_runs=True)
    shell = (await core_client.get("/api/shell")).json()
    home = (await core_client.get("/api/home")).json()
    # Median of 15/16/14 minutes -> 15 minutes, rounded to the nearest 5.
    assert shell["expectation"] == "Research usually takes about 15 minutes."
    assert home["expectation"] == shell["expectation"]


async def test_seed_data_still_reports_activity(core_client, core_settings, db_session):
    """The seeded sample studio keeps working: tasks show, sample projects do
    not invent phase rows."""
    await seed_all(db_session, media_dir=core_settings.media_dir)
    await db_session.commit()
    shell = (await core_client.get("/api/shell")).json()
    kinds = [item["kind"] for item in shell["activity"]]
    assert kinds.count("task") == shell["running_tasks"]
    assert "phase" not in kinds  # every sample project is is_sample
