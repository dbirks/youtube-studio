"""DBOS steps for audio transcription, transcript cleanup, triage, and card answers."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from dbos import DBOS
from sqlalchemy import text
from sqlalchemy.engine import Connection

from studio.capture.storage import ChunkStorage
from studio.director import hooks
from studio.director.agents import (
    log_and_record_model_failure,
    run_card_answer_agent,
    run_clean_transcript,
    run_question_check,
    run_triage,
)
from studio.director.config import load_runtime_config
from studio.director.context import (
    estimate_quote_recording_ms,
    load_capture_context,
    resolve_review_moment,
)
from studio.director.db import (
    append_event_sync,
    det_uuid,
    get_sync_engine,
    run_idempotent_effect,
    utcnow,
)
from studio.director.db_ops import (
    create_director_message,
    failure_summary,
    mark_outbox_state,
    mark_transcription_job_state,
    save_artifact,
    update_owner_message_transcription,
    upsert_transcript,
)
from studio.director.db_work import create_followup_run, create_project_and_run, save_remark
from studio.director.explore_steps import get_runtime_settings
from studio.director.policy import (
    clamp_short_remark,
    depersonalize_owner,
    extract_style_wishes,
    plain_style,
)
from studio.director.schemas import TriagePlan
from studio.voice.asr import TranscriptResult, transcribe
from studio.voice.client import InferenceClient
from studio.voice.glossary import (
    Glossary,
    glossary_with_overrides,
    load_default_glossary,
)

_ASR_OVERRIDE: Callable[[Path, str], Awaitable[TranscriptResult]] | None = None


def _collect_style_wishes(plan: TriagePlan, note_pool: list[str]) -> list[str]:
    """Style wishes kept word for word: model output plus the code backstop.

    A wish survives only if it is an exact substring of one of *note_pool*
    (whitespace-normalised), so stored wishes are always the owner's words.
    """
    norm_pool = [" ".join((t or "").split()) for t in note_pool if t and t.strip()]
    wishes: list[str] = []
    seen: set[str] = set()

    def _add(candidate: str) -> None:
        cand = " ".join((candidate or "").split()).strip()
        if not cand or cand in seen:
            return
        if any(cand in norm or cand.casefold() in norm.casefold() for norm in norm_pool):
            seen.add(cand)
            wishes.append(cand)

    for wish in plan.style_wishes:
        _add(wish)
    for note in note_pool:
        for wish in extract_style_wishes(note):
            _add(wish)
    # Drop fragments that are only a piece of a fuller kept wish.
    wishes = [
        w
        for w in wishes
        if not any(
            other != w and w.casefold() in other.casefold() and other in wishes for other in wishes
        )
    ]
    return wishes


async def gate_questions(
    plan: TriagePlan,
    note_text: str,
    models_cfg: Any,
    *,
    failure_ctx: dict[str, Any] | None = None,
) -> TriagePlan:
    """Drop every proposed question the note already answers or that would not
    change the work. The note is kept beside each question for the second
    check; a note with no question is the normal outcome."""
    kept: list[Any] = []
    for item in plan.items:
        if item.question is not None:
            check, _usage = await run_question_check(
                note_text, item.question, models_cfg, failure_ctx=failure_ctx
            )
            if check.answered_in_note or not check.changes_work:
                logging.getLogger("studio.director.triage").info(
                    "Dropped proposed question (note answers it or work unchanged): %s",
                    check.reason or item.question.prompt,
                )
                item.question = None
                item.unclear = False
        kept.append(item)
    plan.items = kept
    return plan


def set_asr_override(fn: Callable[[Path, str], Awaitable[TranscriptResult]] | None) -> None:
    """Register a test ASR replacement (None restores real voice.asr.transcribe)."""
    global _ASR_OVERRIDE
    _ASR_OVERRIDE = fn


@DBOS.step(name="director.transcribe.asr", preemptible=True)
async def step_transcribe_audio(capture_id_str: str, message_id_str: str) -> str:
    cfg = get_runtime_settings()
    models_cfg, _ = await asyncio.to_thread(load_runtime_config, cfg)
    cid = uuid.UUID(capture_id_str)
    mid = uuid.UUID(message_id_str)
    hooks.record_marker("transcribe.before_asr", {"capture_id": capture_id_str})
    hooks.maybe_pause("transcribe.before_asr")

    def _prepare_audio() -> tuple[dict[str, Any] | None, Path]:
        update_owner_message_transcription(
            cfg.database_url,
            effect_key=f"transcribe:running:{capture_id_str}",
            message_id=mid,
            state="running",
            progress=0.1,
        )
        eng = get_sync_engine(cfg.database_url)
        with eng.connect() as conn:
            cap = (
                conn.execute(
                    text("SELECT state, audio_problem FROM capture WHERE id = :cid"),
                    {"cid": cid},
                )
                .mappings()
                .first()
            )
        prob = dict(cap["audio_problem"]) if cap and cap["audio_problem"] else None
        storage = ChunkStorage(cfg.media_dir)
        return prob, storage.joined_audio_path(cid)

    audio_problem, audio_path = await asyncio.to_thread(_prepare_audio)

    if (audio_problem and audio_problem.get("code") == "undecodable") or not audio_path.is_file():
        problem_msg = (
            str(audio_problem.get("message"))
            if audio_problem and audio_problem.get("message")
            else "The recording audio could not be decoded."
        )

        def _record_audio_problem() -> None:
            upsert_transcript(
                cfg.database_url,
                effect_key=f"transcript:failed:{capture_id_str}",
                capture_id=cid,
                message_id=mid,
                variant="raw",
                state="failed",
                body_text="",
                model=models_cfg.asr_model,
                error=problem_msg,
            )
            update_owner_message_transcription(
                cfg.database_url,
                effect_key=f"transcribe:failed:{capture_id_str}",
                message_id=mid,
                state="failed",
                progress=1.0,
            )
            create_director_message(
                cfg.database_url,
                effect_key=f"transcribe:problem_msg:{capture_id_str}",
                message_id=det_uuid(f"director:audio_problem:{capture_id_str}"),
                project_id=None,
                body_text=f"I could not transcribe that recording: {problem_msg}",
            )
            mark_transcription_job_state(
                cfg.database_url, capture_id_str, "failed", failure_summary(problem_msg)
            )

        await asyncio.to_thread(_record_audio_problem)
        return json.dumps({"ok": False, "audio_problem": audio_problem})

    t0 = time.monotonic()
    try:
        if _ASR_OVERRIDE is not None:
            result = await _ASR_OVERRIDE(audio_path, models_cfg.asr_model)
        else:
            if not models_cfg.base_url:
                raise RuntimeError("Inference base URL is not configured for ASR")
            async with InferenceClient(
                models_cfg.base_url,
                api_key=models_cfg.api_key,
                timeout_s=cfg.inference_timeout_s,
                connect_timeout_s=cfg.inference_connect_timeout_s,
                max_retries=cfg.inference_max_retries,
            ) as client:
                result = await transcribe(
                    client, audio_path, model=models_cfg.asr_model, word_times=False
                )
    except asyncio.CancelledError:
        logging.getLogger("studio.director.triage").info(
            "Model call cancelled: step=asr_transcribe model=%s elapsed=%.2fs",
            models_cfg.asr_model,
            time.monotonic() - t0,
        )
        raise
    except Exception as exc:
        await log_and_record_model_failure(
            step_name="asr_transcribe",
            model_name=models_cfg.asr_model,
            elapsed_s=time.monotonic() - t0,
            exc=exc,
        )
        raise

    segments_json = [{"text": s.text, "start": s.start_s, "end": s.end_s} for s in result.segments]
    words_json = [{"word": w.text, "start": w.start_s, "end": w.end_s} for w in result.words]
    spoken_ms = int(round(result.duration_s * 1000)) if result.duration_s > 0 else None

    def _save_raw_asr() -> None:
        upsert_transcript(
            cfg.database_url,
            effect_key=f"transcript:raw:{capture_id_str}",
            capture_id=cid,
            message_id=mid,
            variant="raw",
            state="done",
            body_text=result.text,
            words=words_json or segments_json,
            model=models_cfg.asr_model,
        )
        update_owner_message_transcription(
            cfg.database_url,
            effect_key=f"transcribe:raw_done:{capture_id_str}",
            message_id=mid,
            state="running",
            progress=0.5,
            spoken_ms=spoken_ms,
        )

    await asyncio.to_thread(_save_raw_asr)
    hooks.record_marker("transcribe.after_raw", {"capture_id": capture_id_str})
    hooks.maybe_pause("transcribe.after_raw")
    return json.dumps(
        {
            "ok": True,
            "raw_text": result.text,
            "segments": segments_json,
            "words": words_json,
            "duration_ms": int(round(result.duration_s * 1000)),
            "audio_problem": audio_problem,
        }
    )


#: Cap on the reviewed video's script text in the cleanup context.
_CLEAN_SCRIPT_CONTEXT_CHARS = 8000


def _load_clean_vocabulary(database_url: str, capture_id: uuid.UUID) -> tuple[Glossary, str]:
    """Vocabulary context for transcript cleanup (loaded inside the step).

    The glossary in force: the shipped default plus the owner-accepted
    pronunciation glossary from the latest guidance version. The context text:
    for a review capture, the script of the video being reviewed (the capture's
    ``playhead`` events carry ``revision_id``; the revision row has
    ``script_text``); else the studio's project titles and the most recent
    project's claim texts. Returns ``(glossary, context)``; the context is
    empty when there is nothing to add.
    """
    glossary = load_default_glossary()
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        overrides = conn.execute(
            text(
                "SELECT pronunciation_glossary FROM guidance_version ORDER BY version DESC LIMIT 1"
            )
        ).scalar()
        events = [
            dict(row)
            for row in conn.execute(
                text(
                    "SELECT type, payload FROM capture_event "
                    "WHERE capture_id = :cid ORDER BY at_ms ASC, client_seq ASC"
                ),
                {"cid": capture_id},
            )
            .mappings()
            .all()
        ]
    if overrides:
        glossary = glossary_with_overrides(glossary, dict(overrides))

    revision_id: uuid.UUID | None = None
    for ev in events:
        raw_rev = (ev.get("payload") or {}).get("revision_id")
        if raw_rev:
            try:
                revision_id = uuid.UUID(str(raw_rev))
            except ValueError:
                pass

    context = ""
    if revision_id is not None:
        with eng.connect() as conn:
            rev = (
                conn.execute(
                    text("SELECT title, script_text FROM revision WHERE id = :rid"),
                    {"rid": revision_id},
                )
                .mappings()
                .first()
            )
        if rev is not None:
            script = " ".join((rev["script_text"] or "").split())
            if len(script) > _CLEAN_SCRIPT_CONTEXT_CHARS:
                script = script[:_CLEAN_SCRIPT_CONTEXT_CHARS].rstrip()
            title = (rev["title"] or "").strip()
            if title:
                head = f'Script of the video being reviewed ("{title}"):'
            else:
                head = "Script of the video being reviewed:"
            context = f"{head}\n{script}" if script else ""

    if not context:
        with eng.connect() as conn:
            projects = [
                dict(row)
                for row in conn.execute(
                    text(
                        "SELECT id, title FROM project WHERE state <> 'archived' "
                        "ORDER BY updated_at DESC LIMIT 5"
                    )
                )
                .mappings()
                .all()
            ]
            claims = []
            if projects:
                claims = [
                    dict(row)
                    for row in conn.execute(
                        text(
                            "SELECT text FROM claim WHERE project_id = :pid "
                            "ORDER BY created_at DESC, id DESC LIMIT 12"
                        ),
                        {"pid": projects[0]["id"]},
                    )
                    .mappings()
                    .all()
                ]
        if projects:
            lines = [f"- {p['title']}" for p in projects]
            context = "Projects in the studio (most recent first):\n" + "\n".join(lines)
            if claims:
                top = projects[0]["title"]
                context += f'\nRecent claims about "{top}":\n'
                context += "\n".join(f"- {c['text']}" for c in claims)
    return glossary, context


@DBOS.step(name="director.transcribe.clean", preemptible=True)
async def step_clean_and_interpret(capture_id_str: str, message_id_str: str, raw_text: str) -> str:
    cfg = get_runtime_settings()
    models_cfg, _ = load_runtime_config(cfg)
    cid = uuid.UUID(capture_id_str)
    mid = uuid.UUID(message_id_str)
    hooks.record_marker("transcribe.before_clean", {"capture_id": capture_id_str})
    hooks.maybe_pause("transcribe.before_clean")

    if raw_text.strip():
        glossary, project_context = await asyncio.to_thread(
            _load_clean_vocabulary, cfg.database_url, cid
        )
        cleaned_out, usage = await run_clean_transcript(
            raw_text, models_cfg, glossary=glossary, project_context=project_context
        )
        cleaned_text = cleaned_out.cleaned_text.strip() or raw_text
        interpretation = cleaned_out.interpretation.strip()
    else:
        cleaned_text = raw_text
        interpretation = "No speech text was detected."
        usage = {
            "step": "clean_transcript",
            "model": models_cfg.task_model,
            "input_tokens": 0,
            "output_tokens": 0,
        }

    def _save_clean() -> None:
        upsert_transcript(
            cfg.database_url,
            effect_key=f"transcript:cleaned:{capture_id_str}",
            capture_id=cid,
            message_id=mid,
            variant="cleaned",
            state="done",
            body_text=cleaned_text,
            model=models_cfg.task_model,
        )
        upsert_transcript(
            cfg.database_url,
            effect_key=f"transcript:interpretation:{capture_id_str}",
            capture_id=cid,
            message_id=mid,
            variant="interpretation",
            state="done",
            body_text=interpretation,
            model=models_cfg.task_model,
        )
        update_owner_message_transcription(
            cfg.database_url,
            effect_key=f"transcribe:done:{capture_id_str}",
            message_id=mid,
            state="done",
            progress=1.0,
            body_text=cleaned_text,
        )

    await asyncio.to_thread(_save_clean)
    return json.dumps(
        {
            "cleaned_text": cleaned_text,
            "interpretation": interpretation,
            "usage": usage,
        }
    )


@DBOS.step(name="director.triage.plan", preemptible=True)
async def step_run_triage(
    message_id_str: str,
    capture_id_str: str | None,
    raw_text: str,
    cleaned_text: str,
    interpretation: str,
    segments_json: str,
    words_json: str,
    duration_ms: int,
    run_id_str: str | None = None,
) -> str:
    cfg = get_runtime_settings()
    models_cfg, _ = await asyncio.to_thread(load_runtime_config, cfg)
    mid = uuid.UUID(message_id_str)
    hooks.record_marker("triage.before_model", {"message_id": message_id_str})
    hooks.maybe_pause("triage.before_model")

    def _load_triage_ctx() -> tuple[Any, list[Any], list[Any], Any]:
        eng = get_sync_engine(cfg.database_url)
        with eng.connect() as conn:
            msg_row = (
                conn.execute(
                    text("SELECT project_id, text, spoken_ms FROM message WHERE id = :mid"),
                    {"mid": mid},
                )
                .mappings()
                .first()
            )
            projs = (
                conn.execute(
                    text(
                        "SELECT id, title, goal, state FROM project "
                        "WHERE state <> 'archived' ORDER BY updated_at DESC LIMIT 20"
                    )
                )
                .mappings()
                .all()
            )
            cards = (
                conn.execute(
                    text(
                        "SELECT id, kind, project_id, payload FROM card "
                        "WHERE state = 'open' ORDER BY created_at DESC LIMIT 20"
                    )
                )
                .mappings()
                .all()
            )
        ctx = (
            load_capture_context(cfg.database_url, uuid.UUID(capture_id_str))
            if capture_id_str
            else None
        )
        return msg_row, list(projs), list(cards), ctx

    msg, projects, open_cards, cap_ctx = await asyncio.to_thread(_load_triage_ctx)
    transcripts = [t for t in (cleaned_text, raw_text, msg["text"] if msg else "") if t]

    proj_lines = [f"- id={p['id']} title={p['title']} goal={p['goal']}" for p in projects]
    card_lines = [
        f"- id={c['id']} kind={c['kind']} project_id={c['project_id']} "
        f"payload={json.dumps(c['payload'])}"
        for c in open_cards
    ]
    ctx_notes: list[str] = []
    if cap_ctx and cap_ctx.card_id is not None:
        ctx_notes.append(
            f"Recording started from open card_id={cap_ctx.card_id}; "
            "the owner is answering this card."
        )
    if cap_ctx and cap_ctx.kind == "review":
        ctx_notes.append(
            "Recording came from the review screen; "
            "classify feedback as revision_request or remark."
        )
    if cap_ctx and cap_ctx.audio_problem:
        ctx_notes.append(f"Audio problem noticed: {cap_ctx.audio_problem.get('message')}")
    if msg and msg["project_id"]:
        ctx_notes.append(f"Message posted inside project_id={msg['project_id']}.")

    prompt = (
        f"Cleaned note:\n{cleaned_text}\n\n"
        f"Raw transcript:\n{raw_text}\n\n"
        f"Interpretation:\n{interpretation}\n\n"
        "Existing active projects:\n" + ("\n".join(proj_lines) or "(none)") + "\n\n"
        "Open cards:\n" + ("\n".join(card_lines) or "(none)") + "\n\n"
        "Capture context:\n" + ("\n".join(ctx_notes) or "(none)")
    )
    failure_ctx = (
        {"database_url": cfg.database_url, "run_id": uuid.UUID(run_id_str)} if run_id_str else None
    )
    plan, usage = await run_triage(transcripts, prompt, models_cfg, failure_ctx=failure_ctx)

    # Second check with the note beside each proposed question: questions the
    # note already answers, or that would not change the work, are dropped.
    plan = await gate_questions(plan, cleaned_text or raw_text, models_cfg)

    # Enforce card capture context binding even if the model missed card_id.
    if cap_ctx and cap_ctx.card_id is not None:
        has_card_answer = any(
            it.kind == "answer" and it.card_id == str(cap_ctx.card_id) for it in plan.items
        )
        if not has_card_answer and plan.items:
            plan.items[0].kind = "answer"
            plan.items[0].card_id = str(cap_ctx.card_id)

    segments = json.loads(segments_json) if segments_json else []
    words = json.loads(words_json) if words_json else []
    style_wishes = _collect_style_wishes(plan, [cleaned_text, raw_text])
    total_ms = duration_ms or (int(msg["spoken_ms"]) if msg and msg["spoken_ms"] else 0)
    pins: list[dict[str, Any]] = []
    for it in plan.items:
        if cap_ctx and cap_ctx.events:
            rec_ms = estimate_quote_recording_ms(
                it.quote, raw_text or cleaned_text, segments, words, total_ms
            )
            pinned = resolve_review_moment(cap_ctx.events, rec_ms)
            pins.append(
                {
                    "recording_ms": rec_ms,
                    "revision_id": str(pinned.revision_id)
                    if pinned.revision_id
                    else it.revision_id,
                    "at_ms": pinned.at_ms,
                    "panel": pinned.panel,
                }
            )
        else:
            pins.append(
                {"recording_ms": 0, "revision_id": it.revision_id, "at_ms": 0, "panel": None}
            )

    return json.dumps(
        {
            "plan": plan.model_dump(),
            "pins": pins,
            "audio_problem": cap_ctx.audio_problem if cap_ctx else None,
            "style_wishes": style_wishes,
            "usage": usage,
        }
    )


def _note_with_style_wishes(note: str, style_wishes: list[str]) -> str:
    """Append the owner's verbatim style wishes to an explore run note so the
    director plan, treatments, and later script prompts all see them."""
    if not style_wishes:
        return note
    lines = "\n".join(f"- {w}" for w in style_wishes)
    return f"{note}\n\nOwner style wishes for the video (exact words, keep them):\n{lines}"


@DBOS.step(name="director.triage.apply")
async def step_apply_triage(
    message_id_str: str,
    capture_id_str: str | None,
    triage_json: str,
    triage_run_id_str: str | None,
) -> str:
    cfg = get_runtime_settings()
    mid = uuid.UUID(message_id_str)
    cid = uuid.UUID(capture_id_str) if capture_id_str else None
    data = json.loads(triage_json)
    plan = TriagePlan.model_validate(data["plan"])
    pins: list[dict[str, Any]] = data["pins"]
    audio_problem = data.get("audio_problem")
    style_wishes: list[str] = [
        w for w in (data.get("style_wishes") or []) if isinstance(w, str) and w.strip()
    ]

    hooks.record_marker("triage.before_apply", {"message_id": message_id_str})
    hooks.maybe_pause("triage.before_apply")

    def _apply_sync() -> dict[str, Any]:
        eng = get_sync_engine(cfg.database_url)
        with eng.connect() as conn:
            msg_row = (
                conn.execute(text("SELECT project_id FROM message WHERE id = :id"), {"id": mid})
                .mappings()
                .first()
            )
            valid_projects = {str(r[0]) for r in conn.execute(text("SELECT id FROM project")).all()}
        default_pid = str(msg_row["project_id"]) if msg_row and msg_row["project_id"] else None

        explore_jobs: list[dict[str, str]] = []
        answered_cards: list[str] = []
        remarks_saved = 0
        attached_cards: list[dict[str, Any]] = []
        primary_pid: uuid.UUID | None = uuid.UUID(default_pid) if default_pid else None

        for idx, (item, pin) in enumerate(zip(plan.items, pins, strict=True)):
            if item.kind == "new_project":
                pid = det_uuid(f"project:{message_id_str}:{idx}")
                rid = det_uuid(f"run:{message_id_str}:{idx}")
                wfid = f"explore-{rid}"
                explore_note = _note_with_style_wishes(item.goal or item.quote, style_wishes)
                create_project_and_run(
                    cfg.database_url,
                    effect_key=f"triage:new_project:{message_id_str}:{idx}",
                    project_id=pid,
                    run_id=rid,
                    title=depersonalize_owner(item.title) or item.quote[:80],
                    goal=depersonalize_owner(item.goal) or item.quote,
                    note=item.quote,
                    workflow_id=wfid,
                )
                if style_wishes:
                    save_artifact(
                        cfg.database_url,
                        effect_key=f"triage:style_wishes:{message_id_str}:{idx}",
                        artifact_id=det_uuid(f"style_wishes:{message_id_str}:{idx}"),
                        project_id=pid,
                        run_id=None,
                        task_id=None,
                        kind="style_wishes",
                        title="Owner style wishes",
                        content={"wishes": style_wishes},
                        search_text=" ".join(style_wishes),
                    )
                if primary_pid is None:
                    primary_pid = pid
                explore_jobs.append(
                    {
                        "project_id": str(pid),
                        "run_id": str(rid),
                        "note": explore_note,
                        "wfid": wfid,
                    }
                )
                # A question card only exists when the model proposed an
                # explicit question and the second check kept it; unclear=True
                # alone (an assumption, not a question) never asks.
                if item.question is not None:
                    q = item.question
                    q_payload = {
                        "project": depersonalize_owner(plain_style(item.title or "New project")),
                        "prompt": depersonalize_owner(plain_style(q.prompt)),
                        "assumption_so_far": depersonalize_owner(
                            plain_style(q.assumption_so_far or item.assumption)
                            or "Starting with the primary technical mechanism."
                        ),
                        "blocking": False,
                        "choices": [
                            {**c.model_dump(), "label": depersonalize_owner(c.label)}
                            for c in q.choices
                        ],
                    }
                    attached_cards.append(
                        {
                            "id": str(det_uuid(f"triage:qcard:{message_id_str}:{idx}")),
                            "kind": "question",
                            "project_id": str(pid),
                            "payload": q_payload,
                        }
                    )
            elif item.kind == "addition":
                target_pid_str = (
                    item.project_id if item.project_id in valid_projects else default_pid
                )
                if target_pid_str is None:
                    pid = det_uuid(f"project:{message_id_str}:{idx}")
                    rid = det_uuid(f"run:{message_id_str}:{idx}")
                    wfid = f"explore-{rid}"
                    explore_note = _note_with_style_wishes(item.goal or item.quote, style_wishes)
                    create_project_and_run(
                        cfg.database_url,
                        effect_key=f"triage:fallback_project:{message_id_str}:{idx}",
                        project_id=pid,
                        run_id=rid,
                        title=depersonalize_owner(item.title) or item.quote[:80],
                        goal=depersonalize_owner(item.goal) or item.quote,
                        note=item.quote,
                        workflow_id=wfid,
                    )
                    if style_wishes:
                        save_artifact(
                            cfg.database_url,
                            effect_key=f"triage:style_wishes:{message_id_str}:{idx}",
                            artifact_id=det_uuid(f"style_wishes:{message_id_str}:{idx}"),
                            project_id=pid,
                            run_id=None,
                            task_id=None,
                            kind="style_wishes",
                            title="Owner style wishes",
                            content={"wishes": style_wishes},
                            search_text=" ".join(style_wishes),
                        )
                else:
                    pid = uuid.UUID(target_pid_str)
                    rid = det_uuid(f"run:{message_id_str}:{idx}")
                    wfid = f"explore-{rid}"
                    explore_note = _note_with_style_wishes(item.goal or item.quote, style_wishes)
                    create_followup_run(
                        cfg.database_url,
                        effect_key=f"triage:addition:{message_id_str}:{idx}",
                        project_id=pid,
                        run_id=rid,
                        kind="more",
                        note=item.goal or item.quote,
                        workflow_id=wfid,
                    )
                if primary_pid is None:
                    primary_pid = pid
                explore_jobs.append(
                    {
                        "project_id": str(pid),
                        "run_id": str(rid),
                        "note": explore_note,
                        "wfid": wfid,
                    }
                )
            elif item.kind == "answer" and item.card_id:
                try:
                    card_uuid = uuid.UUID(item.card_id)
                except ValueError:
                    card_uuid = None
                if card_uuid is not None:

                    def _answer_card(
                        conn: Connection,
                        *,
                        cuuid: uuid.UUID = card_uuid,
                        qquote: str = item.quote,
                        cchoice: str | None = item.choice_id,
                    ) -> dict[str, Any]:
                        row = (
                            conn.execute(
                                text(
                                    "SELECT id, project_id, state FROM card "
                                    "WHERE id = :id FOR UPDATE"
                                ),
                                {"id": cuuid},
                            )
                            .mappings()
                            .first()
                        )
                        if row is None or row["state"] != "open":
                            return {"answered": False}
                        ans = {
                            "intent": "answer_by_voice" if cid else "answer",
                            "text": qquote,
                        }
                        if cchoice:
                            ans["choice_id"] = cchoice
                        if cid:
                            ans["capture_id"] = str(cid)
                        conn.execute(
                            text(
                                "UPDATE card SET state = 'answered', "
                                "answer = CAST(:ans AS jsonb), updated_at = :now WHERE id = :id"
                            ),
                            {"id": cuuid, "ans": json.dumps(ans), "now": utcnow()},
                        )
                        append_event_sync(conn, "card.updated", row["project_id"], cuuid)
                        return {
                            "answered": True,
                            "project_id": str(row["project_id"]) if row["project_id"] else None,
                        }

                    res = run_idempotent_effect(
                        cfg.database_url, f"triage:answer_card:{message_id_str}:{idx}", _answer_card
                    )
                    if res.get("answered"):
                        answered_cards.append(str(card_uuid))
            elif item.kind in ("revision_request", "remark"):
                rev_id_str = pin.get("revision_id") or item.revision_id
                at_ms = int(pin.get("at_ms") or 0)
                panel = pin.get("panel")
                rev_proj_uuid: uuid.UUID | None = None
                if rev_id_str:
                    try:
                        rev_uuid = uuid.UUID(str(rev_id_str))
                        with eng.connect() as conn:
                            rev_proj_uuid = conn.execute(
                                text("SELECT project_id FROM revision WHERE id = :rid"),
                                {"rid": rev_uuid},
                            ).scalar_one_or_none()
                        remark_res = save_remark(
                            cfg.database_url,
                            effect_key=f"triage:remark:{message_id_str}:{idx}",
                            remark_id=det_uuid(f"remark:{message_id_str}:{idx}"),
                            revision_id=rev_uuid,
                            capture_id=cid,
                            at_ms=at_ms,
                            body_text=item.quote,
                            short=clamp_short_remark(item.short or item.quote),
                            panel=panel,
                        )
                        if remark_res.get("remark_id"):
                            remarks_saved += 1
                    except ValueError:
                        pass
                if item.kind == "revision_request":
                    proj_uuid = (
                        uuid.UUID(item.project_id)
                        if item.project_id in valid_projects
                        else (rev_proj_uuid or primary_pid)
                    )
                    if proj_uuid is not None:
                        if primary_pid is None:
                            primary_pid = proj_uuid
                        rev_run_id = det_uuid(f"revise-run:{message_id_str}:{idx}")
                        create_followup_run(
                            cfg.database_url,
                            effect_key=f"triage:revise_req:{message_id_str}:{idx}",
                            project_id=proj_uuid,
                            run_id=rev_run_id,
                            kind="revise",
                            note=item.quote,
                        )

        reply_text = depersonalize_owner(plain_style(plan.reply_text))
        if audio_problem and audio_problem.get("message"):
            prob = plain_style(str(audio_problem["message"]))
            if prob.lower() not in reply_text.lower():
                reply_text = f"{reply_text} Note on audio: {prob}"

        reply_msg_id = det_uuid(f"director:triage_reply:{message_id_str}")
        create_director_message(
            cfg.database_url,
            effect_key=f"triage:reply:{message_id_str}",
            message_id=reply_msg_id,
            project_id=primary_pid,
            body_text=reply_text,
            cards=attached_cards,
            # Link the reply to the recording it answers (when it answers one)
            # so the review dock can read it back per capture.
            capture_id=cid,
        )

        save_artifact(
            cfg.database_url,
            effect_key=f"triage:artifact:{message_id_str}",
            artifact_id=det_uuid(f"triage:artifact:{message_id_str}"),
            project_id=primary_pid,
            run_id=uuid.UUID(triage_run_id_str) if triage_run_id_str else None,
            task_id=None,
            kind="triage",
            title="Note triage",
            content={
                "items": [
                    {**it.model_dump(), "pin": p} for it, p in zip(plan.items, pins, strict=True)
                ],
                "style_wishes": style_wishes,
                "reply_message_id": str(reply_msg_id),
            },
            search_text=reply_text + " " + " ".join(it.quote for it in plan.items),
        )

        if cid is not None:
            mark_transcription_job_state(cfg.database_url, str(cid), "done")

        return {
            "explore_jobs": explore_jobs,
            "answered_cards": answered_cards,
            "remarks_saved": remarks_saved,
        }

    return json.dumps(await asyncio.to_thread(_apply_sync))


@DBOS.step(name="director.card.answered", preemptible=True)
async def step_handle_card_answered(card_id_str: str, outbox_id_str: str | None) -> str:
    cfg = get_runtime_settings()
    models_cfg, _ = load_runtime_config(cfg)
    cid = uuid.UUID(card_id_str)

    def _load_card() -> Any:
        eng = get_sync_engine(cfg.database_url)
        with eng.connect() as conn:
            return (
                conn.execute(
                    text("SELECT id, project_id, kind, payload, answer FROM card WHERE id = :id"),
                    {"id": cid},
                )
                .mappings()
                .first()
            )

    card = await asyncio.to_thread(_load_card)
    if card is None:
        await asyncio.to_thread(mark_outbox_state, cfg.database_url, outbox_id_str, "done")
        return json.dumps({"missing": True})

    payload = dict(card["payload"] or {})
    answer = dict(card["answer"] or {})
    choices = payload.get("choices") or []
    choice_id = answer.get("choice_id")
    chosen_label = ""
    for ch in choices:
        if isinstance(ch, dict) and ch.get("id") == choice_id:
            chosen_label = str(ch.get("label") or choice_id)
            break
    if not chosen_label and choice_id:
        chosen_label = str(choice_id)

    prompt = (
        f"Question: {payload.get('prompt', '')}\n"
        f"Prior assumption: {payload.get('assumption_so_far', '')}\n"
        f"Owner choice: {chosen_label or '(none)'}\n"
        f"Owner words: {answer.get('text', '')}\n"
        f"Choices offered: {json.dumps(choices)}"
    )
    resp, _usage = await run_card_answer_agent(prompt, models_cfg)

    def _persist_card_answer() -> dict[str, str] | None:
        pid = card["project_id"]
        key_suffix = outbox_id_str or str(answer.get("capture_id") or "voice")
        create_director_message(
            cfg.database_url,
            effect_key=f"card_ans:msg:{card_id_str}:{key_suffix}",
            message_id=det_uuid(f"card_ans:msg:{card_id_str}:{key_suffix}"),
            project_id=pid,
            body_text=resp.reply_text,
        )

        followup: dict[str, str] | None = None
        if pid is not None:
            save_artifact(
                cfg.database_url,
                effect_key=f"card_ans:art:{card_id_str}:{key_suffix}",
                artifact_id=det_uuid(f"card_ans:art:{card_id_str}:{key_suffix}"),
                project_id=pid,
                run_id=None,
                task_id=None,
                kind="card_correction",
                title="Assumption corrected from owner answer",
                content={
                    "card_id": card_id_str,
                    "question": payload.get("prompt", ""),
                    "prior_assumption": payload.get("assumption_so_far", ""),
                    "chosen": chosen_label,
                    "owner_words": answer.get("text", ""),
                    "corrected_assumption": resp.corrected_assumption,
                },
                search_text=f"{resp.corrected_assumption} {answer.get('text', '')}",
            )
            eng = get_sync_engine(cfg.database_url)
            # Clear needs_you if no other open questions/approvals remain on this project.
            with eng.begin() as conn:
                open_left = conn.execute(
                    text(
                        "SELECT count(*) FROM card WHERE project_id = :pid AND state = 'open' "
                        "AND kind IN ('question', 'change_to_approve')"
                    ),
                    {"pid": pid},
                ).scalar_one()
                if int(open_left) == 0:
                    conn.execute(
                        text(
                            "UPDATE project SET needs_you = false, updated_at = :now "
                            "WHERE id = :pid"
                        ),
                        {"pid": pid, "now": utcnow()},
                    )
                    append_event_sync(conn, "project.updated", pid, pid)

            if resp.needs_more_research or resp.follow_up_goal:
                new_run_id = det_uuid(f"card_ans:run:{card_id_str}:{key_suffix}")
                note = (
                    f"Corrected assumption: {resp.corrected_assumption}. "
                    f"Goal: {resp.follow_up_goal or answer.get('text') or chosen_label}"
                )
                wfid = f"explore-{new_run_id}"
                create_followup_run(
                    cfg.database_url,
                    effect_key=f"card_ans:run:{card_id_str}:{key_suffix}",
                    project_id=pid,
                    run_id=new_run_id,
                    kind="more",
                    note=note,
                    workflow_id=wfid,
                )
                followup = {
                    "project_id": str(pid),
                    "run_id": str(new_run_id),
                    "note": note,
                    "wfid": wfid,
                }

        mark_outbox_state(cfg.database_url, outbox_id_str, "done")
        return followup

    return json.dumps({"followup": await asyncio.to_thread(_persist_card_answer)})
