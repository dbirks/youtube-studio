"""Card validation, intent table per card kind, and stale-card checks."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core import events
from studio.core.jobs import JobLauncher
from studio.core.models import CARD_KINDS, Card, Run
from studio.core.services import tasks as task_service
from studio.core.services.serializers import card_dict
from studio.errors import ApiError

#: Allowed intents per card kind. Fallback has none.
CARD_INTENTS: dict[str, frozenset[str]] = {
    "question": frozenset({"answer", "answer_by_voice", "dismiss"}),
    "candidate_gallery": frozenset({"open_review", "compare"}),
    "evidence": frozenset({"open_source", "open_usage"}),
    "change_to_approve": frozenset({"approve", "edit", "reject"}),
    "work_row": frozenset({"stop", "retry", "expand"}),
    "idea": frozenset({"draft", "read_brief", "not_now"}),
    "fallback": frozenset(),
}

_REQUIRED_PAYLOAD_KEYS: dict[str, tuple[str, ...]] = {
    "question": ("prompt",),
    "candidate_gallery": ("candidates",),
    "evidence": ("claim",),
    "change_to_approve": ("summary", "items"),
    "work_row": ("goal",),
    "idea": ("title", "summary"),
    "fallback": ("text",),
}


def validate_or_fallback(kind: str, payload: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Validate a card payload against its kind schema; degrade invalid cards to fallback."""
    if kind not in CARD_KINDS or not isinstance(payload, dict):
        return "fallback", "invalid", {"text": "This card could not be displayed."}
    required = _REQUIRED_PAYLOAD_KEYS.get(kind, ())
    for key in required:
        if key not in payload or payload[key] is None:
            fallback_text = str(
                payload.get("summary")
                or payload.get("prompt")
                or payload.get("title")
                or "This card could not be displayed."
            )
            return "fallback", "invalid", {"text": fallback_text}
    if kind == "question" and "choices" in payload and not isinstance(payload["choices"], list):
        return "fallback", "invalid", {"text": str(payload.get("prompt", "Invalid question card."))}
    return kind, "open", payload


def _stale_error(card: Card, reason: str) -> ApiError:
    return ApiError(
        409,
        "stale_card",
        reason,
        card_id=str(card.id),
        kind=card.kind,
        state=card.state,
    )


async def act_on_card(
    session: AsyncSession,
    launcher: JobLauncher,
    card_id: uuid.UUID,
    intent: str,
    args: dict[str, Any],
) -> dict:
    card = (
        await session.execute(select(Card).where(Card.id == card_id).with_for_update())
    ).scalar_one_or_none()
    if card is None:
        raise ApiError(404, "not_found", "card not found", card_id=str(card_id))

    if card.state != "open":
        raise _stale_error(card, f"card is no longer open (state: {card.state})")

    allowed = CARD_INTENTS.get(card.kind, frozenset())
    if intent not in allowed:
        raise _stale_error(card, f"intent {intent!r} is not valid for {card.kind} card")

    now = datetime.now(UTC)
    payload = dict(card.payload or {})

    if card.kind == "question":
        if intent == "answer":
            choice_id = args.get("choice_id")
            text_val = args.get("text")
            choices = payload.get("choices") or []
            if choices and choice_id is not None:
                valid_ids = {c.get("id") if isinstance(c, dict) else c for c in choices}
                if choice_id not in valid_ids:
                    raise ApiError(422, "validation_error", "invalid choice_id for question")
            if choice_id is None and not text_val:
                raise ApiError(422, "validation_error", "answer requires choice_id or text")
            card.state = "answered"
            card.answer = {"intent": intent, **args}
        elif intent == "answer_by_voice":
            # Stays open: the recording may be discarded. The director answers the
            # card when the voice note that names it has been transcribed.
            pass
        else:
            card.state = "dismissed"
            card.answer = {"intent": intent}

    elif card.kind == "candidate_gallery":
        candidates = payload.get("candidates") or []
        rev_ids = {str(c.get("revision_id")) for c in candidates if isinstance(c, dict)}
        if intent == "open_review":
            rev_id = args.get("revision_id")
            if not rev_id or (rev_ids and str(rev_id) not in rev_ids):
                raise ApiError(422, "validation_error", "invalid revision_id for gallery")
        elif intent == "compare":
            selected = args.get("revision_ids") or []
            if len(selected) < 2 or (rev_ids and not set(map(str, selected)).issubset(rev_ids)):
                raise ApiError(422, "validation_error", "compare requires valid revision_ids")
        card.answer = {"intent": intent, **args}

    elif card.kind == "evidence":
        card.answer = {"intent": intent, **args}

    elif card.kind == "change_to_approve":
        if intent == "approve":
            expected = payload.get("change_id") or payload.get("intent_digest")
            provided = args.get("change_id") or args.get("intent_digest")
            if expected is not None and str(expected) != str(provided):
                raise _stale_error(card, "change set has changed since card was rendered")
            card.state = "answered"
            card.answer = {"intent": intent, **args}
        elif intent == "edit":
            if args.get("commit"):
                card.state = "answered"
            card.answer = {"intent": intent, **args}
        else:
            card.state = "dismissed"
            card.answer = {"intent": intent}

    elif card.kind == "work_row":
        raw_task_id = args.get("task_id") or payload.get("task_id")
        if intent in ("stop", "retry"):
            if not raw_task_id:
                raise ApiError(422, "validation_error", "work_row action requires task_id")
            try:
                task_uuid = uuid.UUID(str(raw_task_id))
            except ValueError:
                raise ApiError(422, "validation_error", "invalid task_id") from None
            if intent == "stop":
                await task_service.stop_task(session, launcher, task_uuid)
            else:
                await task_service.retry_task(session, launcher, task_uuid)
        card.answer = {"intent": intent, **args}

    elif card.kind == "idea":
        if intent == "draft":
            card.state = "answered"
            card.answer = {"intent": intent, **args}
            run = Run(
                project_id=card.project_id,
                kind="explore",
                state="queued",
                note=str(payload.get("summary") or payload.get("title") or ""),
            )
            session.add(run)
            await session.flush()
            await launcher.start_explore(session, card.project_id, run.id, note=run.note)
        elif intent == "not_now":
            card.state = "dismissed"
            card.answer = {"intent": intent}
        else:
            card.answer = {"intent": intent, **args}

    card.updated_at = now
    await session.flush()
    if card.state == "answered" and card.kind in ("question", "change_to_approve"):
        await launcher.card_answered(session, card.id)
    await events.append(session, "card.updated", card.project_id, card.id)
    return card_dict(card)
