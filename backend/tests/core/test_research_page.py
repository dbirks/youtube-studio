"""GET /api/projects/{id}/research: the research page assembly.

Seeds rows shaped like a real research run (the DeepSeek/Qwen lookup-table
run: sourced/assumed/measured claims, calculation locators, task notes, a
triage with an unanswered question) and checks the contract: parts the
director never wrote are null, never invented; task results say what actually
happened.
"""

import uuid

from studio.core.models import Artifact, Card, Claim, Message, Project, Run, Source, Task

PROJECT_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
RUN_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")


async def _seed_project(session, *, title: str = "Lookup table explainer") -> Project:
    project = Project(slug=f"research-{uuid.uuid4().hex[:8]}", title=title, goal="Teach the idea")
    session.add(project)
    await session.flush()
    return project


async def _seed_run(session, project: Project, *, note: str | None = None) -> Run:
    run = Run(
        project_id=project.id,
        kind="explore",
        state="done",
        note=note,
        workflow_id=f"wf-{uuid.uuid4().hex[:8]}",
    )
    session.add(run)
    await session.flush()
    return run


async def _seed_task(
    session,
    project: Project,
    run: Run,
    *,
    title: str,
    state: str,
    error: str | None = None,
) -> Task:
    task = Task(run_id=run.id, project_id=project.id, title=title, state=state, error=error)
    session.add(task)
    await session.flush()
    return task


async def _seed_artifact(
    session,
    project: Project,
    *,
    kind: str,
    content: dict,
    task_id: uuid.UUID | None = None,
) -> Artifact:
    art = Artifact(
        project_id=project.id, kind=kind, title=kind, mime_type="application/json", content=content
    )
    if task_id is not None:
        art.task_id = task_id
    session.add(art)
    await session.flush()
    return art


async def test_unknown_project_is_404(core_client):
    response = await core_client.get(f"/api/projects/{uuid.uuid4()}/research")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


async def test_project_without_research_is_all_null(core_client, db_session):
    project = await _seed_project(db_session)
    await db_session.commit()

    response = await core_client.get(f"/api/projects/{project.id}/research")
    assert response.status_code == 200
    body = response.json()
    assert body["note"] is None
    assert body["answer"] is None
    assert body["mental_object"] is None
    assert body["treatments"] is None
    assert body["open_points"] is None
    assert body["claims"] == []
    assert body["sources"] == []
    assert body["tasks"] == []


