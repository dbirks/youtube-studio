"""Turning model output into checked items: exact quotes, withdrawals, grouping.

Every rule from the brief that can be checked without a model is checked here in
code: quotes must be verbatim words from the transcript, "no, forget that"
withdraws the item before it, an item's candidate is resolved by the attribution
rules, and all change requests for one candidate from one session become one
revise job.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from studio.director.policy import quote_in_transcript
from studio.director.review.schemas import PinnedItem, ReviewItem, ReviewPlan, SentenceMoment

#: Phrases that withdraw the item immediately before them, code-detected.
RETRACTION_PHRASES = (
    "no, forget that",
    "no forget that",
    "no, forget it",
    "forget it",
    "never mind",
    "nevermind",
    "scratch that",
    "disregard that",
    "ignore that",
    "actually, no",
    "actually no",
    "cancel that",
    "undo that",
    "throw that out",
    "never mind about that",
)

_RETRACTION_RE = re.compile(
    "|".join(re.escape(p) for p in RETRACTION_PHRASES),
    re.IGNORECASE,
)


def verify_quotes(plan: ReviewPlan, transcripts: list[str]) -> list[ReviewItem]:
    """Return the items whose quote is verbatim in one of *transcripts*."""
    return [it for it in plan.items if quote_in_transcript(it.quote, transcripts)]


def quote_span(quote: str, text: str) -> tuple[int, int] | None:
    """(start, end) of the first verbatim-or-casefold occurrence of *quote* in *text*."""
    if not quote:
        return None
    pos = text.find(quote)
    if pos >= 0:
        return pos, pos + len(quote)
    pos = text.casefold().find(quote.casefold())
    if pos >= 0:
        return pos, pos + len(quote)
    return None


def _moments_for_quote(
    quote: str, text: str, moments: list[SentenceMoment]
) -> list[SentenceMoment]:
    """Every sentence moment the quote's span covers, in order."""
    span = quote_span(quote, text)
    if span is None:
        return [moments[0]] if moments else []
    start, end = span
    out = [mo for mo in moments if mo.start_char < end and mo.end_char > start]
    if out:
        return out
    # Quote starts between sentences: pin to the nearest following moment.
    for mo in moments:
        if mo.start_char >= start:
            return [mo]
    return [moments[-1]] if moments else []


def _clearly_names_video(quote: str, cand_id: str, titles: dict[str, str]) -> bool:
    """True when the words clearly name the candidate *cand_id*: its full title,
    all of its distinctive words in order, or 'the <word> video/one' /
    'in the <word>'. A single technical term that happens to appear in another
    video's title is NOT a reference to that video.
    """
    title = str(titles.get(cand_id) or "").strip()
    if not title or not quote:
        return False
    q = quote.casefold()
    if title.casefold() in q:
        return True
    title_toks = [w for w in re.findall(r"[a-z0-9']+", title.casefold()) if len(w) > 2]
    quote_toks = re.findall(r"[a-z0-9']+", q)
    if len(title_toks) >= 2:
        # Every distinctive title word present, in order: a real naming.
        cur = 0
        ok = True
        for want in title_toks:
            found = -1
            for j in range(cur, len(quote_toks)):
                if quote_toks[j] == want:
                    found = j
                    break
            if found < 0:
                ok = False
                break
            cur = found + 1
        if ok:
            return True
    for want in title_toks:
        if len(want) < 4:
            continue
        tok = re.escape(want)
        if re.search(rf"\b(?:the|this|that)\s+{tok}\s+(?:video|one|candidate)\b", q):
            return True
        if re.search(rf"\bin\s+the\s+{tok}\b", q):
            return True
    return False


