"""Capture context resolution: card answers and review playhead/revision/panel pinning."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text

from studio.director.db import get_sync_engine


@dataclass(frozen=True)
class CaptureContextSnapshot:
    capture_id: uuid.UUID
    kind: str
    card_id: uuid.UUID | None
    events: list[dict[str, Any]]
    audio_problem: dict[str, Any] | None


@dataclass(frozen=True)
class PinnedMoment:
    revision_id: uuid.UUID | None
    at_ms: int
    panel: str | None


def load_capture_context(database_url: str, capture_id: uuid.UUID) -> CaptureContextSnapshot:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        cap = (
            conn.execute(
                text("SELECT id, kind, audio_problem FROM capture WHERE id = :cid"),
                {"cid": capture_id},
            )
            .mappings()
            .first()
        )
        events = [
            dict(r)
            for r in conn.execute(
                text(
                    """
                    SELECT client_seq, at_ms, type, payload
                    FROM capture_event
                    WHERE capture_id = :cid
                    ORDER BY at_ms ASC, client_seq ASC
                    """
                ),
                {"cid": capture_id},
            )
            .mappings()
            .all()
        ]
    card_id: uuid.UUID | None = None
    for ev in reversed(events):
        if ev["type"] == "card":
            raw_cid = (ev.get("payload") or {}).get("card_id") or (ev.get("payload") or {}).get(
                "id"
            )
            if raw_cid:
                try:
                    card_id = uuid.UUID(str(raw_cid))
                    break
                except ValueError:
                    pass
    return CaptureContextSnapshot(
        capture_id=capture_id,
        kind=str(cap["kind"]) if cap else "note",
        card_id=card_id,
        events=events,
        audio_problem=dict(cap["audio_problem"]) if cap and cap["audio_problem"] else None,
    )


def estimate_quote_recording_ms(
    quote: str,
    full_text: str,
    segments: list[dict[str, Any]] | None,
    words: list[dict[str, Any]] | None,
    total_ms: int,
) -> int:
    """Estimate when in recording time (ms) a spoken quote started."""
    q = quote.strip().casefold()
    if not q:
        return 0
    if words:
        w_texts = [str(w.get("word", "")).strip().casefold() for w in words]
        q_tokens = q.split()
        if q_tokens:
            first = q_tokens[0].strip(".,!?;:\"'")
            for idx, wt in enumerate(w_texts):
                if wt.strip(".,!?;:\"'") == first:
                    return max(0, int(round(float(words[idx].get("start", 0.0)) * 1000)))
    if segments:
        for seg in segments:
            stext = str(seg.get("text", "")).casefold()
            if q[:20] in stext or any(tok in stext for tok in q.split()[:3] if len(tok) > 3):
                return max(0, int(round(float(seg.get("start", 0.0)) * 1000)))
    pos = full_text.casefold().find(q)
    if pos >= 0 and len(full_text) > 0 and total_ms > 0:
        return int(round((pos / len(full_text)) * total_ms))
    return 0


def resolve_review_moment(
    events: list[dict[str, Any]],
    recording_ms: int,
) -> PinnedMoment:
    """Resolve (revision_id, video_at_ms, panel) at *recording_ms* from ordered capture events."""
    revision_id: uuid.UUID | None = None
    panel: str | None = None
    playhead_base_ms = 0
    playhead_event_rec_ms = 0
    playing = False

    def _parse_uuid(val: Any) -> uuid.UUID | None:
        if not val:
            return None
        try:
            return uuid.UUID(str(val))
        except ValueError:
            return None

    def _extract_time_ms(payload: dict[str, Any]) -> int | None:
        for key in ("at_ms", "time_ms", "playhead_ms", "position_ms"):
            val = payload.get(key)
            if isinstance(val, (int, float)):
                return max(0, int(val))
        return None

    for ev in events:
        ev_rec_ms = int(ev["at_ms"])
        if ev_rec_ms > recording_ms and revision_id is not None:
            break
        ev_type = str(ev["type"])
        payload = dict(ev.get("payload") or {})

        rev_candidate = _parse_uuid(payload.get("revision_id"))
        if rev_candidate is not None and ev_rec_ms <= recording_ms:
            revision_id = rev_candidate
        elif revision_id is None and rev_candidate is not None:
            revision_id = rev_candidate

        if ev_rec_ms > recording_ms:
            continue

        if ev_type == "panel":
            sec = payload.get("section") or payload.get("panel")
            if isinstance(sec, str) and sec.strip():
                panel = sec.strip()
        elif ev_type in ("seek", "playhead", "pause", "play"):
            t_ms = _extract_time_ms(payload)
            if t_ms is not None:
                playhead_base_ms = t_ms
                playhead_event_rec_ms = ev_rec_ms
            playing = ev_type == "play"

    if playing:
        video_at_ms = playhead_base_ms + max(0, recording_ms - playhead_event_rec_ms)
    else:
        video_at_ms = playhead_base_ms

    return PinnedMoment(revision_id=revision_id, at_ms=max(0, video_at_ms), panel=panel)