async def test_assembled_page_reports_what_the_director_found(core_client, db_session):
    project = await _seed_project(db_session)
    run = await _seed_run(db_session, project, note="owner run note")
    done_task = await _seed_task(
        db_session, project, run, title="Read the Engram demo", state="done"
    )
    partial_task = await _seed_task(
        db_session,
        project,
        run,
        title="Check Qwen config",
        state="failed",
        error="search timed out",
    )
    await _seed_task(
        db_session, project, run, title="Verify PELT claim", state="failed", error="no such page"
    )
    await db_session.commit()

    await _seed_artifact(
        db_session,
        project,
        kind="task_note",
        task_id=done_task.id,
        content={
            "title": "Read the Engram demo",
            "summary": "The demo packs per-head tables.",
            "findings": ["head width is 64"],
        },
    )
    await _seed_artifact(
        db_session,
        project,
        kind="task_note",
        task_id=partial_task.id,
        content={
            "title": "Check Qwen config",
            "summary": "Found the Qwen table spec before failing.",
        },
    )
    calc = await _seed_artifact(
        db_session,
        project,
        kind="calculation",
        content={
            "unit": "dims_per_head",
            "claim": "Head width is 64.",
            "inputs": {"n_embed_per_ngram": 512, "n_head_per_ngram": 8},
            "result": 64.0,
            "expression": "n_embed_per_ngram / n_head_per_ngram",
        },
    )
    await _seed_artifact(
        db_session,
        project,
        kind="mental_object",
        content={
            "summary": "A lookup table is passive, addressable learned memory.",
            "picture": "One wall of shelves per token suffix.",
            "mechanism": "Hash the suffix, read the shelf.",
            "maps_to": ["canonical token ID -> address"],
            "breaks_at": ["Suffixes beyond the table size collide."],
            "viewer_can_predict": ["Rare suffixes land on the same shelf."],
        },
    )
    await _seed_artifact(
        db_session,
        project,
        kind="treatments",
        content={
            "treatments": [
                {
                    "title": "Pointer fan to a memory wall",
                    "mental_model": "Pointers read shelves.",
                    "what_moves_and_why": "The pointer moves because the suffix changed.",
                    "spatial_representation": "A fan of rays.",
                    "where_it_breaks": "When the wall is full.",
                    "viewer_can_predict": "Same suffix, same shelf.",
                }
            ]
        },
    )
    await _seed_artifact(
        db_session,
        project,
        kind="triage",
        content={
            "items": [
                {
                    "quote": "What is actually in the table?",
                    "goal": "Explain lookup tables.",
                    "unclear": True,
                    "question": {
                        "prompt": "Which scope first?",
                        "choices": [{"id": "a", "label": "Lookup first"}],
                        "assumption_so_far": "Explain lookup tables first.",
                    },
                    "choice_id": None,
                    "assumption": "Explain lookup tables first.",
                },
                {
                    "quote": "Also compare the two models.",
                    "unclear": False,
                    "question": {"prompt": "Scope?", "choices": []},
                    "choice_id": "both",
                    "assumption": "Compare both.",
                },
            ]
        },
    )
    source = Source(project_id=project.id, title="Engram demo", url="https://example.org/engram")
    db_session.add(source)
    await db_session.flush()
    db_session.add_all(
        [
            Claim(
                project_id=project.id,
                source_id=source.id,
                text="The demo stores per-head tables.",
                status="sourced",
                quote="The demo packs per-head tables.",
                quote_verified=True,
                locator="line 18",
            ),
            Claim(
                project_id=project.id,
                source_id=None,
                text="Head width is 64 in the demo.",
                status="measured",
                locator=f"calculation:{calc.id}",
            ),
            Claim(
                project_id=project.id,
                source_id=None,
                text="Qwen uses the same mechanism.",
                status="assumed",
                locator=None,
            ),
        ]
    )
    db_session.add_all(
        [
            Message(project_id=project.id, role="director", text="Understood."),
            Message(
                project_id=project.id,
                role="director",
                text="DeepSeek's Engram lookup is well grounded.",
            ),
        ]
    )
    await db_session.commit()

    response = await core_client.get(f"/api/projects/{project.id}/research")
    assert response.status_code == 200
    body = response.json()

    # Owner note: the triage quote is the owner's own words; the owner message
    # takes precedence when one is linked to the project.
    assert body["note"]["text"] == "What is actually in the table?"
    # Answer: newest director message for the project.
    assert body["answer"] == "DeepSeek's Engram lookup is well grounded."
    assert body["mental_object"]["picture"] == "One wall of shelves per token suffix."

    # Treatments pass through untouched.
    assert body["treatments"][0]["title"] == "Pointer fan to a memory wall"

    # Claims: sourced claim carries quote + source; measured claim carries the
    # worked-out calculation; assumed claim is visibly its own status.
    by_text = {claim["text"]: claim for claim in body["claims"]}
    sourced = by_text["The demo stores per-head tables."]
    assert sourced["status"] == "sourced"
    assert sourced["quote"] == "The demo packs per-head tables."
    assert sourced["source"]["url"] == "https://example.org/engram"
    measured = by_text["Head width is 64 in the demo."]
    assert measured["calculation"]["result"] == 64.0
    assert measured["calculation"]["expression"] == "n_embed_per_ngram / n_head_per_ngram"
    assert by_text["Qwen uses the same mechanism."]["status"] == "assumed"

    # Tasks: what each found, one result each. Done reports the note summary;
    # a failed task that kept a note is partial; a failed task without a note
    # is failed with its error as the reason.
    tasks = {task["title"]: task for task in body["tasks"]}
    assert tasks["Read the Engram demo"]["result"] == "done"
    assert tasks["Read the Engram demo"]["summary"] == "The demo packs per-head tables."
    assert tasks["Check Qwen config"]["result"] == "partial"
    assert tasks["Check Qwen config"]["reason"] == "search timed out"
    assert tasks["Check Qwen config"]["summary"].startswith("Found the Qwen table spec")
    assert tasks["Verify PELT claim"]["result"] == "failed"
    assert tasks["Verify PELT claim"]["reason"] == "no such page"

    # Open points: only the unanswered triage question; the answered one is out.
    assert body["open_points"] == [
        {
            "prompt": "Which scope first?",
            "choices": [{"id": "a", "label": "Lookup first"}],
            "assumption": "Explain lookup tables first.",
        }
    ]
    # The assumption standing in for an answer is kept for "WHAT I ASSUME FOR NOW".
    assert body["assumptions"] == ["Explain lookup tables first."]