def pin_items(
    plan: ReviewPlan,
    raw_text: str,
    moments: list[SentenceMoment],
    known_candidate_ids: set[str],
    cleaned_text: str = "",
    intended: list[uuid.UUID | None] | None = None,
    candidate_titles: dict[str, str] | None = None,
    review_capture: bool = False,
) -> list[PinnedItem]:
    """Resolve each item to its sentence moment and candidate; drop unverified quotes.

    Items whose quote is not verbatim in the raw or cleaned transcript are
    dropped (the model validator retries; anything left here passed).

    Candidate attribution follows the brief's rules: an item belongs to the
    candidate of its LAST sentence (a multi-sentence item straddling candidates
    goes to the later one), where each sentence's intended candidate comes from
    ``intended`` (announcement / switch-event / on-screen rules). The video time
    is kept only when the sentence began on the chosen candidate; a time from
    another candidate means no time (whole video). An item with no clear
    candidate is marked ``unclear`` and gets no job.

    Inside a review capture (``review_capture=True``) a remark belongs to the
    video on screen at that moment unless it clearly names another video; a
    term that merely appears in another title is not a reference (code pulls
    such an item back to the video on screen).

    ``refers_to_existing`` is kept only when the item's ``evidence`` occurs
    verbatim in the transcript (the model validator retries; code re-checks).
    """
    transcripts = [t for t in (raw_text, cleaned_text) if t]
    titles = candidate_titles or {}
    pinned: list[PinnedItem] = []
    for it in plan.items:
        if not quote_in_transcript(it.quote, transcripts):
            continue
        spanned = _moments_for_quote(it.quote, raw_text, moments)
        last_mo = spanned[-1] if spanned else None
        # Rule (b): the candidate of the item's last sentence decides.
        cand_id: str | None = None
        if last_mo is not None and intended is not None and last_mo.index < len(intended):
            ic = intended[last_mo.index]
            cand_id = str(ic) if ic is not None else None
        if cand_id is None and last_mo is not None:
            cand_id = last_mo.candidate_id
        if cand_id is None and it.candidate_id in known_candidate_ids:
            cand_id = it.candidate_id
        on_screen = last_mo.candidate_id if last_mo else None
        if review_capture and cand_id and on_screen and cand_id != on_screen:
            # A remark in a review capture belongs to the video on screen
            # unless the words clearly name another video; a technical term
            # that happens to be in another title is not a reference.
            naming = " ".join(t for t in (it.quote, last_mo.text if last_mo else "") if t)
            if not _clearly_names_video(naming, cand_id, titles):
                cand_id = on_screen
        refers = bool(it.refers_to_existing) and quote_in_transcript(it.evidence, transcripts)
        # The video time is only valid for the chosen revision when the sentence
        # began on that same candidate; otherwise it points at another video.
        video_valid = bool(cand_id) and on_screen == cand_id
        video_at = last_mo.video_at_ms if (last_mo is not None and video_valid) else None
        pinned.append(
            PinnedItem(
                kind=it.kind,
                quote=it.quote,
                short=it.short,
                scope=it.scope,
                unclear=it.unclear or cand_id is None,
                answer=it.answer,
                sentence_index=last_mo.index if last_mo else None,
                recording_ms=last_mo.recording_ms if last_mo else None,
                video_at_ms=video_at,
                video_time_valid=video_valid,
                candidate_id=cand_id,
                candidate_title=titles.get(cand_id) if cand_id else None,
                on_screen_candidate_id=on_screen,
                revision_id=(
                    last_mo.revision_id if (last_mo is not None and video_valid) else None
                ),
                revision_number=(
                    last_mo.revision_number if (last_mo is not None and video_valid) else None
                ),
                project_id=(last_mo.project_id if (last_mo is not None and video_valid) else None),
                scene=(last_mo.scene if (last_mo is not None and video_valid) else None),
                panel=last_mo.panel if last_mo else None,
                timing_source=last_mo.timing_source if last_mo else None,
                refers_to_existing=refers,
                evidence=it.evidence,
            )
        )
    return pinned


def apply_withdrawals(
    pinned: list[PinnedItem], raw_text: str, moments: list[SentenceMoment]
) -> list[dict[str, Any]]:
    """Mark items withdrawn by a retraction phrase that follows them.

    A retraction withdraws the most recent active item whose words came before
    the phrase. Withdrawn items are kept in the list (``withdrawn=True``) so
    the artifact shows what happened; the store never pins or jobs them.
    """
    withdrawals: list[dict[str, Any]] = []
    active = [p for p in pinned if p.kind != "chatter"]
    for m in _RETRACTION_RE.finditer(raw_text):
        phrase = m.group(0)
        pos = m.start()
        # A phrase inside one of the items' own quotes is part of what was said
        # about the video, not a retraction of it.
        inside_quote = any(
            (span := quote_span(p.quote, raw_text)) is not None and span[0] <= pos < span[1]
            for p in active
        )
        if inside_quote:
            continue
        target: PinnedItem | None = None
        for p in active:
            if p.withdrawn:
                continue
            span = quote_span(p.quote, raw_text)
            if span is not None and span[1] <= pos:
                target = p  # keep scanning: the latest item before the phrase wins
        rec_ms = 0
        for mo in moments:
            if mo.start_char <= pos < mo.end_char:
                rec_ms = mo.recording_ms
                break
        if target is not None:
            target.withdrawn = True
            target.withdrawn_by = phrase
            withdrawals.append(
                {
                    "phrase": phrase,
                    "at_recording_ms": rec_ms,
                    "withdrawn_quote": target.quote,
                }
            )
        else:
            # The model did not list the retracted request, but code sees the
            # sentence before the retraction and records it as withdrawn too.
            prev = None
            for mo in moments:
                if mo.end_char <= pos:
                    prev = mo
            if prev is not None:
                pinned.append(
                    PinnedItem(
                        kind="change_request",
                        quote=prev.text,
                        short="",
                        scope="spot",
                        unclear=False,
                        sentence_index=prev.index,
                        recording_ms=prev.recording_ms,
                        video_at_ms=prev.video_at_ms,
                        video_time_valid=True,
                        candidate_id=prev.candidate_id,
                        candidate_title=prev.candidate_title,
                        on_screen_candidate_id=prev.candidate_id,
                        revision_id=prev.revision_id,
                        revision_number=prev.revision_number,
                        project_id=prev.project_id,
                        scene=prev.scene,
                        panel=prev.panel,
                        timing_source=prev.timing_source,
                        withdrawn=True,
                        withdrawn_by=phrase,
                    )
                )
                withdrawals.append(
                    {
                        "phrase": phrase,
                        "at_recording_ms": rec_ms,
                        "withdrawn_quote": prev.text,
                        "synthetic": True,
                    }
                )
            else:
                withdrawals.append({"phrase": phrase, "withdrawn_quote": None})
    return withdrawals


def group_change_requests(
    pinned: list[PinnedItem],
) -> dict[str, list[PinnedItem]]:
    """Change requests grouped by candidate id (active items only)."""
    groups: dict[str, list[PinnedItem]] = {}
    for p in pinned:
        if p.kind != "change_request" or p.withdrawn or not p.candidate_id:
            continue
        groups.setdefault(p.candidate_id, []).append(p)
    return groups


def plan_candidate_ids(plan: ReviewPlan) -> set[str]:
    return {it.candidate_id for it in plan.items if it.candidate_id and _is_uuid(it.candidate_id)}


def _is_uuid(val: str) -> bool:
    try:
        uuid.UUID(val)
        return True
    except ValueError:
        return False
