"""Sentence moments: where each spoken sentence began, in video time.

Speech comes after seeing, so a sentence is pinned to the video time where it
BEGUN, resolved from the capture's context events (candidate, revision,
playhead, seek, pause, panel). Word times come from ASR when the model
provides them; otherwise the position in the audio is estimated by character
fraction and the moment says so (``timing_source``).
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from studio.director.review.schemas import SentenceMoment

_SENT_RE = re.compile(r"[^.!?]*[.!?]+(?=\s|$)|[^.!?]+$")
_TOKEN_RE = re.compile(r"[\w']+")
_TIME_KEYS = ("at_ms", "time_ms", "playhead_ms", "position_ms")


@dataclass(frozen=True)
class ContextState:
    """What was on screen at a recording time."""

    candidate_id: uuid.UUID | None
    revision_id: uuid.UUID | None
    panel: str | None
    video_at_ms: int


def split_sentences(text: str) -> list[tuple[int, int, str]]:
    """Split *text* into (start_char, end_char, sentence) spans, in order."""
    out: list[tuple[int, int, str]] = []
    for m in _SENT_RE.finditer(text):
        chunk = m.group(0)
        if not chunk.strip():
            continue
        lead = len(chunk) - len(chunk.lstrip())
        start = m.start() + lead
        end = m.start() + len(chunk.rstrip())
        if end > start:
            out.append((start, end, text[start:end]))
    if not out and text.strip():
        out.append((0, len(text), text.strip()))
    return out


def _norm_token(tok: str) -> str:
    return re.sub(r"[^a-z0-9']", "", tok.casefold())


class WordCursor:
    """Sequential matcher over timed ASR words, shared across sentences.

    A fresh scan per sentence would re-match an earlier duplicate word (two
    sentences starting with "the"); the cursor keeps each sentence at or after
    the word the previous sentence matched.
    """

    def __init__(self, words: list[dict[str, Any]]) -> None:
        self.words = words
        self.idx = 0

    def match(self, sentence_text: str) -> int | None:
        sent_tokens = [_norm_token(t) for t in _TOKEN_RE.findall(sentence_text[:60])]
        sent_tokens = [t for t in sent_tokens if t]
        for want in sent_tokens[:3]:
            for idx in range(self.idx, len(self.words)):
                got = _norm_token(str(self.words[idx].get("word", "")))
                if not got:
                    continue
                if got == want or (
                    len(want) > 3 and SequenceMatcher(None, got, want).ratio() >= 0.8
                ):
                    self.idx = idx + 1
                    return max(0, int(round(float(self.words[idx].get("start", 0.0)) * 1000)))
        return None


def sentence_recording_ms(
    sentence_start: int,
    sentence_text: str,
    full_text: str,
    words: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    duration_ms: int,
    *,
    word_cursor: WordCursor | None = None,
) -> tuple[int, str]:
    """Recording time (ms) where a sentence began, and where the timing came from."""
    cursor = word_cursor if word_cursor is not None else (WordCursor(words) if words else None)
    if cursor is not None:
        ms = cursor.match(sentence_text)
        if ms is not None:
            return ms, "word"
    if segments:
        # A segment whose text carries the sentence's opening words starts near it.
        probe = sentence_text.casefold()[:24]
        for seg in segments:
            stext = str(seg.get("text", "")).casefold()
            if probe and (
                probe[:16] in stext or any(t in stext for t in probe.split()[:2] if len(t) > 3)
            ):
                return max(0, int(round(float(seg.get("start", 0.0)) * 1000))), "segment"
    if duration_ms > 0 and full_text:
        frac = sentence_start / max(1, len(full_text))
        return int(round(frac * duration_ms)), "estimated"
    return 0, "none"


def _payload_time(payload: dict[str, Any]) -> int | None:
    for key in _TIME_KEYS:
        val = payload.get(key)
        if isinstance(val, (int, float)):
            return max(0, int(val))
    return None


def _parse_uuid(val: Any) -> uuid.UUID | None:
    if not val:
        return None
    try:
        return uuid.UUID(str(val))
    except ValueError:
        return None


class ContextTimeline:
    """Ordered capture events -> what was on screen at any recording time.

    ``snapshot(recording_ms)`` resolves the state as of that instant: the last
    candidate/revision/panel events at or before it, and the video time from
    the playhead anchors (a sentence that began while playing keeps the video
    time where it began, even if a seek or candidate change lands mid-sentence).
    """

    def __init__(
        self,
        events: list[dict[str, Any]],
        revision_to_candidate: dict[uuid.UUID, uuid.UUID] | None = None,
    ) -> None:
        self._events = sorted(
            events, key=lambda ev: (int(ev.get("at_ms", 0)), int(ev.get("client_seq", 0)))
        )
        self._rev_to_cand = revision_to_candidate or {}
        self._first_revision: uuid.UUID | None = None
        self._first_candidate: uuid.UUID | None = None
        for ev in self._events:
            payload = dict(ev.get("payload") or {})
            ev_type = str(ev.get("type", ""))
            if (
                ev_type in ("revision", "seek", "playhead", "play", "pause", "scene")
                and self._first_revision is None
            ):
                self._first_revision = _parse_uuid(payload.get("revision_id"))
            if ev_type == "candidate" and self._first_candidate is None:
                self._first_candidate = _parse_uuid(
                    payload.get("candidate_id") or payload.get("id")
                )
            if self._first_candidate is None and self._first_revision is not None:
                self._first_candidate = _parse_uuid(payload.get("candidate_id")) or (
                    self._rev_to_cand.get(self._first_revision)
                )

    def snapshot(self, recording_ms: int) -> ContextState:
        candidate_id: uuid.UUID | None = None
        revision_id: uuid.UUID | None = None
        panel: str | None = None
        base_ms = 0
        base_rec_ms = 0
        playing = False
        for ev in self._events:
            ev_rec = int(ev.get("at_ms", 0))
            if ev_rec > recording_ms:
                break
            ev_type = str(ev.get("type", ""))
            payload = dict(ev.get("payload") or {})
            if ev_type == "candidate":
                cand = _parse_uuid(payload.get("candidate_id") or payload.get("id"))
                if cand is not None:
                    candidate_id = cand
            elif ev_type == "revision":
                rev = _parse_uuid(payload.get("revision_id"))
                if rev is not None:
                    revision_id = rev
                    cand = _parse_uuid(payload.get("candidate_id")) or self._rev_to_cand.get(rev)
                    if cand is not None:
                        candidate_id = cand
            elif ev_type == "panel":
                sec = payload.get("section") or payload.get("panel")
                if isinstance(sec, str) and sec.strip():
                    panel = sec.strip()
            elif ev_type in ("seek", "playhead", "play", "pause", "scene"):
                # Every player event names the revision it belongs to. A session started
                # after the owner picked the video sends no "revision" event, so these
                # are the only context it has (seen live: remark lost its video).
                rev = _parse_uuid(payload.get("revision_id"))
                if rev is not None and rev != revision_id:
                    revision_id = rev
                    cand = _parse_uuid(payload.get("candidate_id")) or self._rev_to_cand.get(rev)
                    if cand is not None:
                        candidate_id = cand
                if ev_type == "scene":
                    continue
                t_ms = _payload_time(payload)
                if t_ms is not None:
                    base_ms = t_ms
                    base_rec_ms = ev_rec
                if ev_type == "play":
                    playing = True
                elif ev_type == "pause":
                    playing = False
                # seek/playhead move the anchor but keep the current play state.
        # Speech comes after seeing: a sentence that began before the first
        # anchor event still belongs to the session's first candidate/revision.
        if revision_id is None:
            revision_id = self._first_revision
        if candidate_id is None:
            candidate_id = self._first_candidate
        video_at = base_ms + max(0, recording_ms - base_rec_ms) if playing else base_ms
        if candidate_id is None and revision_id is not None:
            candidate_id = self._rev_to_cand.get(revision_id)
        return ContextState(candidate_id, revision_id, panel, max(0, video_at))


def scene_at(scenes: list[dict[str, Any]], video_at_ms: int) -> str | None:
    """The title of the scene showing at *video_at_ms*, else None."""
    for sc in scenes:
        try:
            start = int(sc.get("start_ms", 0))
            end = int(sc.get("end_ms", 0))
        except (TypeError, ValueError):
            continue
        if start <= video_at_ms < end or (video_at_ms == end and end == start):
            title = str(sc.get("title") or "").strip()
            return title or None
    return None


def build_moments(
    text: str,
    *,
    words: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    duration_ms: int,
    timeline: ContextTimeline,
    revision_info: dict[str, dict[str, Any]],
    candidate_titles: dict[uuid.UUID, str],
    timing_source_override: str = "",
) -> list[SentenceMoment]:
    """One SentenceMoment per sentence of *text*, pinned from the context events."""
    moments: list[SentenceMoment] = []
    cursor = WordCursor(words) if words else None
    for idx, (start, end, sent) in enumerate(split_sentences(text)):
        rec_ms, source = sentence_recording_ms(
            start, sent, text, words, segments, duration_ms, word_cursor=cursor
        )
        if timing_source_override:
            source = timing_source_override
        state = timeline.snapshot(rec_ms)
        info = (
            revision_info.get(str(state.revision_id), {}) if state.revision_id is not None else {}
        )
        scenes = list(info.get("scenes") or [])
        moments.append(
            SentenceMoment(
                index=idx,
                text=sent,
                start_char=start,
                end_char=end,
                recording_ms=rec_ms,
                video_at_ms=state.video_at_ms,
                candidate_id=str(state.candidate_id) if state.candidate_id else None,
                candidate_title=(
                    candidate_titles.get(state.candidate_id) if state.candidate_id else None
                ),
                revision_id=str(state.revision_id) if state.revision_id else None,
                revision_number=info.get("number"),
                project_id=str(info.get("project_id")) if info.get("project_id") else None,
                scene=scene_at(scenes, state.video_at_ms),
                panel=state.panel,
                timing_source=source,  # type: ignore[arg-type]
            )
        )
    return moments


_ANNOUNCE_CUES = (
    "switch",
    "moving",
    "move to",
    "going",
    "next",
    "now",
    "back to",
    "look at",
    "onto",
    "over to",
    "on to",
    "let's",
    "let us",
)


def _norm_words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9']+", text.casefold()) if w]


def _title_named_in(title: str, text: str) -> bool:
    """True when *text* names the candidate *title* (full title, all tokens in
    order, or a distinctive token next to an announcement cue)."""
    t = title.casefold().strip()
    if not t:
        return False
    lc = text.casefold()
    if t in lc:
        return True
    toks = [w for w in _norm_words(t) if len(w) > 2]
    if not toks:
        return False
    text_toks = _norm_words(lc)
    # All title tokens present, in order.
    cur = 0
    ok = True
    for want in toks:
        found = -1
        for j in range(cur, len(text_toks)):
            if text_toks[j] == want or (
                len(want) > 3 and SequenceMatcher(None, text_toks[j], want).ratio() >= 0.82
            ):
                found = j
                break
        if found < 0:
            ok = False
            break
        cur = found + 1
    if ok:
        return True
    # A distinctive token (>=5 chars) next to an announcement cue.
    if any(cue in lc for cue in _ANNOUNCE_CUES):
        for want in toks:
            if len(want) >= 5 and any(
                want == tt or SequenceMatcher(None, tt, want).ratio() >= 0.82 for tt in text_toks
            ):
                return True
    return False


def announcement_candidate(
    sentence_text: str, candidate_titles: dict[uuid.UUID, str]
) -> uuid.UUID | None:
    """The candidate a sentence names or announces, if any (rule a)."""
    for cid, title in candidate_titles.items():
        if _title_named_in(str(title), sentence_text):
            return cid
    return None


def candidate_switch_events(events: list[dict[str, Any]]) -> list[tuple[int, uuid.UUID]]:
    """(at_ms, candidate_id) for every event that sets or changes the candidate."""
    out: list[tuple[int, uuid.UUID]] = []
    for ev in sorted(events, key=lambda e: (int(e.get("at_ms", 0)), int(e.get("client_seq", 0)))):
        payload = dict(ev.get("payload") or {})
        ev_type = str(ev.get("type", ""))
        at_ms = max(0, int(ev.get("at_ms", 0)))
        cand = _parse_uuid(payload.get("candidate_id") or payload.get("id"))
        if ev_type in ("candidate", "revision") and cand is not None:
            out.append((at_ms, cand))
    return out


def resolve_intended_candidates(
    moments: list[SentenceMoment],
    events: list[dict[str, Any]],
    candidate_titles: dict[uuid.UUID, str],
) -> list[uuid.UUID | None]:
    """Which candidate the speaker MEANT for each sentence, per the brief's rules.

    (a) A sentence that names/announces a candidate governs the sentences after
        it until the next announcement or a switch event.
    (c) A switch event within 3 s after a sentence's start, where the sentence
        continues or the next one is about the new candidate, belongs to the new
        candidate.
    (d) Otherwise the candidate on screen where the sentence began.
    """
    switches = candidate_switch_events(events)
    announced: list[uuid.UUID | None] = [
        announcement_candidate(mo.text, candidate_titles) for mo in moments
    ]
    intended: list[uuid.UUID | None] = []
    gov_cand: uuid.UUID | None = None
    gov_rec: int | None = None
    for i, mo in enumerate(moments):
        if announced[i] is not None:
            gov_cand = announced[i]
            gov_rec = mo.recording_ms
        base = uuid.UUID(mo.candidate_id) if mo.candidate_id else None
        result: uuid.UUID | None = None
        if gov_cand is not None and gov_rec is not None:
            # A switch event after the announcement took effect resets it.
            reset = any(t > gov_rec and t <= mo.recording_ms for (t, _c) in switches)
            if not reset:
                result = gov_cand
        if result is None:
            result = _switch_within_3s(moments, i, switches, announced) or base
        intended.append(result)
    return intended


def _switch_within_3s(
    moments: list[SentenceMoment],
    i: int,
    switches: list[tuple[int, uuid.UUID]],
    announced: list[uuid.UUID | None],
) -> uuid.UUID | None:
    """Rule (c): a switch event just after this sentence began, where the
    sentence continues past it or the next sentence is about the new candidate.

    It does NOT fire when the next sentence announces a candidate of its own:
    then the next sentence opens a fresh thought, and this sentence was about
    whatever it was about (rule d), not a bridge to the new candidate.
    """
    mo = moments[i]
    if i + 1 < len(moments) and announced[i + 1] is not None:
        return None  # the next sentence announces its own candidate
    for at_ms, cand in switches:
        if not (mo.recording_ms < at_ms <= mo.recording_ms + 3000):
            continue
        if i + 1 < len(moments):
            nxt = moments[i + 1]
            continues = nxt.recording_ms > at_ms
            next_about_new = nxt.candidate_id == str(cand)
            if continues or next_about_new:
                return cand
        else:
            return cand  # last sentence: assume it continues
    return None
