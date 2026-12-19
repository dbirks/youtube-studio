"""DBOS workflow for captures: review sessions become pinned remarks and jobs.

``capture_workflow`` is the single intake entry point for finalized captures.
Kind ``review`` (and kind ``note`` whose plan shows it clearly refers to an
existing video) runs the review pipeline: transcription, word timings, a plan
of checked items, then remarks, one start_revise job per candidate, and one
reply. Any other note is delegated, unchanged, to the existing triage chain so
normal notes keep their exact behavior.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from dbos import DBOS
from pydantic_ai import Agent, ModelRetry, RunContext
from sqlalchemy import text

from studio.capture.storage import ChunkStorage
from studio.director import hooks
from studio.director.agents import run_agent_timed
from studio.director.config import (
    build_chat_model,
    build_model_settings,
    load_runtime_config,
    structured_output,
)
from studio.director.context import load_capture_context
from studio.director.db import get_sync_engine
from studio.director.db_ops import (
    exception_summary,
    mark_outbox_state,
    mark_owner_message_transcription_failed,
    mark_transcription_job_state,
)
from studio.director.explore_steps import get_runtime_settings
from studio.director.guidance_learning import step_learn_guidance
from studio.director.policy import quote_in_transcript
from studio.director.review.items import apply_withdrawals, pin_items
from studio.director.review.moments import (
    ContextTimeline,
    build_moments,
    resolve_intended_candidates,
)
from studio.director.review.prompts import REVIEW_PLAN_SYSTEM_PROMPT
from studio.director.review.schemas import PinnedItem, ReviewPlan, SentenceMoment
from studio.director.review.store import apply_review
from studio.director.triage_steps import (
    step_apply_triage,
    step_clean_and_interpret,
    step_run_triage,
    step_transcribe_audio,
)
from studio.director.workflows import _enqueue_followups
from studio.voice.asr import transcribe
from studio.voice.client import InferenceClient

logger = logging.getLogger("studio.director.review")


def _load_capture_kind(database_url: str, capture_id: uuid.UUID) -> str:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        kind = conn.execute(
            text("SELECT kind FROM capture WHERE id = :cid"), {"cid": capture_id}
        ).scalar_one_or_none()
    return str(kind or "note")


def _load_review_context(database_url: str, capture_id: uuid.UUID, kind: str) -> dict[str, Any]:
    """Events, revisions, candidates and titles the planner and moments need."""
    ctx = load_capture_context(database_url, capture_id)
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rev_ids: set[str] = set()
        for ev in ctx.events:
            payload = dict(ev.get("payload") or {})
            rid = payload.get("revision_id")
            if rid:
                try:
                    rev_ids.add(str(uuid.UUID(str(rid))))
                except ValueError:
                    pass
        candidate_rows = conn.execute(
            text(
                "SELECT c.id, c.title, c.project_id, p.title AS project_title, "
                "c.latest_ready_revision_id "
                "FROM candidate c JOIN project p ON p.id = c.project_id "
                "WHERE p.state <> 'archived' ORDER BY p.updated_at DESC, c.position ASC "
                "LIMIT 40"
            )
        ).mappings()
        candidates = [dict(r) for r in candidate_rows]
        cand_ids = {str(c["id"]) for c in candidates}
        rev_rows = conn.execute(
            text(
                "SELECT id, candidate_id, project_id, number, state, scenes, title, "
                "mental_object, script, change_summary, claim_ids FROM revision "
                "WHERE id = ANY(CAST(:rids AS uuid[])) OR candidate_id = ANY(CAST(:cids AS uuid[]))"
            ),
            {"rids": sorted(rev_ids), "cids": sorted(cand_ids)},
        ).mappings()
        revisions = {str(r["id"]): dict(r) for r in rev_rows}
        claim_ids: set[str] = set()
        for rev in revisions.values():
            claim_ids |= {str(c) for c in (rev.get("claim_ids") or [])}
        claims: dict[str, str] = {}
        if claim_ids:
            claim_rows = conn.execute(
                text("SELECT id, text FROM claim WHERE id = ANY(CAST(:ids AS uuid[]))"),
                {"ids": sorted(uuid.UUID(c) for c in claim_ids)},
            ).mappings()
            claims = {str(r["id"]): str(r["text"]) for r in claim_rows}
    knowledge: list[dict[str, Any]] = []
    for rid, rev in revisions.items():
        script_text = " ".join(
            str(row.get("written") or row.get("spoken") or "")
            for row in (rev.get("script") or [])
            if isinstance(row, dict)
        )
        mental = rev.get("mental_object") or {}
        mental_text = ""
        if isinstance(mental, dict):
            mental_text = str(mental.get("summary") or mental.get("object") or "")
        claim_texts = [claims.get(str(c), "") for c in (rev.get("claim_ids") or [])]
        knowledge.append(
            {
                "revision_id": rid,
                "candidate_id": str(rev["candidate_id"]),
                "number": int(rev["number"]),
                "title": str(rev.get("title") or ""),
                "mental_object": mental_text[:600],
                "script": script_text[:1500],
                "claims": [c for c in claim_texts if c][:10],
            }
        )
    return {
        "events": ctx.events,
        "audio_problem": ctx.audio_problem,
        "candidates": candidates,
        "revisions": revisions,
        "knowledge": knowledge,
    }


async def _run_review_plan_agent(
    transcripts: Sequence[str],
    prompt: str,
    models_cfg: Any,
) -> tuple[ReviewPlan, dict[str, Any]]:
    model_name = models_cfg.director_model
    model = build_chat_model(model_name, models_cfg, role_hint="review_plan")
    agent: Agent[Sequence[str], ReviewPlan] = Agent(
        model,
        name="director_review_plan",
        deps_type=Sequence[str],
        system_prompt=REVIEW_PLAN_SYSTEM_PROMPT,
        output_type=structured_output(ReviewPlan, model),
        model_settings=build_model_settings(effort="low", max_tokens=10240, timeout_s=180.0),
        retries=2,
    )

    @agent.output_validator
    def _check_quotes(ctx: RunContext[Sequence[str]], out: ReviewPlan) -> ReviewPlan:
        bad = [it.quote for it in out.items if not quote_in_transcript(it.quote, ctx.deps)]
        if bad:
            raise ModelRetry(
                f"Each item quote must appear verbatim in the transcript. Fix these quotes: {bad}"
            )
        bad_evidence = [
            it.evidence
            for it in out.items
            if it.refers_to_existing and not quote_in_transcript(it.evidence, ctx.deps)
        ]
        if bad_evidence:
            raise ModelRetry(
                "Every item with refers_to_existing=true must set 'evidence' to the exact "
                "words from the transcript showing the reference to the existing video. "
                f"Fix these: {bad_evidence}"
            )
        return out

    res, usage = await run_agent_timed(
        agent,
        prompt,
        step_name="review_plan",
        model_name=model_name,
        repair_message="Could not turn the review session into valid items after two repairs.",
        deps=transcripts,
    )
    return res.output, usage


def _format_prompt(
    cleaned_text: str,
    raw_text: str,
    interpretation: str,
    moments: list[SentenceMoment],
    review_context: dict[str, Any],
    kind: str,
) -> str:
    cand_lines = []
    revs_by_cand: dict[str, list[dict[str, Any]]] = {}
    for rev in review_context["revisions"].values():
        revs_by_cand.setdefault(str(rev["candidate_id"]), []).append(rev)
    for c in review_context["candidates"]:
        revs = sorted(revs_by_cand.get(str(c["id"]), []), key=lambda r: r["number"])
        rev_desc = ", ".join(f"rev {r['number']} ({r['state']})" for r in revs) or "no revisions"
        cand_lines.append(
            f'- id={c["id"]} title="{c["title"]}" project="{c["project_title"]}" '
            f"revisions: {rev_desc}"
        )
    sent_lines = []
    for mo in moments:
        anchor = mo.candidate_title or "unknown candidate"
        rev = f"rev {mo.revision_number}" if mo.revision_number is not None else "no revision"
        scene = f', scene "{mo.scene}"' if mo.scene else ""
        panel = f", panel {mo.panel}" if mo.panel else ""
        sent_lines.append(
            f"{mo.index}. [{mo.recording_ms}ms rec, {mo.video_at_ms}ms video, "
            f'{anchor}, {rev}{scene}{panel}, timing {mo.timing_source}] "{mo.text}"'
        )
    know_lines = []
    for k in review_context.get("knowledge", []):
        cand_title = ""
        for c in review_context["candidates"]:
            if str(c["id"]) == k["candidate_id"]:
                cand_title = str(c["title"])
                break
        claims = "; ".join(k["claims"]) or "(none)"
        know_lines.append(
            f'- candidate "{cand_title}" rev {k["number"]}: '
            f"mental object: {k['mental_object'] or '(none)'}. "
            f"script: {k['script'] or '(none)'}. claims: {claims}"
        )
    intro = (
        "This is a kind 'review' recording made while the owner watched a video. "
        "A remark belongs to the video on screen at that moment unless the owner "
        "clearly names another video (its full title, 'in the X video', 'the other "
        "one about ...'); a technical term that happens to appear in another title "
        "is not a reference to that video."
        if kind == "review"
        else "This is a kind 'note' recording. If the owner clearly refers to one "
        "of their videos (names its title or a close paraphrase, says 'this/that "
        "video', 'the one about ...', or quotes something said in it), resolve it "
        "to that candidate_id, set refers_to_existing=true, and set evidence to "
        "the exact words from the transcript showing the reference. A note that "
        "asks for new videos, another try, or a new angle refers to nothing "
        "existing: refers_to_existing=false and candidate_id null. The remark "
        "carries no video time."
    )
    return (
        f"{intro}\n\nCleaned transcript:\n{cleaned_text}\n\n"
        f"Raw transcript:\n{raw_text}\n\nInterpretation:\n{interpretation}\n\n"
        "Sentence table (numbered, in speaking order):\n"
        + ("\n".join(sent_lines) or "(no sentences)")
        + "\n\nCandidates and revisions:\n"
        + ("\n".join(cand_lines) or "(none)")
        + "\n\nRevision knowledge (script, mental object, claims) for answering "
        "questions:\n"
        + ("\n".join(know_lines) or "(none)")
        + "\n\nSet each item's candidate_id from this list or the sentence table. "
        "Quote the exact words. Set refers_to_existing and evidence for every "
        "item. For a question, set 'answer' from the revision "
        "knowledge above only if it explains the answer; otherwise leave 'answer' "
        "empty."
    )


#: Word times are best-effort. After the primary model, the word-times model
#: is asked once, then retried at most this many more times with a short wait.
#: When nothing usable comes back, moments estimate from position; the review
#: never fails over timings.
WORD_TIME_EXTRA_ATTEMPTS = 2
WORD_TIME_RETRY_WAIT_S = 2.0


def _word_dicts(result: Any) -> list[dict[str, Any]]:
    return [{"word": w.text, "start": w.start_s, "end": w.end_s} for w in result.words]


def _words_have_times(words: list[dict[str, Any]]) -> bool:
    """True when at least one word carries a non-zero time.

    A response whose words are all 0.0/0.0 provides no timing information and
    must be treated like "no words".
    """
    for w in words:
        try:
            if float(w.get("start") or 0.0) > 0.0 or float(w.get("end") or 0.0) > 0.0:
                return True
        except (TypeError, ValueError):
            continue
    return False


async def _fetch_word_times(
    client: InferenceClient,
    audio_path: Path,
    models_cfg: Any,
) -> tuple[list[dict[str, Any]], str]:
    """Word-level timings: primary ASR model, then the word-times model.

    An exception or unusable (all-zero) times from the primary model must not
    stop the word-times model from being asked. The word-times model gets one
    ask plus ``WORD_TIME_EXTRA_ATTEMPTS`` retries with a short wait. When
    nothing usable comes back, empty words and source ``none`` are returned so
    moments estimate from position.
    """
    try:
        words = _word_dicts(
            await transcribe(client, audio_path, model=models_cfg.asr_model, word_times=True)
        )
        if _words_have_times(words):
            return words, "word"
        logger.warning(
            "primary ASR model %s returned no usable word times (%d words)",
            models_cfg.asr_model,
            len(words),
        )
    except Exception as exc:  # noqa: BLE001 - timings are best-effort
        logger.warning("primary ASR model %s failed: %s", models_cfg.asr_model, exc)
    if models_cfg.asr_word_model in ("", models_cfg.asr_model):
        logger.warning("no separate word-times model configured; moments will estimate")
        return [], "none"
    attempts = WORD_TIME_EXTRA_ATTEMPTS + 1
    for attempt in range(attempts):
        try:
            words = _word_dicts(
                await transcribe(
                    client, audio_path, model=models_cfg.asr_word_model, word_times=True
                )
            )
            if _words_have_times(words):
                return words, "word_model"
            logger.warning(
                "word-times model attempt %d/%d returned no usable times",
                attempt + 1,
                attempts,
            )
        except Exception as exc:  # noqa: BLE001 - timings are best-effort
            logger.warning("word-times model attempt %d failed: %s", attempt + 1, exc)
        if attempt < WORD_TIME_EXTRA_ATTEMPTS:
            await asyncio.sleep(WORD_TIME_RETRY_WAIT_S)
    logger.warning(
        "word times unavailable after %d attempts; moments will estimate from position",
        attempts,
    )
    return [], "none"


@DBOS.step(name="director.review.timing", preemptible=True)
async def step_review_timing(capture_id_str: str, message_id_str: str) -> str:
    """Word-level timings for moments: from ASR if the model gives them, else none.

    The accurate ASR model usually returns segment times only, so this asks it
    for word times first and falls back to the dedicated word-times model, with
    retries. When neither provides usable words, moments estimate from position
    and say so; this step never fails the review.
    """
    cfg = get_runtime_settings()
    models_cfg, _ = await asyncio.to_thread(load_runtime_config, cfg)
    cid = uuid.UUID(capture_id_str)
    hooks.record_marker("review.before_timing", {"capture_id": capture_id_str})
    hooks.maybe_pause("review.before_timing")

    def _prepare() -> tuple[bool, Path]:
        eng = get_sync_engine(cfg.database_url)
        with eng.connect() as conn:
            prob = conn.execute(
                text("SELECT audio_problem FROM capture WHERE id = :cid"), {"cid": cid}
            ).scalar_one_or_none()
        problem = dict(prob) if prob else None
        path = ChunkStorage(cfg.media_dir).joined_audio_path(cid)
        undecodable = bool(problem and problem.get("code") == "undecodable")
        return undecodable or not path.is_file(), path

    skip, audio_path = await asyncio.to_thread(_prepare)
    words: list[dict[str, Any]] = []
    source = "none"
    if not skip:
        from studio.director import triage_steps as _triage_steps

        if _triage_steps._ASR_OVERRIDE is not None:
            result = await _triage_steps._ASR_OVERRIDE(audio_path, models_cfg.asr_model)
            words = _word_dicts(result)
            source = "word" if _words_have_times(words) else "none"
        elif models_cfg.base_url:
            async with InferenceClient(
                models_cfg.base_url,
                api_key=models_cfg.api_key,
                timeout_s=cfg.inference_timeout_s,
                connect_timeout_s=cfg.inference_connect_timeout_s,
                max_retries=cfg.inference_max_retries,
            ) as client:
                words, source = await _fetch_word_times(client, audio_path, models_cfg)
    hooks.record_marker("review.after_timing", {"capture_id": capture_id_str})
    return json.dumps({"words": words, "source": source})


@DBOS.step(name="director.review.plan", preemptible=True)
async def step_review_plan(
    message_id_str: str,
    capture_id_str: str,
    raw_text: str,
    cleaned_text: str,
    interpretation: str,
    segments_json: str,
    words_json: str,
    duration_ms: int,
    capture_kind: str,
) -> str:
    """Pin every sentence to its moment, plan items, check quotes and withdrawals."""
    cfg = get_runtime_settings()
    models_cfg, _ = await asyncio.to_thread(load_runtime_config, cfg)
    hooks.record_marker("review.before_plan", {"message_id": message_id_str})
    hooks.maybe_pause("review.before_plan")

    review_context = await asyncio.to_thread(
        _load_review_context, cfg.database_url, uuid.UUID(capture_id_str), capture_kind
    )
    segments = json.loads(segments_json) if segments_json else []
    words = json.loads(words_json) if words_json else []
    rev_to_cand = {
        uuid.UUID(rid): uuid.UUID(str(info["candidate_id"]))
        for rid, info in review_context["revisions"].items()
        if info.get("candidate_id")
    }
    timeline = ContextTimeline(review_context["events"], rev_to_cand)
    candidate_titles = {
        uuid.UUID(str(c["id"])): str(c["title"]) for c in review_context["candidates"]
    }
    known_candidate_ids = {str(c["id"]) for c in review_context["candidates"]}
    moments = build_moments(
        raw_text,
        words=words,
        segments=segments,
        duration_ms=duration_ms,
        timeline=timeline,
        revision_info=review_context["revisions"],
        candidate_titles=candidate_titles,
    )
    intended = resolve_intended_candidates(moments, review_context["events"], candidate_titles)

    plan: ReviewPlan | None = None
    usage: dict[str, Any] | None = None
    transcripts = [t for t in (cleaned_text, raw_text) if t]
    if transcripts:
        prompt = _format_prompt(
            cleaned_text, raw_text, interpretation, moments, review_context, capture_kind
        )
        try:
            plan, usage = await _run_review_plan_agent(transcripts, prompt, models_cfg)
        except Exception as exc:  # noqa: BLE001 - fall back to triage
            logger.warning("review planner failed, falling back to triage: %s", exc)
            plan = None

    if plan is None:
        return json.dumps({"mode": "none", "moments": [m.model_dump() for m in moments]})

    pinned = pin_items(
        plan,
        raw_text,
        moments,
        known_candidate_ids,
        cleaned_text,
        intended=intended,
        candidate_titles={str(cid): t for cid, t in candidate_titles.items()},
        review_capture=capture_kind == "review",
    )
    withdrawals = apply_withdrawals(pinned, raw_text, moments)
    actionable = [p for p in pinned if p.kind != "chatter" and not p.withdrawn]
    if capture_kind == "review":
        mode = "review"
    else:
        # A note starts a revision only when the planner shows the note clearly
        # refers to an existing video (refers_to_existing, with evidence the
        # code verified in the transcript); a note asking for new videos or
        # another try is new work and goes to triage.
        mode = (
            "review" if any(p.candidate_id and p.refers_to_existing for p in actionable) else "none"
        )
    return json.dumps(
        {
            "mode": mode,
            "plan": plan.model_dump(),
            "moments": [m.model_dump() for m in moments],
            "pinned": [p.model_dump() for p in pinned],
            "withdrawals": withdrawals,
            "usage": usage,
        }
    )


@DBOS.step(name="director.review.apply")
async def step_review_apply(
    message_id_str: str,
    capture_id_str: str,
    plan_json_str: str,
    raw_text: str,
    cleaned_text: str,
    audio_problem_json: str | None,
) -> str:
    cfg = get_runtime_settings()
    hooks.record_marker("review.before_apply", {"message_id": message_id_str})
    hooks.maybe_pause("review.before_apply")
    data = json.loads(plan_json_str)
    moments = [SentenceMoment.model_validate(m) for m in data.get("moments", [])]
    pinned = [PinnedItem.model_validate(p) for p in data.get("pinned", [])]
    withdrawals = list(data.get("withdrawals") or [])
    reply_text = str(data.get("plan", {}).get("reply_text") or "Recorded your review notes.")
    audio_problem = json.loads(audio_problem_json) if audio_problem_json else None
    transcripts = [t for t in (cleaned_text, raw_text) if t]
    result = await asyncio.to_thread(
        apply_review,
        cfg.database_url,
        capture_id=uuid.UUID(capture_id_str),
        message_id=uuid.UUID(message_id_str),
        moments=moments,
        pinned=pinned,
        transcripts=transcripts,
        audio_problem=audio_problem,
        reply_text=reply_text,
        withdrawals=withdrawals,
    )
    return json.dumps(result)


@DBOS.workflow()
async def capture_workflow(
    capture_id_str: str,
    message_id_str: str,
    outbox_id_str: str | None = None,
) -> str:
    """Intake entry point: review sessions go through the review pipeline."""
    cfg = get_runtime_settings()
    kind = await asyncio.to_thread(_load_capture_kind, cfg.database_url, uuid.UUID(capture_id_str))
    try:
        asr_json = await step_transcribe_audio(capture_id_str, message_id_str)
        asr = json.loads(asr_json)
        if not asr.get("ok"):
            await asyncio.to_thread(mark_outbox_state, cfg.database_url, outbox_id_str, "failed")
            return asr_json
        clean_json = await step_clean_and_interpret(capture_id_str, message_id_str, asr["raw_text"])
        clean = json.loads(clean_json)
        segments_json = json.dumps(asr.get("segments", []))
        duration_ms = int(asr.get("duration_ms", 0))
        audio_problem_json = (
            json.dumps(asr.get("audio_problem")) if asr.get("audio_problem") else None
        )

        if kind == "review":
            timing = json.loads(await step_review_timing(capture_id_str, message_id_str))
            words = timing.get("words") or []
        else:
            words = []

        plan_json = await step_review_plan(
            message_id_str,
            capture_id_str,
            asr["raw_text"],
            clean["cleaned_text"],
            clean["interpretation"],
            segments_json,
            json.dumps(words),
            duration_ms,
            kind,
        )
        if json.loads(plan_json).get("mode") == "review":
            result_json = await step_review_apply(
                message_id_str,
                capture_id_str,
                plan_json,
                asr["raw_text"],
                clean["cleaned_text"],
                audio_problem_json,
            )
            if json.loads(result_json).get("remark_ids"):
                await step_learn_guidance(message_id_str)
        else:
            # Fallback or plain note: the existing triage chain, unchanged.
            triage_json = await step_run_triage(
                message_id_str,
                capture_id_str,
                asr["raw_text"],
                clean["cleaned_text"],
                clean["interpretation"],
                segments_json,
                json.dumps(asr.get("words", [])),
                duration_ms,
            )
            result_json = await step_apply_triage(message_id_str, capture_id_str, triage_json, None)
            await _enqueue_followups(result_json)
            if json.loads(result_json).get("remarks_saved"):
                await step_learn_guidance(message_id_str)
        await asyncio.to_thread(mark_outbox_state, cfg.database_url, outbox_id_str, "done")
        return result_json
    except Exception as exc:
        # Keep the first line of the failure on the job and the owner message:
        # the note list and the review dock show it next to "Try again"
        # (POST /api/captures/{id}/retry re-runs this workflow under a fresh id).
        await asyncio.to_thread(
            mark_transcription_job_state,
            cfg.database_url,
            capture_id_str,
            "failed",
            exception_summary(exc),
        )
        await asyncio.to_thread(
            mark_owner_message_transcription_failed,
            cfg.database_url,
            uuid.UUID(message_id_str),
        )
        await asyncio.to_thread(mark_outbox_state, cfg.database_url, outbox_id_str, "failed")
        raise