async def test_claims_fall_back_to_the_ledger_artifact(core_client, db_session):
    project = await _seed_project(db_session)
    source = Source(project_id=project.id, title="L3 paper", url="https://example.org/l3")
    db_session.add(source)
    await db_session.flush()
    await _seed_artifact(
        db_session,
        project,
        kind="claim_ledger",
        content={
            "claims": [
                {
                    "id": str(uuid.uuid4()),
                    "text": "L3 uses lookup layers.",
                    "status": "sourced",
                    "quote": "Large Lookup Layers",
                    "locator": "line 9",
                    "source_id": str(source.id),
                    "quote_verified": True,
                }
            ]
        },
    )
    await db_session.commit()

    response = await core_client.get(f"/api/projects/{project.id}/research")
    body = response.json()
    assert len(body["claims"]) == 1
    claim = body["claims"][0]
    assert claim["text"] == "L3 uses lookup layers."
    assert claim["source"]["title"] == "L3 paper"


async def test_note_is_the_whole_note_not_a_one_line_quote(core_client, db_session):
    """The owner's whole note: the transcript of the message the research came from.

    A voice-note message stays linked to its capture (project_id stays null),
    so it is found through the triage quote it contains.
    """
    project = await _seed_project(db_session)
    full_note = (
        "I'd like a short video that makes it click for me. "
        "What is actually in the table? Do DeepSeek and Qwen do it the same way? "
        "Where does the lookup happen in each?"
    )
    db_session.add(
        Message(
            project_id=None,
            role="owner",
            text=full_note,
            transcription_state="done",
        )
    )
    await _seed_artifact(
        db_session,
        project,
        kind="triage",
        content={
            "items": [
                {
                    "quote": "I'd like a short video that makes it click for me.",
                    "goal": "Make lookup tables click.",
                    "unclear": False,
                    "question": None,
                    "choice_id": None,
                }
            ]
        },
    )
    await db_session.commit()

    body = (await core_client.get(f"/api/projects/{project.id}/research")).json()
    assert body["note"]["text"] == full_note


async def test_a_work_instruction_is_not_an_open_question(core_client, db_session):
    """unclear without a question is an assumption, not a question for the owner."""
    project = await _seed_project(db_session)
    await _seed_artifact(
        db_session,
        project,
        kind="triage",
        content={
            "items": [
                {
                    "quote": "Make it click.",
                    "goal": (
                        "Explain in plain language what a lookup table is. "
                        "Base the explanation on the demo."
                    ),
                    "unclear": True,
                    "question": None,
                    "choice_id": None,
                    "assumption": "Start with the primary technical mechanism.",
                }
            ]
        },
    )
    await db_session.commit()

    body = (await core_client.get(f"/api/projects/{project.id}/research")).json()
    assert body["open_points"] is None
    assert body["assumptions"] == ["Start with the primary technical mechanism."]


async def test_an_open_question_card_waits_for_the_owner(core_client, db_session):
    """A question card that still waits for the owner is an open point."""
    project = await _seed_project(db_session)
    db_session.add(
        Card(
            project_id=project.id,
            kind="question",
            state="open",
            payload={
                "prompt": "Which scope first?",
                "choices": [{"id": "a", "label": "Lookup first"}],
                "assumption_so_far": "Lookup first until you say otherwise.",
            },
        )
    )
    db_session.add(
        Card(
            project_id=project.id,
            kind="question",
            state="answered",
            payload={"prompt": "Already answered?", "choices": []},
        )
    )
    await db_session.commit()

    body = (await core_client.get(f"/api/projects/{project.id}/research")).json()
    assert body["open_points"] == [
        {
            "prompt": "Which scope first?",
            "choices": [{"id": "a", "label": "Lookup first"}],
            "assumption": "Lookup first until you say otherwise.",
        }
    ]
    assert body["assumptions"] == ["Lookup first until you say otherwise."]


async def test_a_recorded_model_failure_is_not_shown_as_a_finding(core_client, db_session):
    project = await _seed_project(db_session)
    run = await _seed_run(db_session, project)
    task = await _seed_task(
        db_session, project, run, title="Read the config", state="failed", error="Timed out."
    )
    await _seed_artifact(
        db_session,
        project,
        kind="model_failure",
        content={"summary": "task (model) timed out after 180.00s"},
        task_id=task.id,
    )
    await db_session.commit()

    body = (await core_client.get(f"/api/projects/{project.id}/research")).json()
    assert body["tasks"][0]["result"] == "failed"
    assert body["tasks"][0]["summary"] is None
