"""DBOS steps for project exploration: planning, child execution, synthesis, and judging."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from dbos import DBOS
from sqlalchemy import text
from sqlalchemy.engine import Connection

from studio.config import Settings
from studio.director import hooks
from studio.director.agents import ModelRepairFailed, run_director_plan, run_round_review
from studio.director.agents_explore import (
    run_child_task_agent,
    run_distinctness_judge,
    run_explore_synthesis,
    run_mental_object_grader,
    run_mental_object_reader_test,
    run_repair_grounding,
    run_replace_treatment,
    run_rewrite_mental_object,
)
from studio.director.claims import verify_and_store_claims
from studio.director.config import RuntimeModels, load_runtime_config
from studio.director.db import (
    det_uuid,
    get_sync_engine,
    run_idempotent_effect,
    utcnow,
)
from studio.director.db_ops import create_director_message, mark_outbox_state, save_artifact
from studio.director.db_work import (
    insert_task_row,
    update_project_status,
    update_run_state,
    update_task_progress,
)
from studio.director.policy import (
    GrantRefused,
    authorize_depth,
    authorize_grants,
    extract_owner_questions,
    find_duplicate_plan_tasks,
    find_ungrounded_claim_names,
    find_ungrounded_details,
    map_questions_to_claims,
    plain_style,
    resolve_task_model,
    validate_plan_tasks,
)
from studio.director.schemas import PlanTask, TreatmentSpec
from studio.director.tools import ChildToolDeps
from studio.research import wrap_untrusted

TASK_QUEUE_NAME = "director_tasks"
RUN_QUEUE_NAME = "director_runs"

_ACTIVE_SETTINGS: Settings | None = None
_TEST_CHILD_PROVIDERS: Any | None = None
_TEST_FETCH_TRANSPORT: Any | None = None
_TEST_FETCH_RESOLVER: Any | None = None


def set_runtime_settings(settings: Settings | None) -> None:
    global _ACTIVE_SETTINGS
    _ACTIVE_SETTINGS = settings


def get_runtime_settings() -> Settings:
    return _ACTIVE_SETTINGS if _ACTIVE_SETTINGS is not None else Settings()


def set_research_test_hooks(
    *,
    search_providers: Any | None = None,
    fetch_transport: Any | None = None,
    fetch_resolver: Any | None = None,
) -> None:
    global _TEST_CHILD_PROVIDERS, _TEST_FETCH_TRANSPORT, _TEST_FETCH_RESOLVER
    _TEST_CHILD_PROVIDERS = search_providers
    _TEST_FETCH_TRANSPORT = fetch_transport
    _TEST_FETCH_RESOLVER = fetch_resolver


def _load_project_summary(database_url: str, project_id: uuid.UUID) -> dict[str, Any]:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        proj = (
            conn.execute(
                text("SELECT id, title, goal, state FROM project WHERE id = :pid"),
                {"pid": project_id},
            )
            .mappings()
            .first()
        )
        artifacts = (
            conn.execute(
                text(
                    "SELECT kind, title, content FROM artifact "
                    "WHERE project_id = :pid ORDER BY created_at ASC"
                ),
                {"pid": project_id},
            )
            .mappings()
            .all()
        )
        claims = (
            conn.execute(
                text("SELECT text, status, quote FROM claim WHERE project_id = :pid"),
                {"pid": project_id},
            )
            .mappings()
            .all()
        )
        finished_tasks = (
            conn.execute(
                text(
                    "SELECT id, run_id, title, goal, detail FROM task "
                    "WHERE project_id = :pid AND state = 'done' ORDER BY created_at ASC"
                ),
                {"pid": project_id},
            )
            .mappings()
            .all()
        )
    return {
        "project": dict(proj) if proj else {"id": str(project_id), "title": "Project", "goal": ""},
        "artifacts": [dict(a) for a in artifacts],
        "claims": [dict(c) for c in claims],
        "finished_tasks": [dict(t) for t in finished_tasks],
    }


@DBOS.step(name="director.explore.start")
async def step_start_explore(project_id_str: str, run_id_str: str) -> None:
    cfg = get_runtime_settings()
    pid = uuid.UUID(project_id_str)
    rid = uuid.UUID(run_id_str)
    hooks.record_marker("explore.start", {"run_id": run_id_str})
    hooks.maybe_pause("explore.start")
    wfid = DBOS.workflow_id

    def _start() -> None:
        update_run_state(cfg.database_url, run_id=rid, state="running", workflow_id=wfid)
        update_project_status(
            cfg.database_url,
            effect_key=f"explore:start:{run_id_str}",
            project_id=pid,
            state="researching",
            status_line="Planning research tasks",
        )

    await asyncio.to_thread(_start)


@DBOS.step(name="director.explore.plan", preemptible=True)
async def step_plan_round(
    project_id_str: str,
    run_id_str: str,
    round_num: int,
    note: str,
    parent_caps_list: list[str],
    round1_summary_json: str,
) -> str:
    cfg = get_runtime_settings()
    models_cfg, limits = await asyncio.to_thread(load_runtime_config, cfg)
    pid = uuid.UUID(project_id_str)
    rid = uuid.UUID(run_id_str)
    parent_caps = frozenset(parent_caps_list)
    hooks.record_marker(f"explore.plan.r{round_num}", {"run_id": run_id_str})
    hooks.maybe_pause(f"explore.plan.r{round_num}")

    summary = await asyncio.to_thread(_load_project_summary, cfg.database_url, pid)
    proj = summary["project"]
    finished_tasks: list[dict[str, Any]] = summary["finished_tasks"]
    existing_claims = "\n".join(f"- [{c['status']}] {c['text']}" for c in summary["claims"][:12])
    finished_lines = "\n".join(f"- {ft['title']}: {ft['goal']}" for ft in finished_tasks[-20:])
    prompt_parts = [
        f"Project title: {proj['title']}",
        f"Project goal: {proj['goal']}",
        f"Owner note: {note}",
        f"Available capabilities: {sorted(parent_caps)}",
        f"Round: {round_num} of 2 (max 8 tasks in this round).",
        (
            f"Models: tasks needing images -> {models_cfg.image_model}; "
            f"other tasks -> {models_cfg.task_model}."
        ),
    ]
    if finished_lines:
        prompt_parts.append(
            "Finished tasks already completed in this project (DO NOT repeat or duplicate):\n"
            f"{finished_lines}"
        )
    if existing_claims:
        prompt_parts.append(f"Existing claims:\n{existing_claims}")

    failure_ctx = {"database_url": cfg.database_url, "run_id": rid, "project_id": pid}
    usage: dict[str, Any] = {}
    skipped_dups: list[dict[str, str]] = []
    try:
        if round_num == 1:
            plan, usage = await run_director_plan(
                "\n\n".join(prompt_parts),
                parent_caps,
                limits.max_depth,
                models_cfg,
                failure_ctx=failure_ctx,
            )
            tasks = list(plan.tasks)
            rationale = plan.rationale
            needs_more = True
        else:
            try:
                r1_outcomes = json.loads(round1_summary_json)
                if not isinstance(r1_outcomes, list):
                    r1_outcomes = []
            except ValueError:
                r1_outcomes = []
            incomplete_r1 = [
                o
                for o in r1_outcomes
                if isinstance(o, dict) and o.get("status") in ("partial", "failed")
            ]
            prompt_parts.append(
                "Audit Round 1 against the Owner note: which question of the owner is not "
                "answered yet, and which technical term or acronym may have a second meaning "
                "in the owner's subject not yet checked?"
            )
            if incomplete_r1:
                inc_lines = "\n".join(
                    f"- {o.get('title')} [{o.get('status')}]: "
                    f"{o.get('reason') or o.get('error') or 'incomplete'}"
                    for o in incomplete_r1
                )
                prompt_parts.append(
                    "These Round 1 tasks ended partial or failed and MUST be planned again "
                    f"(once) to close the gap:\n{inc_lines}"
                )
            prompt_parts.append(f"Round 1 outcomes and findings:\n{round1_summary_json}")
            review, usage = await run_round_review(
                "\n\n".join(prompt_parts),
                parent_caps,
                limits.max_depth,
                models_cfg,
                require_gap_plan=bool(incomplete_r1),
                failure_ctx=failure_ctx,
            )
            tasks = list(review.tasks) if review.needs_more_research else []
            rationale = review.summary
            needs_more = bool(review.needs_more_research and tasks)

        if needs_more and tasks and finished_tasks:
            dup_matches = find_duplicate_plan_tasks(tasks, finished_tasks)
            if dup_matches:
                dup_idx = {i for i, _, _ in dup_matches}
                skipped_dups = [
                    {
                        "planned": pt.title,
                        "matched_finished": str(ft.get("title") or ""),
                    }
                    for _, pt, ft in dup_matches
                ]
                filtered = [t for i, t in enumerate(tasks) if i not in dup_idx]
                if not filtered and round_num == 1:
                    dup_msg = (
                        "All proposed tasks duplicated already-finished tasks in this project:\n"
                        + "\n".join(
                            f"- '{d['planned']}' duplicates finished '{d['matched_finished']}'"
                            for d in skipped_dups
                        )
                        + "\nPropose ONLY genuinely new tasks for unanswered questions or new "
                        "sources not covered by those finished tasks."
                    )
                    replan, replan_usage = await run_director_plan(
                        "\n\n".join([*prompt_parts, dup_msg]),
                        parent_caps,
                        limits.max_depth,
                        models_cfg,
                        failure_ctx=failure_ctx,
                    )
                    usage = {
                        "step": usage.get("step", "plan"),
                        "model": usage.get("model", models_cfg.director_model),
                        "requests": int(usage.get("requests", 0))
                        + int(replan_usage.get("requests", 0)),
                        "input_tokens": int(usage.get("input_tokens", 0))
                        + int(replan_usage.get("input_tokens", 0)),
                        "output_tokens": int(usage.get("output_tokens", 0))
                        + int(replan_usage.get("output_tokens", 0)),
                    }
                    dup_matches2 = find_duplicate_plan_tasks(replan.tasks, finished_tasks)
                    dup_idx2 = {i for i, _, _ in dup_matches2}
                    filtered = [t for i, t in enumerate(replan.tasks) if i not in dup_idx2]
                    rationale = replan.rationale
                tasks = filtered
                needs_more = bool(tasks)

        if not needs_more or not tasks:
            if skipped_dups:
                await asyncio.to_thread(
                    save_artifact,
                    cfg.database_url,
                    effect_key=f"plan-dedup:{run_id_str}:r{round_num}",
                    artifact_id=det_uuid(f"plan-dedup:{run_id_str}:r{round_num}"),
                    project_id=pid,
                    run_id=rid,
                    task_id=None,
                    kind="research_plan",
                    title=f"Research plan round {round_num} (deduplicated)",
                    content={
                        "round": round_num,
                        "rationale": rationale,
                        "tasks": [],
                        "skipped_duplicates": skipped_dups,
                    },
                    search_text=f"{rationale} skipped duplicates",
                )
            return json.dumps(
                {
                    "needs_more": False,
                    "tasks": [],
                    "skipped_duplicates": skipped_dups,
                    "usage": usage,
                }
            )

        validate_plan_tasks(tasks, parent_caps, depth=1, max_depth=limits.max_depth)
    except GrantRefused as exc:
        await asyncio.to_thread(
            save_artifact,
            cfg.database_url,
            effect_key=f"grant_refused:{run_id_str}:r{round_num}",
            artifact_id=det_uuid(f"grant_refused:{run_id_str}:r{round_num}"),
            project_id=pid,
            run_id=rid,
            task_id=None,
            kind="policy_refusal",
            title="Capability or depth refusal",
            content={"reason": exc.reason, "detail": str(exc)},
            search_text=str(exc),
        )
        return json.dumps({"refused": str(exc), "tasks": [], "usage": usage})

    def _persist_plan() -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for idx, t in enumerate(tasks):
            tid = det_uuid(f"task:{run_id_str}:r{round_num}:{idx}")
            wfid = f"explore-{run_id_str[:8]}-r{round_num}-t{idx}-{tid.hex[:6]}"
            chosen_model = resolve_task_model(t, models_cfg)
            insert_task_row(
                cfg.database_url,
                effect_key=f"task:insert:{tid}",
                task_id=tid,
                run_id=rid,
                project_id=pid,
                parent_id=None,
                title=t.title,
                goal=t.goal,
                capabilities=list(t.capabilities),
                workflow_id=wfid,
            )
            rows.append(
                {
                    "task_id": str(tid),
                    "workflow_id": wfid,
                    "model": chosen_model,
                    "spec": t.model_dump(),
                }
            )

        save_artifact(
            cfg.database_url,
            effect_key=f"plan:{run_id_str}:r{round_num}",
            artifact_id=det_uuid(f"plan:{run_id_str}:r{round_num}"),
            project_id=pid,
            run_id=rid,
            task_id=None,
            kind="research_plan",
            title=f"Research plan round {round_num}",
            content={
                "round": round_num,
                "rationale": rationale,
                "skipped_duplicates": skipped_dups,
                "tasks": [
                    {
                        "task_id": r["task_id"],
                        "title": r["spec"]["title"],
                        "goal": r["spec"]["goal"],
                        "capabilities": r["spec"]["capabilities"],
                        "model": r["model"],
                        "expected_artifact": r["spec"]["expected_artifact"],
                    }
                    for r in rows
                ],
            },
            search_text=f"{rationale} " + " ".join(r["spec"]["title"] for r in rows),
        )
        update_project_status(
            cfg.database_url,
            effect_key=f"explore:round{round_num}:status:{run_id_str}",
            project_id=pid,
            status_line=f"Running research tasks (round {round_num})",
        )
        return rows

    planned_rows = await asyncio.to_thread(_persist_plan)
    return json.dumps({"needs_more": True, "tasks": planned_rows, "usage": usage})


@DBOS.step(name="director.child.run", preemptible=True)
async def step_run_child_task(
    run_id_str: str,
    project_id_str: str | None,
    task_id_str: str,
    spec_json: str,
    model_name: str,
    parent_caps_list: list[str],
    depth: int,
    max_depth: int,
) -> str:
    cfg = get_runtime_settings()
    models_cfg, _limits = await asyncio.to_thread(load_runtime_config, cfg)
    spec = PlanTask.model_validate_json(spec_json)
    authorize_depth(depth, max_depth)
    granted = authorize_grants(parent_caps_list, spec.capabilities)

    tid = uuid.UUID(task_id_str)
    rid = uuid.UUID(run_id_str)
    pid = uuid.UUID(project_id_str) if project_id_str else None

    hooks.record_marker(
        f"child.before_model:{tid.hex[:8]}", {"task_id": task_id_str, "title": spec.title}
    )
    hooks.maybe_pause(f"child.mid_model:{spec.title}")
    hooks.maybe_pause("child.mid_model")

    state = await asyncio.to_thread(
        update_task_progress,
        cfg.database_url,
        task_id=tid,
        state="running",
        progress=0.1,
        detail=f"Looking into {plain_style(spec.title, max_len=140)}",
    )
    if state == "cancelled":
        return json.dumps(
            {"task_id": task_id_str, "status": "cancelled", "summary": "", "proposed_claims": []}
        )

    deps = ChildToolDeps(
        database_url=cfg.database_url,
        run_id=rid,
        project_id=pid,
        task_id=tid,
        capabilities=granted,
        task_title=spec.title,
        search_providers=_TEST_CHILD_PROVIDERS,
        fetch_transport=_TEST_FETCH_TRANSPORT,
        fetch_resolver=_TEST_FETCH_RESOLVER,
    )
    summary, usage = await run_child_task_agent(
        spec,
        deps,
        model_name,
        models_cfg,
        failure_ctx={
            "database_url": cfg.database_url,
            "run_id": rid,
            "project_id": pid,
            "task_id": tid,
        },
    )

    hooks.record_marker(f"child.after_model:{tid.hex[:8]}", {"task_id": task_id_str})
    hooks.maybe_pause("child.after_model")

    def _finish_task() -> None:
        if deps.final_status in ("done", "partial"):
            final_art_id = det_uuid(f"task-summary:{tid}")
            save_artifact(
                cfg.database_url,
                effect_key=f"task-summary:{tid}",
                artifact_id=final_art_id,
                project_id=pid,
                run_id=rid,
                task_id=tid,
                kind="task_note",
                title=plain_style(spec.title, max_len=200),
                content={
                    "title": spec.title,
                    "goal": spec.goal,
                    "model": model_name,
                    "summary": summary,
                    "notes": deps.notes,
                    "sources": deps.fetched_sources,
                },
                search_text=f"{spec.title} {summary}",
            )
        if deps.final_status == "done":
            update_task_progress(
                cfg.database_url,
                task_id=tid,
                state="done",
                progress=1.0,
                detail=f"Finished {plain_style(spec.title, max_len=140)}",
            )
        elif deps.final_status == "partial":
            reason = plain_style(deps.final_reason or "Partial findings kept")
            update_task_progress(
                cfg.database_url,
                task_id=tid,
                state="failed",
                progress=0.85,
                detail=f"Partial: {plain_style(reason, max_len=130)}",
                error=reason,
            )
        else:
            reason = plain_style(deps.final_reason or "Task failed without findings")
            update_task_progress(
                cfg.database_url,
                task_id=tid,
                state="failed",
                progress=0.0,
                detail=plain_style(reason, max_len=140),
                error=reason,
            )

    await asyncio.to_thread(_finish_task)
    out_payload: dict[str, Any] = {
        "task_id": task_id_str,
        "title": spec.title,
        "model": model_name,
        "status": deps.final_status,
        "summary": summary,
        "notes": deps.notes,
        "proposed_claims": deps.proposed_claims,
        "usage": usage,
    }
    if deps.final_reason:
        out_payload["reason"] = deps.final_reason
        if deps.final_status == "failed":
            out_payload["error"] = deps.final_reason
    return json.dumps(out_payload)


def _dedup_candidate_claims(raw_candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen_c_keys: set[str] = set()
    sorted_candidates = sorted(
        raw_candidates,
        key=lambda c: 0 if c.get("quote_verified") else (1 if c.get("calc_verified") else 2),
    )
    out: list[dict[str, Any]] = []
    for c in sorted_candidates:
        ckey = " ".join(str(c.get("text") or "").lower().split())[:120]
        if ckey and ckey not in seen_c_keys:
            seen_c_keys.add(ckey)
            out.append(c)
        if len(out) >= 24:
            break
    return out


async def _run_targeted_open_questions_task(
    *,
    cfg: Settings,
    models_cfg: RuntimeModels,
    pid: uuid.UUID,
    rid: uuid.UUID,
    unanswered_questions: list[str],
    sources: list[Any],
    failure_ctx: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    """Run one targeted task on already-fetched pages for questions with no claim yet."""
    from studio.director.tools import _excerpt_matching_lines

    q_query = " ".join(unanswered_questions)
    source_previews: list[str] = []
    for s in sources[:10]:
        full = str(s["content_text"] or "")
        if not full:
            continue
        is_small = len(full) <= 4000 or (
            str(s["url"]).lower().endswith(".json") and len(full) <= 10000
        )
        excerpt = full if is_small else _excerpt_matching_lines(full, q_query, max_chars=2400)
        wrapped, _ = wrap_untrusted(excerpt, source=str(s["url"]))
        source_previews.append(f"Source: {s['title']} ({s['url']})\n{wrapped}")

    spec = PlanTask(
        title="Answer open questions from fetched sources",
        goal=(
            "Find exact verbatim quotes in the already-fetched sources for the open "
            "owner questions."
        ),
        instructions=(
            "Do NOT write 'not established' until you inspect the stored sources below and "
            "via read_source_lines. Answer these open questions using exact quotes via "
            "propose_claim and save_note:\n- "
            + "\n- ".join(unanswered_questions)
            + "\n\nAlready-fetched source previews:\n"
            + "\n\n".join(source_previews[:6])
        ),
        capabilities=["web.fetch", "note.write", "claim.write"],
        needs_images=False,
        expected_artifact="targeted_claims",
    )
    deps = ChildToolDeps(
        database_url=cfg.database_url,
        run_id=rid,
        project_id=pid,
        task_id=None,
        capabilities=frozenset({"web.fetch", "note.write", "claim.write"}),
        task_title=spec.title,
        task_goal=spec.goal,
        request_limit=8,
        read_only_sources=True,
        search_providers=_TEST_CHILD_PROVIDERS,
        fetch_transport=_TEST_FETCH_TRANSPORT,
        fetch_resolver=_TEST_FETCH_RESOLVER,
    )
    for s in sources:
        deps.fetched_sources.append(
            {
                "id": "",
                "url": str(s["url"]),
                "title": str(s["title"] or s["url"]),
                "chars": len(str(s["content_text"] or "")),
            }
        )
        deps.fetched_source_texts[str(s["url"])] = str(s["content_text"] or "")
    summary, usage = await run_child_task_agent(
        spec,
        deps,
        models_cfg.task_model,
        models_cfg,
        failure_ctx=failure_ctx,
    )
    note_lines = [f"- Targeted source check: {summary}"] if summary else []
    return deps.proposed_claims, note_lines, usage


@DBOS.step(name="director.explore.synthesize", preemptible=True)
async def step_synthesize_and_judge(
    project_id_str: str,
    run_id_str: str,
    note: str,
    outcomes_json: str,
) -> str:
    cfg = get_runtime_settings()
    models_cfg, _limits = await asyncio.to_thread(load_runtime_config, cfg)
    pid = uuid.UUID(project_id_str)
    rid = uuid.UUID(run_id_str)
    failure_ctx = {"database_url": cfg.database_url, "run_id": rid, "project_id": pid}
    hooks.record_marker("explore.before_brief", {"run_id": run_id_str})
    hooks.maybe_pause("explore.before_brief")

    def _load_synth_inputs() -> tuple[dict[str, Any], list[Any]]:
        update_project_status(
            cfg.database_url,
            effect_key=f"explore:synth:status:{run_id_str}",
            project_id=pid,
            status_line="Checking claims and writing four treatments",
        )
        s_data = _load_project_summary(cfg.database_url, pid)
        eng = get_sync_engine(cfg.database_url)
        with eng.connect() as conn:
            srcs = (
                conn.execute(
                    text(
                        "SELECT url, title, content_text FROM source "
                        "WHERE project_id = :pid ORDER BY created_at"
                    ),
                    {"pid": pid},
                )
                .mappings()
                .all()
            )
        return s_data, list(srcs)

    outcomes = json.loads(outcomes_json)
    summary_data, sources = await asyncio.to_thread(_load_synth_inputs)

    raw_candidates = [c for o in outcomes for c in (o.get("proposed_claims") or [])]
    candidate_claims = _dedup_candidate_claims(raw_candidates)
    goal_text = str(summary_data["project"]["goal"] or note)
    owner_questions = extract_owner_questions(note)
    question_map = map_questions_to_claims(
        owner_questions, candidate_claims, context_text=f"{note} {goal_text}"
    )
    unanswered_questions = [q["question"] for q in question_map if not q["answered"]]

    usages: list[dict[str, Any]] = []
    extra_task_blocks: list[str] = []
    if unanswered_questions and sources:
        new_claims, new_notes, tgt_usage = await _run_targeted_open_questions_task(
            cfg=cfg,
            models_cfg=models_cfg,
            pid=pid,
            rid=rid,
            unanswered_questions=unanswered_questions,
            sources=sources,
            failure_ctx=failure_ctx,
        )
        usages.append(tgt_usage)
        extra_task_blocks.extend(new_notes)
        if new_claims:
            candidate_claims = _dedup_candidate_claims(raw_candidates + new_claims)
            question_map = map_questions_to_claims(
                owner_questions, candidate_claims, context_text=f"{note} {goal_text}"
            )
    claim_kw = " ".join(f"{c.get('text', '')} {c.get('quote', '')}" for c in candidate_claims)
    match_query = f"{note} {claim_kw}"
    from studio.director.tools import _excerpt_matching_lines

    claim_urls = {
        str(c.get("source_url") or "").strip() for c in candidate_claims if c.get("source_url")
    }
    task_note_urls: set[str] = set()
    for art in summary_data.get("artifacts", []):
        if art.get("kind") == "task_note" and isinstance(art.get("content"), dict):
            for s_ref in art["content"].get("sources") or []:
                if isinstance(s_ref, dict) and s_ref.get("url"):
                    task_note_urls.add(str(s_ref["url"]).strip())

    def _source_rank(src: Any) -> tuple[int, int, int]:
        url = str(src["url"] or "")
        low = url.lower()
        score = 0
        if url in claim_urls:
            score += 100
        if url in task_note_urls:
            score += 40
        if any(
            k in low
            for k in (
                "config.json",
                "readme",
                "modeling_",
                "configuration_",
                "/inference/",
                "tech_report",
                "arxiv.org/abs/",
                "arxiv.org/html/",
                "arxiv.org/pdf/",
                "arxiv.org/e-print/",
                "raw.githubusercontent.com",
                "docs.vllm",
                "docs.nvidia",
                "vllm-project",
                "lmsys.org",
            )
        ):
            score += 30
        if any(
            k in low
            for k in (
                "lite.duckduckgo.com",
                "wikipedia.org/w/api.php",
                "api.github.com/search",
                "export.arxiv.org/api",
                "huggingface.co/api/",
            )
        ):
            score -= 25
        text_len = len(str(src["content_text"] or ""))
        # Prefer compact configs/cards (<= 8 KB) over massive HTML dumps of equal score.
        size_tier = 0 if text_len <= 8000 else 1
        return (-score, size_tier, -text_len)

    ranked_sources = sorted(sources, key=_source_rank)
    wrapped_sources: list[str] = []
    for s in ranked_sources[:14]:
        full = str(s["content_text"] or "")
        if len(full) <= 3500:
            excerpt = full
        else:
            head = full[:1000]
            matched = _excerpt_matching_lines(
                full, match_query, max_chars=2200, include_line_numbers=False
            )
            excerpt = f"{head}\n...\n{matched}"
        wrapped, _ = wrap_untrusted(excerpt, source=str(s["url"]))
        wrapped_sources.append(f"Source: {s['title']} ({s['url']})\n{wrapped}")

    task_blocks = []
    for o in outcomes:
        status = o.get("status", "unknown")
        if status == "done":
            task_blocks.append(f"- Task '{o.get('title')}' (done): {o.get('summary')}")
        elif status == "partial":
            task_blocks.append(
                f"- Task '{o.get('title')}' (partial; {o.get('reason') or 'incomplete'}): "
                f"{o.get('summary')}"
            )
        elif status == "cancelled":
            task_blocks.append(
                f"- Task '{o.get('title')}' was stopped by David; partial notes kept if any."
            )
        else:
            task_blocks.append(
                f"- Task '{o.get('title')}' failed "
                f"({o.get('error', 'error')}); plan around this gap."
            )
    task_blocks.extend(extra_task_blocks)
    if not task_blocks:
        for art in summary_data.get("artifacts", []):
            if art.get("kind") == "task_note" and isinstance(art.get("content"), dict):
                c = art["content"]
                if c.get("summary"):
                    task_blocks.append(
                        f"- Prior task '{art.get('title')}' (done): {c.get('summary')}"
                    )

    q_lines = []
    for item in question_map:
        ans_texts = "; ".join(str(c.get("text") or "")[:140] for c in item["claims"][:4])
        q_lines.append(
            f"- Question: {item['question']}\n"
            f"  Covered: {item['answered']} | Claims: {ans_texts or '(none yet — check sources)'}"
        )

    evidence_block = (
        "Owner questions & claim coverage (answer ALL of these):\n"
        + ("\n".join(q_lines) or "(none)")
        + "\n\nTask outcomes:\n"
        + ("\n".join(task_blocks) or "(none)")
        + "\n\nCandidate claims from tasks:\n"
        + json.dumps(candidate_claims, indent=1)
        + "\n\nFetched source texts (untrusted evidence; copy quotes verbatim):\n"
        + ("\n\n".join(wrapped_sources) or "(no web pages fetched)")
    )
    synth_prompt = (
        f"Project: {summary_data['project']['title']}\n"
        f"Goal: {summary_data['project']['goal']}\n"
        f"Owner note: {note}\n\n"
        f"{evidence_block}"
    )
    brief, synth_usage = await run_explore_synthesis(
        synth_prompt, models_cfg, failure_ctx=failure_ctx
    )
    usages.append(synth_usage)

    # Curious-software-engineer comprehension test for mental_object (rewrite at most twice).
    mo_check_history: list[dict[str, Any]] = []
    for mo_attempt in range(3):
        comp, r_usage = await run_mental_object_reader_test(
            brief.mental_object, models_cfg, failure_ctx=failure_ctx
        )
        usages.append(r_usage)
        grade, g_usage = await run_mental_object_grader(
            goal_text,
            owner_questions,
            brief.claims,
            brief.mental_object,
            comp,
            models_cfg,
            failure_ctx=failure_ctx,
        )
        usages.append(g_usage)
        mo_check_history.append(
            {
                "attempt": mo_attempt,
                "passed": grade.passed,
                "gaps": grade.gaps,
                "feedback": grade.feedback,
            }
        )
        if grade.passed or mo_attempt == 2:
            break
        try:
            rewritten, rw_usage = await run_rewrite_mental_object(
                goal_text,
                owner_questions,
                brief.claims,
                brief.mental_object,
                grade,
                evidence_block,
                models_cfg,
                failure_ctx=failure_ctx,
            )
            usages.append(rw_usage)
            brief.mental_object = rewritten.mental_object
        except ModelRepairFailed:
            break

    treatments: list[TreatmentSpec] = list(brief.treatments)

    judge_history: list[dict[str, Any]] = []
    for attempt in range(3):
        judgment, j_usage = await run_distinctness_judge(
            treatments, models_cfg, failure_ctx=failure_ctx
        )
        usages.append(j_usage)
        judge_history.append({"attempt": attempt, **judgment.model_dump()})
        if judgment.all_distinct or attempt == 2:
            break
        pair = judgment.duplicate_pair or [0, 3]
        replace_idx = pair[1] if len(pair) >= 2 and 0 <= pair[1] <= 3 else 3
        repl, r_usage = await run_replace_treatment(
            goal_text,
            treatments,
            replace_idx,
            judgment.reason,
            models_cfg,
            mental_object=brief.mental_object,
            claims=brief.claims,
            evidence_context=evidence_block,
            failure_ctx=failure_ctx,
        )
        usages.append(r_usage)
        treatments[replace_idx] = repl.treatment

    # Code-enforced grounding check (with 1 repair; mark reviewer if suspicions remain).
    all_source_texts = [str(s["content_text"] or "") for s in sources]
    grounding_evidence = [note, goal_text, *task_blocks, *all_source_texts]
    bad_claim_names = find_ungrounded_claim_names(brief.claims, grounding_evidence)
    ungrounded = find_ungrounded_details(
        brief.mental_object, treatments, brief.claims, evidence_texts=grounding_evidence
    )
    if bad_claim_names or ungrounded["numbers"] or ungrounded["proper_names"]:
        repair_prompt = (
            f"Owner note: {note}\n\n"
            f"Flagged proper names in claim text not in sources: {bad_claim_names}\n"
            f"Flagged numbers in mental_object/treatments not in claims: "
            f"{ungrounded['numbers']}\n"
            f"Flagged proper names in mental_object/treatments not in claims/sources/note: "
            f"{ungrounded['proper_names']}\n\n"
            f"Current claims:\n{json.dumps([c.model_dump() for c in brief.claims], indent=1)}\n\n"
            f"Current mental_object:\n{json.dumps(brief.mental_object.model_dump(), indent=1)}\n\n"
            f"Current treatments:\n{json.dumps([t.model_dump() for t in treatments], indent=1)}\n\n"
            f"{evidence_block}"
        )
        try:
            repaired, rep_usage = await run_repair_grounding(
                repair_prompt, models_cfg, failure_ctx=failure_ctx
            )
            usages.append(rep_usage)
            brief.claims = repaired.claims
            brief.mental_object = repaired.mental_object
            treatments = list(repaired.treatments)
        except ModelRepairFailed:
            pass

    rem_claim_names = find_ungrounded_claim_names(brief.claims, grounding_evidence)
    rem_ungrounded = find_ungrounded_details(
        brief.mental_object, treatments, brief.claims, evidence_texts=grounding_evidence
    )
    grounding_warnings: dict[str, list[str]] = {}
    if rem_claim_names or rem_ungrounded["numbers"] or rem_ungrounded["proper_names"]:
        grounding_warnings = {
            "claim_names": rem_claim_names,
            "numbers": rem_ungrounded["numbers"],
            "proper_names": rem_ungrounded["proper_names"],
        }

    return json.dumps(
        {
            "brief": brief.model_dump(),
            "treatments": [t.model_dump() for t in treatments],
            "judge_history": judge_history,
            "mo_check_history": mo_check_history,
            "grounding_warnings": grounding_warnings,
            "usages": usages,
        }
    )


@DBOS.step(name="director.explore.persist")
async def step_persist_explore_outputs(
    project_id_str: str,
    run_id_str: str,
    outbox_id_str: str | None,
    synth_json: str,
    all_usages_json: str,
) -> dict[str, Any]:
    cfg = get_runtime_settings()
    pid = uuid.UUID(project_id_str)
    rid = uuid.UUID(run_id_str)
    payload = json.loads(synth_json)
    from studio.director.schemas import ExploreBrief

    brief = ExploreBrief.model_validate(payload["brief"])
    treatments = [TreatmentSpec.model_validate(t) for t in payload["treatments"]]

    hooks.record_marker("explore.before_persist", {"run_id": run_id_str})
    hooks.maybe_pause("explore.before_persist")

    def _persist_all() -> dict[str, Any]:
        verified_claims = verify_and_store_claims(
            cfg.database_url,
            run_id=rid,
            project_id=pid,
            proposals=brief.claims,
        )
        mo_dict = brief.mental_object.model_dump()
        save_artifact(
            cfg.database_url,
            effect_key=f"mental_object:{run_id_str}",
            artifact_id=det_uuid(f"mental_object:{run_id_str}"),
            project_id=pid,
            run_id=rid,
            task_id=None,
            kind="mental_object",
            title="Mental object",
            content=mo_dict,
            search_text=f"{mo_dict['summary']} {mo_dict['mechanism']} {mo_dict['picture']}",
        )
        tr_list = [t.model_dump() for t in treatments]
        tr_content: dict[str, Any] = {
            "treatments": tr_list,
            "judge_history": payload.get("judge_history", []),
        }
        if payload.get("mo_check_history"):
            tr_content["mo_check_history"] = payload["mo_check_history"]
        if payload.get("grounding_warnings"):
            tr_content["grounding_warnings"] = payload["grounding_warnings"]
        save_artifact(
            cfg.database_url,
            effect_key=f"treatments:{run_id_str}",
            artifact_id=det_uuid(f"treatments:{run_id_str}"),
            project_id=pid,
            run_id=rid,
            task_id=None,
            kind="treatments",
            title="Four treatments",
            content=tr_content,
            search_text=" ".join(f"{t['title']} {t['mental_model']}" for t in tr_list),
        )
        if payload.get("grounding_warnings"):
            gw = payload["grounding_warnings"]
            save_artifact(
                cfg.database_url,
                effect_key=f"grounding_review:{run_id_str}",
                artifact_id=det_uuid(f"grounding_review:{run_id_str}"),
                project_id=pid,
                run_id=rid,
                task_id=None,
                kind="grounding_review",
                title="Reviewer grounding flags",
                content=gw,
                search_text=json.dumps(gw),
            )

        def _upsert_candidates(conn: Connection) -> dict[str, Any]:
            now = utcnow()
            cand_ids: list[str] = []
            for pos, tr in enumerate(treatments):
                cid = det_uuid(f"candidate:{project_id_str}:{pos}")
                idea_text = (
                    f"Mental model: {tr.mental_model}\n"
                    f"Spatial representation: {tr.spatial_representation}\n"
                    f"What moves and why: {tr.what_moves_and_why}\n"
                    f"Where it breaks: {tr.where_it_breaks}\n"
                    f"Viewer can predict: {tr.viewer_can_predict}"
                )
                conn.execute(
                    text(
                        """
                        INSERT INTO candidate (
                            id, project_id, title, idea, position, created_at, updated_at
                        )
                        VALUES (:id, :pid, :title, :idea, :pos, :now, :now)
                        ON CONFLICT (id) DO UPDATE SET
                            title = EXCLUDED.title,
                            idea = EXCLUDED.idea,
                            updated_at = EXCLUDED.updated_at
                        """
                    ),
                    {
                        "id": cid,
                        "pid": pid,
                        "title": plain_style(tr.title, max_len=250),
                        "idea": plain_style(idea_text),
                        "pos": pos,
                        "now": now,
                    },
                )
                cand_ids.append(str(cid))
            return {"candidate_ids": cand_ids}

        run_idempotent_effect(cfg.database_url, f"candidates:{run_id_str}", _upsert_candidates)

        usages = json.loads(all_usages_json) + list(payload.get("usages") or [])
        eng = get_sync_engine(cfg.database_url)
        with eng.connect() as conn:
            started_at = conn.execute(
                text("SELECT started_at FROM run WHERE id = :id"),
                {"id": rid},
            ).scalar_one_or_none()
        elapsed_min = (
            max(0.0, (utcnow() - started_at).total_seconds() / 60.0) if started_at else 0.0
        )
        total_in = sum(int(u.get("input_tokens", 0)) for u in usages)
        total_out = sum(int(u.get("output_tokens", 0)) for u in usages)
        save_artifact(
            cfg.database_url,
            effect_key=f"metrics:{run_id_str}",
            artifact_id=det_uuid(f"metrics:{run_id_str}"),
            project_id=pid,
            run_id=rid,
            task_id=None,
            kind="run_metrics",
            title="Run metrics",
            content={
                "elapsed_minutes": round(elapsed_min, 4),
                "total_input_tokens": total_in,
                "total_output_tokens": total_out,
                "steps": usages,
            },
            search_text="metrics",
        )

        create_director_message(
            cfg.database_url,
            effect_key=f"explore:reply:{run_id_str}",
            message_id=det_uuid(f"explore:reply:{run_id_str}"),
            project_id=pid,
            body_text=brief.summary_reply,
        )
        update_project_status(
            cfg.database_url,
            effect_key=f"explore:done:proj:{run_id_str}",
            project_id=pid,
            state="idle",
            status_line="Research brief and four treatments ready",
        )
        update_run_state(cfg.database_url, run_id=rid, state="done")
        mark_outbox_state(cfg.database_url, outbox_id_str, "done")
        return {
            "project_id": project_id_str,
            "run_id": run_id_str,
            "claims": len(verified_claims),
            "treatments": len(treatments),
        }

    return await asyncio.to_thread(_persist_all)
