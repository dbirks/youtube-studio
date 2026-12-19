"""DBOS steps for project exploration: planning, child execution, synthesis, and judging."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from typing import Any

from dbos import DBOS
from sqlalchemy import text
from sqlalchemy.engine import Connection

from studio.config import Settings
from studio.director import hooks
from studio.director.agents import ModelRepairFailed, run_director_plan, run_round_review
from studio.director.agents_explore import (
    StatementClaimCheckOut,
    SynthesisClaims,
    run_child_task_agent,
    run_distinctness_judge,
    run_explore_synthesis,
    run_mental_object_grader,
    run_mental_object_reader_test,
    run_repair_grounding,
    run_replace_treatment,
    run_rewrite_mental_object,
    run_statement_claim_check,
)
from studio.director.claim_support import apply_support_corrections, step_claim_support
from studio.director.claims import (
    _format_locator,
    check_claim_source_model_match,
    verify_and_store_claims,
    verify_quote_against_source,
)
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
from studio.director.explain import LegacyTeaching, run_explain_pipeline
from studio.director.policy import (
    GrantRefused,
    authorize_depth,
    authorize_grants,
    enforce_claim_ranking_and_background_cap,
    extract_owner_questions,
    find_duplicate_plan_tasks,
    find_mixed_indexing_without_clarification,
    find_ungrounded_claim_names,
    find_ungrounded_details,
    map_questions_to_claims,
    plain_style,
    rank_candidate_claims,
    remove_unbacked_statements,
    resolve_task_model,
    strip_owner_note_echo,
    validate_plan_tasks,
    validate_statement_claim_mapping,
    verify_calculation,
)
from studio.director.schemas import (
    ClaimProposal,
    DistinctnessJudgment,
    EngineerComprehension,
    ExploreBrief,
    GroundingRepairOut,
    MentalObjectGrade,
    MentalObjectRewrite,
    MentalObjectSpec,
    PlanTask,
    TreatmentReplacement,
    TreatmentSpec,
)
from studio.director.tools import ChildToolDeps, fetch_repo_file_list, parse_repo_target
from studio.research import wrap_untrusted

TASK_QUEUE_NAME = "director_tasks"
RUN_QUEUE_NAME = "director_runs"
logger = logging.getLogger("studio.director.explore_steps")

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


_REPO_LINK_RE = re.compile(
    r"https?://(?:huggingface\.co|github\.com|raw\.githubusercontent\.com)/[^\s)\]>\"'`]+"
)


async def _discover_repo_files_for_sources(
    sources: list[Any], *, max_repos: int = 6
) -> tuple[list[dict[str, Any]], str]:
    """List relevant config/code files concurrently for repositories found in *sources*."""
    targets: list[tuple[str, str]] = []
    seen_keys: set[str] = set()

    def _consider(url: str) -> None:
        parsed = parse_repo_target(url)
        if parsed is None:
            return
        sub = parsed.get("subpath") or ""
        dir_sub = sub.rsplit("/", 1)[0] if ("/" in sub and "." in sub.rsplit("/", 1)[-1]) else sub
        key = f"{parsed['provider']}:{parsed['repo_id']}:{dir_sub}"
        if key not in seen_keys:
            seen_keys.add(key)
            targets.append((key, url))

    for src in sources:
        url = str(src["url"] or "")
        _consider(url)

    if not targets:
        return [], ""

    chosen = targets[:max_repos]

    async def _fetch_one(u: str) -> tuple[str, list[dict[str, str]]]:
        try:
            async with asyncio.timeout(12.0):
                return await fetch_repo_file_list(
                    u,
                    resolver=_TEST_FETCH_RESOLVER,
                    transport=_TEST_FETCH_TRANSPORT,
                    max_files=25,
                )
        except Exception:
            return u, []

    results = await asyncio.gather(*(_fetch_one(u) for _, u in chosen))
    repos: list[dict[str, Any]] = []
    lines: list[str] = []
    for label, files in results:
        if not files:
            continue
        repos.append({"repo": label, "files": files})
        lines.append(f"Repository {label}:")
        for f in files[:20]:
            lines.append(f"  - {f['path']} -> {f['raw_url']}")
    return repos, "\n".join(lines)


def _load_project_sources_sync(database_url: str, project_id: uuid.UUID) -> list[Any]:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        return list(
            conn.execute(
                text(
                    "SELECT url, title, content_text FROM source "
                    "WHERE project_id = :pid ORDER BY created_at ASC"
                ),
                {"pid": project_id},
            )
            .mappings()
            .all()
        )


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
                "Audit Round 1 against the Owner note:\n"
                "1) Which MECHANISM step between input and output can we not yet describe "
                "(what inputs/keys are formed, how many items/rows are read per step, how they "
                "are combined/gated, where they enter, and when the mechanism helps or is slower)? "
                "That missing step is the next task—open config and modeling files in the "
                "repositories found.\n"
                "2) Which question of the owner is not answered yet, and which technical term or "
                "acronym may have a second meaning in the owner's subject not yet checked?\n"
                "Keep Round 2 to at most 3 focused tasks so all run concurrently in one wave."
            )
            r1_sources = await asyncio.to_thread(_load_project_sources_sync, cfg.database_url, pid)
            if r1_sources:
                _repos, repo_files_txt = await _discover_repo_files_for_sources(r1_sources)
                if repo_files_txt:
                    prompt_parts.append(
                        "Repositories & config/modeling files already discovered (open relevant "
                        "config and modeling files to fill any missing mechanism step):\n"
                        f"{repo_files_txt}"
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


def _dedup_candidate_claims(
    raw_candidates: list[dict[str, Any]],
    *,
    owner_questions: list[str] | None = None,
    note_text: str = "",
) -> list[dict[str, Any]]:
    seen_c_keys: set[str] = set()
    sorted_candidates = sorted(
        raw_candidates,
        key=lambda c: 0 if c.get("quote_verified") else (1 if c.get("calc_verified") else 2),
    )
    unique: list[dict[str, Any]] = []
    for c in sorted_candidates:
        ckey = " ".join(str(c.get("text") or "").lower().split())[:120]
        if ckey and ckey not in seen_c_keys:
            seen_c_keys.add(ckey)
            unique.append(c)
    if owner_questions is not None or note_text:
        return rank_candidate_claims(unique, owner_questions or [], note_text, limit=16)
    return unique[:16]


_UNCERTAINTY_GAP_RE = re.compile(
    r"\b(?:not\s+established|not\s+yet\s+established|still\s+unsure|unsure\s+(?:how|whether|why|what)|"
    r"not\s+confirmed|not\s+disclosed|cannot\s+(?:determine|verify|confirm)|"
    r"unknown\s+(?:how|whether|what)|unclear\s+(?:how|whether)|remains\s+open|"
    r"beyond\s+its\s+demo)\b",
    re.I,
)


def _uncertainty_hits_in(texts: list[str]) -> list[str]:
    """Uncertainty phrases across claim texts and any legacy synthesis fields."""
    hits: list[str] = []
    seen: set[str] = set()
    for blk in texts:
        for m in _UNCERTAINTY_GAP_RE.finditer(blk or ""):
            phrase = m.group(0).strip()
            if phrase.lower() not in seen:
                seen.add(phrase.lower())
                hits.append(phrase)
    return hits


def _synthesis_texts(synth: SynthesisClaims) -> list[str]:
    """Every text a synthesis payload carries: claims first, legacy fields after."""
    texts = [c.text for c in synth.claims]
    if synth.summary_reply:
        texts.append(synth.summary_reply)
    if synth.mental_object is not None:
        mo = synth.mental_object
        texts.extend(
            [
                mo.summary,
                mo.mechanism,
                mo.picture,
                *mo.maps_to,
                *mo.breaks_at,
                *mo.viewer_can_predict,
            ]
        )
    for tr in synth.treatments or []:
        texts.extend(
            [
                tr.title,
                tr.mental_model,
                tr.spatial_representation,
                tr.what_moves_and_why,
                tr.where_it_breaks,
                tr.viewer_can_predict,
            ]
        )
    return texts


async def _support_checked(
    claims: list[ClaimProposal],
    ledger: list[dict[str, Any]],
    sources: list[Any],
    run_id_str: str,
    project_id_str: str,
) -> tuple[list[dict[str, Any]], list[Any], float, list[dict[str, Any]]]:
    """Run the support check over *ledger* and correct *claims* in place.

    Returns (ledger, log, seconds, usages). One claim that cannot be checked becomes assumed; only
    a failure of the whole step leaves the claims as they are, and that is logged.
    """
    try:
        raw = json.loads(
            await step_claim_support(
                json.dumps(
                    {
                        "ledger": ledger,
                        "run_id": run_id_str,
                        "project_id": project_id_str,
                        "sources": [
                            {
                                "url": str(s.get("url") or ""),
                                "title": str(s.get("title") or ""),
                                "content_text": str(s.get("content_text") or ""),
                            }
                            for s in sources
                        ],
                    }
                )
            )
        )
    except Exception as exc:
        logger.warning("claim support check failed (%s); claims kept as they are", str(exc)[:160])
        return ledger, [], 0.0, []
    apply_support_corrections(raw["ledger"], claims)
    return raw["ledger"], raw["log"], raw["seconds"], raw["usages"]


def _precheck_claims_in_memory(
    claims: list[ClaimProposal], sources: list[Any]
) -> list[dict[str, Any]]:
    """Verify quotes, heading/filename model attribution, and math in memory for C1..Cn."""
    from studio.director.claims import _input_numbers_in_sourced_claims

    src_dicts = [
        {
            "url": str(s["url"] or ""),
            "title": str(s["title"] or ""),
            "content_text": str(s["content_text"] or ""),
        }
        for s in sources
    ]

    def _find_src(url: str | None) -> dict[str, str] | None:
        if not url:
            return None
        tgt = url.strip().rstrip("/")
        for s in src_dicts:
            if s["url"].strip().rstrip("/") == tgt:
                return s
        return None

    checked: list[dict[str, Any]] = []
    sourced_pool: list[dict[str, Any]] = []
    for idx, prop in enumerate(claims, start=1):
        cid = f"C{idx}"
        if prop.calculation is not None and prop.disputed_by is None:
            checked.append(
                {
                    "id": cid,
                    "text": prop.text,
                    "status": "assumed",
                    "quote": None,
                    "locator": None,
                    "source_url": prop.source_url,
                    "mismatch_reason": None,
                }
            )
            continue

        status = "assumed"
        quote = prop.quote
        locator: str | None = None
        mismatch_reason: str | None = None
        src1 = _find_src(prop.source_url)
        if prop.disputed_by is not None and prop.quote:
            src2 = _find_src(prop.disputed_by.source_url)
            loc1 = verify_quote_against_source(src1["content_text"], prop.quote) if src1 else None
            loc2 = (
                verify_quote_against_source(src2["content_text"], prop.disputed_by.quote)
                if src2
                else None
            )
            if loc1 and loc2 and not loc1.negation_before and not loc2.negation_before:
                status = "disputed"
                quote = f'"{loc1.quote}" vs "{loc2.quote}"'
                locator = f"{_format_locator(loc1)} vs {_format_locator(loc2)}"
        elif prop.quote:
            cands = [src1] if src1 is not None else src_dicts
            for cand in cands:
                if cand is None:
                    continue
                loc = verify_quote_against_source(cand["content_text"], prop.quote)
                if loc is not None and not loc.negation_before:
                    ok_model, reason = check_claim_source_model_match(
                        prop.text, loc.heading, cand["url"]
                    )
                    quote = loc.quote
                    locator = _format_locator(loc)
                    if ok_model and not prop.scope_dispute:
                        status = "sourced"
                        sourced_pool.append(
                            {
                                "id": cid,
                                "text": prop.text,
                                "quote": quote,
                                "source_title": cand["title"],
                                "source_url": cand["url"],
                            }
                        )
                    else:
                        mismatch_reason = reason
                    break

        checked.append(
            {
                "id": cid,
                "text": prop.text,
                "status": status,
                "quote": quote,
                "locator": locator,
                "source_url": prop.source_url,
                "mismatch_reason": mismatch_reason,
            }
        )

    for idx, prop in enumerate(claims):
        if prop.calculation is None or prop.disputed_by is not None:
            continue
        ok, _ = verify_calculation(prop.calculation)
        if ok and _input_numbers_in_sourced_claims(prop.calculation, sourced_pool):
            checked[idx]["status"] = "derived"
            checked[idx]["locator"] = "calculation"
    # The recorded subject and unit ride along in the ledger (the support
    # check asks whether the statement's scope matches its source), and a
    # scope dispute recorded by an earlier support check keeps the claim
    # disputed - never sourced - until the repair fixes it.
    for prop, entry in zip(claims, checked, strict=True):
        entry["subject"] = prop.subject
        entry["unit"] = prop.unit
        if prop.scope_dispute:
            entry["status"] = "disputed"
            reason = f"scope dispute: {prop.scope_dispute}"
            entry["mismatch_reason"] = (
                f"{entry['mismatch_reason']}; {reason}" if entry.get("mismatch_reason") else reason
            )
    return checked


async def _run_mechanism_resolution_task(
    *,
    cfg: Settings,
    models_cfg: RuntimeModels,
    pid: uuid.UUID,
    rid: uuid.UUID,
    note: str,
    owner_questions: list[str],
    uncertainty_hits: list[str],
    sources: list[Any],
    failure_ctx: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    """Fresh-context task given question and repo file lists before allowing 'not established'."""
    _repos, repo_files_txt = await _discover_repo_files_for_sources(sources)
    fetched_code_urls = [
        str(s["url"])
        for s in sources
        if any(
            k in str(s["url"]).lower()
            for k in (".py", ".json", "readme", "huggingface.co/", "github.com/")
        )
    ]
    if not repo_files_txt and not fetched_code_urls:
        return [], [], {}

    spec = PlanTask(
        title="Inspect config and modeling files before marking not established",
        goal=(
            "Open config and modeling files from the discovered repositories to establish the "
            "exact mechanism between input and output."
        ),
        instructions=(
            "A draft answer marked part of the mechanism as uncertain/not established "
            f"({', '.join(uncertainty_hits)}). Do NOT repeat 'not established' until you open "
            "and read the config and modeling files below!\n\n"
            f"Owner note: {note}\n"
            "Questions to answer completely:\n- "
            + "\n- ".join(owner_questions or [note])
            + "\n\nWhat to establish from config and modeling code:\n"
            "- What exact inputs/keys are formed (how many neighbouring tokens/items form a key)\n"
            "- How many rows/entries/steps are read or proposed per token\n"
            "- How retrieved values are combined/gated/accepted and where they enter\n\n"
            "Instructions:\n"
            "1) Call fetch_url on the config (.json) and modeling (.py) raw URLs below (and use "
            "read_source_lines on long files around forward/lookup/gate/layer loops).\n"
            "2) Record exact verbatim quotes via propose_claim and save_note.\n\n"
            + (f"Discovered repository file lists:\n{repo_files_txt}\n\n" if repo_files_txt else "")
            + (
                "Already-saved config/code/repo URLs (use read_source_lines if unread):\n- "
                + "\n- ".join(fetched_code_urls[:12])
                if fetched_code_urls
                else ""
            )
        ),
        capabilities=["web.search", "web.fetch", "note.write", "claim.write"],
        needs_images=False,
        expected_artifact="mechanism_claims",
    )
    deps = ChildToolDeps(
        database_url=cfg.database_url,
        run_id=rid,
        project_id=pid,
        task_id=None,
        capabilities=frozenset({"web.search", "web.fetch", "note.write", "claim.write"}),
        task_title=spec.title,
        task_goal=spec.goal,
        request_limit=12,
        read_only_sources=False,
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
    note_lines = [f"- Mechanism file inspection: {summary}"] if summary else []
    return deps.proposed_claims, note_lines, usage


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
        request_limit=10,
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


def _models_for_steps() -> RuntimeModels:
    """Runtime models for a step body; never passed through step arguments."""
    models_cfg, _ = load_runtime_config(get_runtime_settings())
    return models_cfg


def _failure_ctx_for(run_id_str: str, project_id_str: str) -> dict[str, Any]:
    return {
        "database_url": get_runtime_settings().database_url,
        "run_id": uuid.UUID(run_id_str),
        "project_id": uuid.UUID(project_id_str),
    }


@DBOS.step(name="director.synthesize.claims", preemptible=True)
async def _step_synth_claims(synth_prompt: str, run_id_str: str, project_id_str: str) -> str:
    """The claims-only synthesis call, on its own durable step."""
    models_cfg = await asyncio.to_thread(_models_for_steps)
    out, usage = await run_explore_synthesis(
        synth_prompt, models_cfg, failure_ctx=_failure_ctx_for(run_id_str, project_id_str)
    )
    return json.dumps({"output": out.model_dump(), "usage": usage})


@DBOS.step(name="director.synthesize.targeted_questions", preemptible=True)
async def _step_targeted_questions(payload_json: str) -> str:
    p = json.loads(payload_json)
    cfg = get_runtime_settings()
    models_cfg = await asyncio.to_thread(_models_for_steps)
    pid = uuid.UUID(p["project_id"])
    sources = await asyncio.to_thread(_load_project_sources_sync, cfg.database_url, pid)
    claims, notes, usage = await _run_targeted_open_questions_task(
        cfg=cfg,
        models_cfg=models_cfg,
        pid=pid,
        rid=uuid.UUID(p["run_id"]),
        unanswered_questions=p["unanswered_questions"],
        sources=sources,
        failure_ctx=_failure_ctx_for(p["run_id"], p["project_id"]),
    )
    return json.dumps({"claims": claims, "notes": notes, "usage": usage})


@DBOS.step(name="director.synthesize.mechanism_resolution", preemptible=True)
async def _step_mechanism_resolution(payload_json: str) -> str:
    p = json.loads(payload_json)
    cfg = get_runtime_settings()
    models_cfg = await asyncio.to_thread(_models_for_steps)
    pid = uuid.UUID(p["project_id"])
    sources = await asyncio.to_thread(_load_project_sources_sync, cfg.database_url, pid)
    claims, notes, usage = await _run_mechanism_resolution_task(
        cfg=cfg,
        models_cfg=models_cfg,
        pid=pid,
        rid=uuid.UUID(p["run_id"]),
        note=p["note"],
        owner_questions=p["owner_questions"],
        uncertainty_hits=p["uncertainty_hits"],
        sources=sources,
        failure_ctx=_failure_ctx_for(p["run_id"], p["project_id"]),
    )
    return json.dumps({"claims": claims, "notes": notes, "usage": usage})


@DBOS.step(name="director.check.mo_reader", preemptible=True)
async def _step_mo_reader(payload_json: str) -> str:
    p = json.loads(payload_json)
    models_cfg = await asyncio.to_thread(_models_for_steps)
    out, usage = await run_mental_object_reader_test(
        MentalObjectSpec.model_validate(p["mental_object"]),
        models_cfg,
        failure_ctx=_failure_ctx_for(p["run_id"], p["project_id"]),
    )
    return json.dumps({"output": out.model_dump(), "usage": usage})


@DBOS.step(name="director.check.mo_grader", preemptible=True)
async def _step_mo_grader(payload_json: str) -> str:
    p = json.loads(payload_json)
    models_cfg = await asyncio.to_thread(_models_for_steps)
    out, usage = await run_mental_object_grader(
        p["goal_text"],
        p["owner_questions"],
        [ClaimProposal.model_validate(c) for c in p["claims"]],
        MentalObjectSpec.model_validate(p["mental_object"]),
        EngineerComprehension.model_validate(p["comprehension"]),
        models_cfg,
        failure_ctx=_failure_ctx_for(p["run_id"], p["project_id"]),
    )
    return json.dumps({"output": out.model_dump(), "usage": usage})


@DBOS.step(name="director.check.mo_rewrite", preemptible=True)
async def _step_mo_rewrite(payload_json: str) -> str:
    p = json.loads(payload_json)
    models_cfg = await asyncio.to_thread(_models_for_steps)
    out, usage = await run_rewrite_mental_object(
        p["goal_text"],
        p["owner_questions"],
        [ClaimProposal.model_validate(c) for c in p["claims"]],
        MentalObjectSpec.model_validate(p["mental_object"]),
        MentalObjectGrade.model_validate(p["grade"]),
        p["evidence_context"],
        models_cfg,
        failure_ctx=_failure_ctx_for(p["run_id"], p["project_id"]),
    )
    return json.dumps({"output": out.model_dump(), "usage": usage})


@DBOS.step(name="director.check.distinctness", preemptible=True)
async def _step_distinctness(payload_json: str) -> str:
    p = json.loads(payload_json)
    models_cfg = await asyncio.to_thread(_models_for_steps)
    out, usage = await run_distinctness_judge(
        [TreatmentSpec.model_validate(t) for t in p["treatments"]],
        models_cfg,
        failure_ctx=_failure_ctx_for(p["run_id"], p["project_id"]),
    )
    return json.dumps({"output": out.model_dump(), "usage": usage})


@DBOS.step(name="director.check.replace_treatment", preemptible=True)
async def _step_replace_treatment(payload_json: str) -> str:
    p = json.loads(payload_json)
    models_cfg = await asyncio.to_thread(_models_for_steps)
    out, usage = await run_replace_treatment(
        p["goal_text"],
        [TreatmentSpec.model_validate(t) for t in p["treatments"]],
        p["replace_index"],
        p["reason"],
        models_cfg,
        mental_object=MentalObjectSpec.model_validate(p["mental_object"]),
        claims=[ClaimProposal.model_validate(c) for c in p["claims"]],
        evidence_context=p["evidence_context"],
        failure_ctx=_failure_ctx_for(p["run_id"], p["project_id"]),
    )
    return json.dumps({"output": out.model_dump(), "usage": usage})


@DBOS.step(name="director.check.statement_claim", preemptible=True)
async def _step_statement_claim(payload_json: str) -> str:
    p = json.loads(payload_json)
    models_cfg = await asyncio.to_thread(_models_for_steps)
    out, usage = await run_statement_claim_check(
        p["goal_text"],
        p["owner_questions"],
        p["claims_with_meta"],
        p["summary_reply"],
        MentalObjectSpec.model_validate(p["mental_object"]),
        [TreatmentSpec.model_validate(t) for t in p["treatments"]],
        models_cfg,
        failure_ctx=_failure_ctx_for(p["run_id"], p["project_id"]),
    )
    return json.dumps({"output": out.model_dump(), "usage": usage})


@DBOS.step(name="director.check.repair_grounding", preemptible=True)
async def _step_repair_grounding(payload_json: str) -> str:
    p = json.loads(payload_json)
    models_cfg = await asyncio.to_thread(_models_for_steps)
    out, usage = await run_repair_grounding(
        p["prompt"], models_cfg, failure_ctx=_failure_ctx_for(p["run_id"], p["project_id"])
    )
    return json.dumps({"output": out.model_dump(), "usage": usage})


async def step_synthesize_and_judge(
    project_id_str: str,
    run_id_str: str,
    note: str,
    outcomes_json: str,
) -> str:
    """Claims-only synthesis, the explain-first pipeline, and the kept checks.

    Each model call runs on its own DBOS step, so a crash repeats only one
    call. Called directly (tests) the step wrappers run as plain functions.
    """
    cfg = get_runtime_settings()
    pid = uuid.UUID(project_id_str)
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

    goal_text = str(summary_data["project"]["goal"] or note)
    owner_questions = extract_owner_questions(note)
    raw_candidates = [c for o in outcomes for c in (o.get("proposed_claims") or [])]
    candidate_claims = _dedup_candidate_claims(
        raw_candidates, owner_questions=owner_questions, note_text=note
    )
    question_map = map_questions_to_claims(
        owner_questions, candidate_claims, context_text=f"{note} {goal_text}"
    )
    unanswered_questions = [q["question"] for q in question_map if not q["answered"]]

    usages: list[dict[str, Any]] = []
    extra_task_blocks: list[str] = []
    if unanswered_questions and sources:
        tgt = json.loads(
            await _step_targeted_questions(
                json.dumps(
                    {
                        "run_id": run_id_str,
                        "project_id": project_id_str,
                        "unanswered_questions": unanswered_questions,
                    }
                )
            )
        )
        usages.append(tgt["usage"])
        logger.info(
            "explore step=%s model=%s elapsed=%.1fs in=%s out=%s",
            tgt["usage"].get("step"),
            tgt["usage"].get("model"),
            float(tgt["usage"].get("elapsed_s") or 0.0),
            tgt["usage"].get("input_tokens"),
            tgt["usage"].get("output_tokens"),
        )
        extra_task_blocks.extend(tgt["notes"])
        if tgt["claims"]:
            raw_candidates.extend(tgt["claims"])
            candidate_claims = _dedup_candidate_claims(
                raw_candidates, owner_questions=owner_questions, note_text=note
            )
            question_map = map_questions_to_claims(
                owner_questions, candidate_claims, context_text=f"{note} {goal_text}"
            )

    def _build_evidence_context(
        cands: list[dict[str, Any]],
        q_map: list[dict[str, Any]],
        srcs: list[Any],
        t_notes: list[str],
    ) -> tuple[str, str, str]:
        claim_kw = " ".join(f"{c.get('text', '')} {c.get('quote', '')}" for c in cands)
        match_query = f"{note} {claim_kw}"
        from studio.director.tools import _excerpt_matching_lines

        claim_urls = {str(c.get("source_url") or "").strip() for c in cands if c.get("source_url")}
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
                k in low for k in ("modeling_", "/inference/", "configuration_")
            ) or low.endswith(".py"):
                score += 45
            if low.endswith("config.json"):
                score += 35
            if any(
                k in low
                for k in (
                    "readme",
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
                score += 20
            if "safetensors.index.json" in low:
                score -= 20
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
            size_tier = 0 if text_len <= 8000 else 1
            return (-score, size_tier, -text_len)

        ranked_sources = sorted(srcs, key=_source_rank)
        wrapped_sources: list[str] = []
        for s in ranked_sources[:6]:
            full = str(s["content_text"] or "")
            url_low = str(s["url"] or "").lower()
            is_code_or_cfg = url_low.endswith((".py", ".json"))
            max_ex = 1400 if is_code_or_cfg else 1000
            if len(full) <= max_ex:
                excerpt = full
            else:
                head = full[:300]
                matched = _excerpt_matching_lines(
                    full,
                    match_query,
                    max_chars=1050 if is_code_or_cfg else 700,
                    include_line_numbers=False,
                )
                excerpt = f"{head}\n...\n{matched}"
            wrapped, _ = wrap_untrusted(excerpt, source=str(s["url"]))
            wrapped_sources.append(f"Source: {s['title']} ({s['url']})\n{wrapped}")

        t_blocks = []
        for o in outcomes:
            status = o.get("status", "unknown")
            sum_txt = str(o.get("summary") or "")[:900]
            if status == "done":
                t_blocks.append(f"- Task '{o.get('title')}' (done): {sum_txt}")
            elif status == "partial":
                t_blocks.append(
                    f"- Task '{o.get('title')}' (partial; {o.get('reason') or 'incomplete'}): "
                    f"{sum_txt}"
                )
            elif status == "cancelled":
                t_blocks.append(
                    f"- Task '{o.get('title')}' was stopped by David; partial notes kept if any."
                )
            else:
                t_blocks.append(
                    f"- Task '{o.get('title')}' ended incomplete "
                    f"({o.get('error', 'error')}); rely on newer completed tasks and sources below."
                )
            for note_item in (o.get("notes") or [])[-2:]:
                if isinstance(note_item, dict):
                    nt = str(note_item.get("title") or "").strip()
                    ns = str(note_item.get("summary") or "")[:240].strip()
                    nf = "; ".join(str(f)[:150] for f in (note_item.get("findings") or [])[:3] if f)
                    if ns or nf:
                        t_blocks.append(
                            f"  * Note '{nt}': {ns}" + (f" | Findings: {nf}" if nf else "")
                        )
        t_blocks.extend(t_notes)
        if not t_blocks:
            for art in summary_data.get("artifacts", []):
                if art.get("kind") == "task_note" and isinstance(art.get("content"), dict):
                    c = art["content"]
                    if c.get("summary"):
                        t_blocks.append(
                            f"- Prior task '{art.get('title')}' (done): {c.get('summary')}"
                        )

        q_lines = []
        for item in q_map:
            ans_texts = "; ".join(str(c.get("text") or "")[:140] for c in item["claims"][:4])
            q_lines.append(
                f"- Question: {item['question']}\n"
                f"  Covered: {item['answered']} | "
                f"Claims: {ans_texts or '(none yet — check sources)'}"
            )

        compact_cands = []
        for c in cands:
            tag = (
                "verified"
                if c.get("quote_verified")
                else ("calc" if c.get("calc_verified") else "unverified")
            )
            line = f"- [{tag}] {c.get('text')}"
            if c.get("quote"):
                line += f" | quote={str(c['quote'])[:220]!r}"
            if c.get("source_url"):
                line += f" | url={c['source_url']}"
            if c.get("calculation"):
                line += f" | calc={json.dumps(c['calculation'])}"
            compact_cands.append(line)

        ev_block = (
            "Owner questions & claim coverage (answer ALL of these):\n"
            + ("\n".join(q_lines) or "(none)")
            + "\n\nTask outcomes:\n"
            + ("\n".join(t_blocks) or "(none)")
            + "\n\nCandidate claims from tasks (ranked by question relevance):\n"
            + ("\n".join(compact_cands) or "(none)")
            + "\n\nFetched source texts (untrusted evidence; copy quotes verbatim):\n"
            + ("\n\n".join(wrapped_sources) or "(no web pages fetched)")
        )
        compact_ev = (
            "Owner questions:\n"
            + ("\n".join(q_lines) or "(none)")
            + "\n\nCandidate claims:\n"
            + ("\n".join(compact_cands) or "(none)")
            + "\n\nTask outcomes:\n"
            + ("\n".join(t_blocks) or "(none)")
            + "\n\nTop source excerpts:\n"
            + ("\n\n".join(wrapped_sources[:3]) or "(none)")
        )
        return ev_block, compact_ev, "\n".join(t_blocks)

    evidence_block, compact_evidence, task_summary_text = _build_evidence_context(
        candidate_claims, question_map, sources, extra_task_blocks
    )
    synth_prompt = (
        f"Project: {summary_data['project']['title']}\n"
        f"Goal: {summary_data['project']['goal']}\n"
        f"Owner note: {note}\n\n"
        f"{evidence_block}"
    )

    def _log_usage(u: dict[str, Any]) -> None:
        logger.info(
            "explore step=%s model=%s elapsed=%.1fs in=%s out=%s",
            u.get("step"),
            u.get("model"),
            float(u.get("elapsed_s") or 0.0),
            u.get("input_tokens"),
            u.get("output_tokens"),
        )

    # 1. Synthesis produces the claim ledger and nothing else.
    synth_raw = json.loads(await _step_synth_claims(synth_prompt, run_id_str, project_id_str))
    synth = SynthesisClaims.model_validate(synth_raw["output"])
    usages.append(synth_raw["usage"])
    _log_usage(synth_raw["usage"])
    ledger = _precheck_claims_in_memory(synth.claims, sources)

    # 2. Before leaving any "not established" / uncertainty, run ONE fresh-context
    # task with the question, discovered repo file lists, and config/modeling
    # instructions, then synthesize the claims again.
    uncertainty_hits = _uncertainty_hits_in(_synthesis_texts(synth))
    if uncertainty_hits and sources:
        mech = json.loads(
            await _step_mechanism_resolution(
                json.dumps(
                    {
                        "run_id": run_id_str,
                        "project_id": project_id_str,
                        "note": note,
                        "owner_questions": owner_questions,
                        "uncertainty_hits": uncertainty_hits,
                    }
                )
            )
        )
        if mech["usage"]:
            usages.append(mech["usage"])
            _log_usage(mech["usage"])
        extra_task_blocks.extend(mech["notes"])
        if mech["claims"] or mech["notes"]:
            sources = await asyncio.to_thread(_load_project_sources_sync, cfg.database_url, pid)
            if mech["claims"]:
                raw_candidates.extend(mech["claims"])
            candidate_claims = _dedup_candidate_claims(
                raw_candidates, owner_questions=owner_questions, note_text=note
            )
            question_map = map_questions_to_claims(
                owner_questions, candidate_claims, context_text=f"{note} {goal_text}"
            )
            (
                evidence_block,
                compact_evidence,
                task_summary_text,
            ) = _build_evidence_context(candidate_claims, question_map, sources, extra_task_blocks)
            synth_prompt2 = (
                f"Project: {summary_data['project']['title']}\n"
                f"Goal: {summary_data['project']['goal']}\n"
                f"Owner note: {note}\n\n"
                f"{evidence_block}"
            )
            synth_raw2 = json.loads(
                await _step_synth_claims(synth_prompt2, run_id_str, project_id_str)
            )
            synth = SynthesisClaims.model_validate(synth_raw2["output"])
            usages.append(synth_raw2["usage"])
            _log_usage(synth_raw2["usage"])
            ledger = _precheck_claims_in_memory(synth.claims, sources)

    # 2b. Support check: the cited quote must SHOW each claim, part by part.
    # This runs BEFORE the explanation and the treatments are written, so they
    # see only the corrected claims.
    ledger, support_log, support_seconds, support_usages = await _support_checked(
        synth.claims, ledger, sources, run_id_str, project_id_str
    )
    usages.extend(support_usages)

    # 3. The explain-first pipeline: free drafts, pick with real faults, one
    # rewrite, the typed stored fields, the divide, and the four treatments.
    # Legacy synthesis fields are the fallback when an explain call fails.
    explain = await run_explain_pipeline(
        owner_words=note,
        goal=goal_text,
        facts=ledger,
        owner_questions=owner_questions,
        legacy=LegacyTeaching(
            mental_object=synth.mental_object,
            treatments=synth.treatments,
            summary_reply=synth.summary_reply,
        ),
        run_id=run_id_str,
        project_id=project_id_str,
    )
    usages.extend(explain.usages)
    for u in explain.usages:
        _log_usage(u)
    brief = ExploreBrief(
        claims=synth.claims,
        mental_object=explain.mental_object,
        treatments=list(explain.treatments),
        summary_reply=(
            plain_style(strip_owner_note_echo(explain.summary_reply, note))
            if explain.summary_reply.strip()
            else "Research brief and four treatments ready."
        ),
    )

    # Run independent MO comprehension loop and treatment distinctness loop in parallel.
    async def _run_mo_loop() -> tuple[Any, list[dict[str, Any]], list[dict[str, Any]]]:
        mo_cur = brief.mental_object
        history: list[dict[str, Any]] = []
        loop_usages: list[dict[str, Any]] = []
        for mo_attempt in range(2):
            comp_raw = json.loads(
                await _step_mo_reader(
                    json.dumps(
                        {
                            "run_id": run_id_str,
                            "project_id": project_id_str,
                            "mental_object": mo_cur.model_dump(),
                        }
                    )
                )
            )
            comp = EngineerComprehension.model_validate(comp_raw["output"])
            loop_usages.append(comp_raw["usage"])
            grade_raw = json.loads(
                await _step_mo_grader(
                    json.dumps(
                        {
                            "run_id": run_id_str,
                            "project_id": project_id_str,
                            "goal_text": goal_text,
                            "owner_questions": owner_questions,
                            "claims": [c.model_dump() for c in brief.claims],
                            "mental_object": mo_cur.model_dump(),
                            "comprehension": comp.model_dump(),
                        }
                    )
                )
            )
            grade = MentalObjectGrade.model_validate(grade_raw["output"])
            loop_usages.append(grade_raw["usage"])
            history.append(
                {
                    "attempt": mo_attempt,
                    "passed": grade.passed,
                    "gaps": grade.gaps,
                    "feedback": grade.feedback,
                }
            )
            if grade.passed or mo_attempt == 1:
                break
            try:
                rw_raw = json.loads(
                    await _step_mo_rewrite(
                        json.dumps(
                            {
                                "run_id": run_id_str,
                                "project_id": project_id_str,
                                "goal_text": goal_text,
                                "owner_questions": owner_questions,
                                "claims": [c.model_dump() for c in brief.claims],
                                "mental_object": mo_cur.model_dump(),
                                "grade": grade.model_dump(),
                                "evidence_context": compact_evidence,
                            }
                        )
                    )
                )
                loop_usages.append(rw_raw["usage"])
                mo_cur = MentalObjectRewrite.model_validate(rw_raw["output"]).mental_object
            except ModelRepairFailed:
                break
        return mo_cur, history, loop_usages

    async def _run_distinctness_loop() -> tuple[
        list[TreatmentSpec], list[dict[str, Any]], list[dict[str, Any]]
    ]:
        trs = list(brief.treatments)
        history: list[dict[str, Any]] = []
        loop_usages: list[dict[str, Any]] = []
        for attempt in range(3):
            judge_raw = json.loads(
                await _step_distinctness(
                    json.dumps(
                        {
                            "run_id": run_id_str,
                            "project_id": project_id_str,
                            "treatments": [t.model_dump() for t in trs],
                        }
                    )
                )
            )
            judgment = DistinctnessJudgment.model_validate(judge_raw["output"])
            loop_usages.append(judge_raw["usage"])
            history.append({"attempt": attempt, **judgment.model_dump()})
            if judgment.all_distinct or attempt == 2:
                break
            pair = judgment.duplicate_pair or [0, 3]
            replace_idx = pair[1] if len(pair) >= 2 and 0 <= pair[1] <= 3 else 3
            repl_raw = json.loads(
                await _step_replace_treatment(
                    json.dumps(
                        {
                            "run_id": run_id_str,
                            "project_id": project_id_str,
                            "goal_text": goal_text,
                            "treatments": [t.model_dump() for t in trs],
                            "replace_index": replace_idx,
                            "reason": judgment.reason,
                            "mental_object": brief.mental_object.model_dump(),
                            "claims": [c.model_dump() for c in brief.claims],
                            "evidence_context": compact_evidence,
                        }
                    )
                )
            )
            loop_usages.append(repl_raw["usage"])
            trs[replace_idx] = TreatmentReplacement.model_validate(repl_raw["output"]).treatment
        return trs, history, loop_usages

    (
        (mo_final, mo_check_history, mo_usages),
        (treatments, judge_history, dj_usages),
    ) = await asyncio.gather(_run_mo_loop(), _run_distinctness_loop())
    brief.mental_object = mo_final
    usages.extend(mo_usages)
    usages.extend(dj_usages)
    for u in [*mo_usages, *dj_usages]:
        _log_usage(u)

    # Second-model statement-to-claim audit + code checks (1 repair of the
    # sentences concerned, then removal; the result is never lost — ADR 0007).
    all_source_texts = [str(s["content_text"] or "") for s in sources]
    grounding_evidence = [note, goal_text, task_summary_text, *all_source_texts]

    def _run_code_checks(
        cur_claims: list[ClaimProposal], cur_brief: Any, cur_treatments: list[TreatmentSpec]
    ) -> dict[str, Any]:
        prechecked = _precheck_claims_in_memory(cur_claims, sources)
        mismatches = [
            f"{c['id']}: {c['mismatch_reason']}" for c in prechecked if c.get("mismatch_reason")
        ]
        bad_c_names = find_ungrounded_claim_names(cur_claims, grounding_evidence)
        ungr = find_ungrounded_details(
            cur_brief.mental_object,
            cur_treatments,
            cur_claims,
            evidence_texts=grounding_evidence,
            summary_reply=cur_brief.summary_reply,
        )
        out_texts = [
            cur_brief.summary_reply,
            cur_brief.mental_object.summary,
            cur_brief.mental_object.mechanism,
            cur_brief.mental_object.picture,
            *cur_brief.mental_object.maps_to,
            *cur_brief.mental_object.breaks_at,
            *cur_brief.mental_object.viewer_can_predict,
        ]
        for tr in cur_treatments:
            out_texts.extend(
                [
                    tr.title,
                    tr.mental_model,
                    tr.spatial_representation,
                    tr.what_moves_and_why,
                    tr.where_it_breaks,
                    tr.viewer_can_predict,
                ]
            )
        idx_warns = find_mixed_indexing_without_clarification(
            cur_claims, out_texts, source_texts=all_source_texts
        )
        return {
            "prechecked": prechecked,
            "mismatches": mismatches,
            "bad_claim_names": bad_c_names,
            "ungrounded": ungr,
            "indexing": idx_warns,
        }

    code_chk = _run_code_checks(brief.claims, brief, treatments)
    stmt_raw = json.loads(
        await _step_statement_claim(
            json.dumps(
                {
                    "run_id": run_id_str,
                    "project_id": project_id_str,
                    "goal_text": goal_text,
                    "owner_questions": owner_questions,
                    "claims_with_meta": code_chk["prechecked"],
                    "summary_reply": brief.summary_reply,
                    "mental_object": brief.mental_object.model_dump(),
                    "treatments": [t.model_dump() for t in treatments],
                }
            )
        )
    )
    stmt_out = StatementClaimCheckOut.model_validate(stmt_raw["output"])
    usages.append(stmt_raw["usage"])
    _log_usage(stmt_raw["usage"])

    valid_ids = {c["id"] for c in code_chk["prechecked"]}
    verified_ids = {
        c["id"] for c in code_chk["prechecked"] if c["status"] in ("sourced", "derived", "disputed")
    }
    stmt_validation = validate_statement_claim_mapping(
        [s.model_dump() for s in stmt_out.statements],
        valid_ids,
        verified_ids,
    )
    bg_assessed = [a.claim_id for a in stmt_out.claim_assessments if a.role == "background"]
    excess_bg = bool(
        len(brief.claims) > 3
        and len(bg_assessed) * 3 > len(brief.claims)
        and any(c not in set(bg_assessed) for c in valid_ids)
    )

    needs_repair = bool(
        stmt_validation["unbacked"]
        or stmt_validation["invalid_ids"]
        or code_chk["mismatches"]
        or code_chk["bad_claim_names"]
        or code_chk["ungrounded"]["numbers"]
        or code_chk["ungrounded"]["proper_names"]
        or code_chk["indexing"]
        or excess_bg
    )
    if needs_repair:
        unbacked_desc = [
            f'- [{u["section"]}] "{u["statement"]}" '
            f"(missing/invalid IDs: {u['invalid_claim_ids']}, reason: {u['reason']})"
            for u in stmt_validation["unbacked"]
        ]
        repair_claims_json = json.dumps(
            [{k: v for k, v in c.items() if not k.startswith("_")} for c in code_chk["prechecked"]],
            indent=1,
        )
        repair_prompt = (
            f"Owner note: {note}\n\n"
            f"Current summary_reply (must remain <= 120 words and 100% claim-backed):\n"
            f"{brief.summary_reply}\n\n"
            f"Unbacked factual statements across message/mental_object/treatments. "
            f"Repair ONLY the quoted sentences so they are true to the claims; keep "
            f"every other word unchanged (fix, cite a real claim, or remove):\n"
            + ("\n".join(unbacked_desc) or "(none)")
            + "\n\n"
            f"Invalid/nonexistent claim IDs cited: {stmt_validation['invalid_ids']}\n"
            f"Claim subject, scope or model-version mismatches (name the exact subject the claim "
            f"is about, or drop it): {code_chk['mismatches']}\n"
            f"Numbering convention issues: {code_chk['indexing']}\n"
            f"Excess background claims (keep background <= 1/3 and rank direct answers first): "
            f"{bg_assessed if excess_bg else []}\n"
            f"Flagged proper names in claim text not in sources: {code_chk['bad_claim_names']}\n"
            f"Flagged numbers not in claims: {code_chk['ungrounded']['numbers']}\n"
            f"Flagged proper names not in claims/sources/note: "
            f"{code_chk['ungrounded']['proper_names']}\n\n"
            f"Current claims (C1..Cn):\n{repair_claims_json}\n\n"
            f"Current mental_object:\n{json.dumps(brief.mental_object.model_dump(), indent=1)}\n\n"
            f"Current treatments:\n{json.dumps([t.model_dump() for t in treatments], indent=1)}\n\n"
            f"{compact_evidence}"
        )
        try:
            rep_raw = json.loads(
                await _step_repair_grounding(
                    json.dumps(
                        {
                            "run_id": run_id_str,
                            "project_id": project_id_str,
                            "prompt": repair_prompt,
                        }
                    )
                )
            )
            repaired = GroundingRepairOut.model_validate(rep_raw["output"])
            usages.append(rep_raw["usage"])
            _log_usage(rep_raw["usage"])
            # The repair may have rewritten claims or their quotes: check those again, or an
            # unsupported claim comes back as sourced.
            _, again_log, again_seconds, again_usages = await _support_checked(
                repaired.claims,
                _precheck_claims_in_memory(repaired.claims, sources),
                sources,
                run_id_str,
                project_id_str,
            )
            support_log.extend(again_log)
            support_seconds += again_seconds
            usages.extend(again_usages)
            brief.claims = repaired.claims
            brief.mental_object = repaired.mental_object
            treatments = list(repaired.treatments)
            if repaired.summary_reply and repaired.summary_reply.strip():
                brief.summary_reply = plain_style(
                    strip_owner_note_echo(repaired.summary_reply, note)
                )

            code_chk = _run_code_checks(brief.claims, brief, treatments)
            stmt_raw2 = json.loads(
                await _step_statement_claim(
                    json.dumps(
                        {
                            "run_id": run_id_str,
                            "project_id": project_id_str,
                            "goal_text": goal_text,
                            "owner_questions": owner_questions,
                            "claims_with_meta": code_chk["prechecked"],
                            "summary_reply": brief.summary_reply,
                            "mental_object": brief.mental_object.model_dump(),
                            "treatments": [t.model_dump() for t in treatments],
                        }
                    )
                )
            )
            stmt_out = StatementClaimCheckOut.model_validate(stmt_raw2["output"])
            usages.append(stmt_raw2["usage"])
            _log_usage(stmt_raw2["usage"])
            valid_ids = {c["id"] for c in code_chk["prechecked"]}
            verified_ids = {
                c["id"]
                for c in code_chk["prechecked"]
                if c["status"] in ("sourced", "derived", "disputed")
            }
            stmt_validation = validate_statement_claim_mapping(
                [s.model_dump() for s in stmt_out.statements],
                valid_ids,
                verified_ids,
            )
        except ModelRepairFailed:
            pass

    # Strip any factual statement still lacking a valid backing claim after 1 repair.
    removed_statements: list[str] = []
    if stmt_validation["unbacked"]:
        brief, treatments, removed_statements = remove_unbacked_statements(
            brief,
            treatments,
            stmt_validation["unbacked"],
            fallback_claims=brief.claims,
        )

    # Enforce claim ranking by helpfulness to owner questions and background <= 1/3.
    ranked_claims, id_map, ranking_stats = enforce_claim_ranking_and_background_cap(
        brief.claims,
        [a.model_dump() for a in stmt_out.claim_assessments],
        owner_questions,
        note,
        stmt_validation["entries"],
    )
    brief.claims = ranked_claims
    for entry in stmt_validation["entries"]:
        entry["claim_ids"] = [id_map[cid] for cid in entry["claim_ids"] if cid in id_map]
    final_check = _run_code_checks(brief.claims, brief, treatments)
    grounding_warnings: dict[str, list[str]] = {}
    if (
        final_check["bad_claim_names"]
        or final_check["ungrounded"]["numbers"]
        or final_check["ungrounded"]["proper_names"]
        or final_check["indexing"]
        or final_check["mismatches"]
    ):
        grounding_warnings = {
            "claim_names": final_check["bad_claim_names"],
            "numbers": final_check["ungrounded"]["numbers"],
            "proper_names": final_check["ungrounded"]["proper_names"],
            "indexing": final_check["indexing"],
            "model_mismatches": final_check["mismatches"],
        }

    return json.dumps(
        {
            "brief": brief.model_dump(),
            "treatments": [t.model_dump() for t in treatments],
            "judge_history": judge_history,
            "mo_check_history": mo_check_history,
            "statement_claim_map": {
                "statements": stmt_validation["entries"],
                "invalid_ids_dropped": stmt_validation["invalid_ids"],
                "removed_statements": removed_statements,
                "ranking_stats": ranking_stats,
            },
            "grounding_warnings": grounding_warnings,
            "claim_support": {"log": support_log, "seconds": support_seconds},
            "explain": {
                "explanation": explain.explanation,
                "warnings": explain.warnings,
                "fallback": explain.fallback,
            },
            "usages": usages,
        }
    )


def candidate_slots(
    conn: Connection, *, project_id: uuid.UUID, run_id: uuid.UUID, count: int
) -> list[tuple[uuid.UUID, int]]:
    """The (id, position) a research run gives its *count* candidates.

    A project's very first research run keeps the legacy scheme
    (``candidate:<project>:<pos>``) so the rows already stored keep their
    ids; every later run is scoped to itself (``candidate:<project>:<run>:
    <pos>``) and its positions continue after the project's current maximum,
    so a second note adds new candidates instead of renaming the first
    round's (seen live 2026-12-19). Callers store the returned ids (the
    ``candidates:<run>`` effect result); the handoff and the title step read
    them from there instead of recomputing from position.
    """
    run_row = conn.execute(
        text("SELECT created_at FROM run WHERE id = :id"), {"id": run_id}
    ).first()
    first = run_row is None
    if run_row is not None:
        earlier = conn.execute(
            text(
                "SELECT 1 FROM run WHERE project_id = :pid "
                "AND kind IN ('explore', 'more') "
                "AND (created_at, id) < (:created, :rid) LIMIT 1"
            ),
            {"pid": project_id, "created": run_row[0], "rid": run_id},
        ).first()
        first = earlier is None
    if first:
        return [(det_uuid(f"candidate:{project_id}:{pos}"), pos) for pos in range(count)]
    base = conn.execute(
        text("SELECT COALESCE(MAX(position), -1) + 1 FROM candidate WHERE project_id = :pid"),
        {"pid": project_id},
    ).scalar_one()
    return [
        (det_uuid(f"candidate:{project_id}:{run_id}:{pos}"), base + pos) for pos in range(count)
    ]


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
        if payload.get("statement_claim_map"):
            scm = payload["statement_claim_map"]
            save_artifact(
                cfg.database_url,
                effect_key=f"statement_claim_map:{run_id_str}",
                artifact_id=det_uuid(f"statement_claim_map:{run_id_str}"),
                project_id=pid,
                run_id=rid,
                task_id=None,
                kind="statement_claim_map",
                title="Statement-to-claim mapping",
                content=scm,
                search_text=json.dumps(scm),
            )
        if payload.get("claim_support"):
            cs = payload["claim_support"]
            save_artifact(
                cfg.database_url,
                effect_key=f"claim_support:{run_id_str}",
                artifact_id=det_uuid(f"claim_support:{run_id_str}"),
                project_id=pid,
                run_id=rid,
                task_id=None,
                kind="claim_support",
                title="Claim support check",
                content=cs,
                search_text=json.dumps(cs)[:4000],
            )

        def _upsert_candidates(conn: Connection) -> dict[str, Any]:
            # Candidates belong to this run (the first research run of a
            # project keeps the legacy ids); a candidate that already has a
            # revision is never overwritten.
            now = utcnow()
            slots = candidate_slots(conn, project_id=pid, run_id=rid, count=len(treatments))
            cand_ids: list[str] = []
            positions: list[int] = []
            for (cid, position), tr in zip(slots, treatments, strict=True):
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
                        WHERE NOT EXISTS (
                            SELECT 1 FROM revision WHERE revision.candidate_id = candidate.id
                        )
                        """
                    ),
                    {
                        "id": cid,
                        "pid": pid,
                        "title": plain_style(tr.title, max_len=250),
                        "idea": plain_style(idea_text),
                        "pos": position,
                        "now": now,
                    },
                )
                cand_ids.append(str(cid))
                positions.append(position)
            return {"candidate_ids": cand_ids, "positions": positions}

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
