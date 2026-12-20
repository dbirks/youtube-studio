"""Unit tests for review moments: seek, pause, candidate change mid-sentence, overall."""

from __future__ import annotations

import uuid

from studio.director.review.items import apply_withdrawals, pin_items
from studio.director.review.moments import (
    ContextTimeline,
    announcement_candidate,
    build_moments,
    resolve_intended_candidates,
    scene_at,
    sentence_recording_ms,
    split_sentences,
)
from studio.director.review.schemas import ReviewItem, ReviewPlan
from studio.director.review.store import _model_reply_consistent, _render_plain_reply

REV_A = uuid.UUID("11111111-1111-1111-1111-111111111111")
REV_B = uuid.UUID("22222222-2222-2222-2222-222222222222")
CAND_A = uuid.UUID("33333333-3333-3333-3333-333333333333")
CAND_B = uuid.UUID("44444444-4444-4444-4444-444444444444")

REVISIONS = {
    str(REV_A): {
        "number": 1,
        "project_id": str(uuid.uuid4()),
        "candidate_id": str(CAND_A),
        "state": "ready",
        "scenes": [
            {"title": "Cache shelf", "start_ms": 0, "end_ms": 8000},
            {"title": "Lookup table", "start_ms": 8000, "end_ms": 20000},
        ],
    },
    str(REV_B): {
        "number": 2,
        "project_id": str(uuid.uuid4()),
        "candidate_id": str(CAND_B),
        "state": "ready",
        "scenes": [{"title": "Intro", "start_ms": 0, "end_ms": 6000}],
    },
}
TITLES = {CAND_A: "Shelf growth", CAND_B: "Second take"}


def _events():
    return [
        {
            "client_seq": 0,
            "at_ms": 500,
            "type": "candidate",
            "payload": {"candidate_id": str(CAND_A)},
        },
        {
            "client_seq": 1,
            "at_ms": 500,
            "type": "revision",
            "payload": {"revision_id": str(REV_A), "candidate_id": str(CAND_A)},
        },
        {"client_seq": 2, "at_ms": 500, "type": "play", "payload": {"at_ms": 0}},
        # Candidate change lands mid-sentence (sentence 3 starts at ~8.1 s rec).
        {
            "client_seq": 3,
            "at_ms": 9000,
            "type": "candidate",
            "payload": {"candidate_id": str(CAND_B)},
        },
        {
            "client_seq": 4,
            "at_ms": 9000,
            "type": "revision",
            "payload": {"revision_id": str(REV_B), "candidate_id": str(CAND_B)},
        },
        {"client_seq": 5, "at_ms": 9500, "type": "seek", "payload": {"time_ms": 12500}},
        {"client_seq": 6, "at_ms": 10000, "type": "panel", "payload": {"section": "model"}},
    ]


def test_split_sentences_keeps_order_and_offsets():
    text = "First one. Second one! Third? Fourth."
    spans = split_sentences(text)
    assert [s[2] for s in spans] == ["First one.", "Second one!", "Third?", "Fourth."]
    for start, end, sent in spans:
        assert text[start:end] == sent


def test_seek_mid_session_pins_later_sentences_to_jumped_video_time():
    timeline = ContextTimeline(_events(), {REV_A: CAND_A, REV_B: CAND_B})
    text = (
        "The shelf animation is too fast here. "
        "It jumps ahead in the middle of the story. "
        "Now we are past the seek and the intro is long."
    )
    words = [
        {"word": "The", "start": 0.2, "end": 0.4},
        {"word": "It", "start": 3.0, "end": 3.2},
        {"word": "Now", "start": 10.0, "end": 10.2},
    ]
    moments = build_moments(
        text,
        words=words,
        segments=[],
        duration_ms=12000,
        timeline=timeline,
        revision_info=REVISIONS,
        candidate_titles=TITLES,
    )
    # Sentence 0 begins at rec 200 with playing from rec 500 at video 0.
    assert moments[0].candidate_id == str(CAND_A)
    assert moments[0].revision_id == str(REV_A)
    # Sentence 2 begins at rec 10000, after the 9500 seek to video 12500:
    # video time kept running from the jumped anchor (still playing).
    last = moments[2]
    assert last.recording_ms == 10000
    assert last.video_at_ms == 13000  # 12500 + (10000 - 9500)
    assert last.revision_id == str(REV_B)
    assert last.candidate_id == str(CAND_B)
    assert last.timing_source == "word"


def test_candidate_change_mid_sentence_pins_to_the_sentence_start():
    timeline = ContextTimeline(_events(), {REV_A: CAND_A, REV_B: CAND_B})
    text = (
        "The shelf animation is too fast here. "
        "It jumps ahead in the middle of the story. "
        "Now we are past the seek and the intro is long. "
        "This sentence spans the candidate switch mid-air."
    )
    # Word times put sentence 3's first word at 8.5 s rec: the candidate switch
    # lands at 9.0 s, mid-sentence. The sentence pins where it began.
    words = [
        {"word": "The", "start": 0.2, "end": 0.4},
        {"word": "It", "start": 3.0, "end": 3.2},
        {"word": "Now", "start": 6.0, "end": 6.2},
        {"word": "This", "start": 8.5, "end": 8.7},
    ]
    moments = build_moments(
        text,
        words=words,
        segments=[],
        duration_ms=16000,
        timeline=timeline,
        revision_info=REVISIONS,
        candidate_titles=TITLES,
    )
    spanning = moments[3]
    assert spanning.recording_ms == 8500  # started before the 9000 ms switch
    assert spanning.candidate_id == str(CAND_A)  # pinned where it began
    assert spanning.revision_id == str(REV_A)
    assert moments[3].timing_source == "word"


def test_pause_freezes_video_time_and_sentence_after_it_keeps_it():
    events = [
        {
            "client_seq": 0,
            "at_ms": 0,
            "type": "revision",
            "payload": {"revision_id": str(REV_A), "candidate_id": str(CAND_A)},
        },
        {"client_seq": 1, "at_ms": 0, "type": "play", "payload": {"at_ms": 3000}},
        {"client_seq": 2, "at_ms": 4000, "type": "pause", "payload": {"at_ms": 6500}},
    ]
    timeline = ContextTimeline(events, {REV_A: CAND_A})
    assert timeline.snapshot(2000).video_at_ms == 5000  # playing: 3000 + 2000
    assert timeline.snapshot(6000).video_at_ms == 6500  # paused at 6500
    # A sentence begun while paused keeps the paused video time even after resume.
    assert timeline.snapshot(9000).video_at_ms == 6500


def test_word_times_beat_estimates():
    words = [
        {"word": "The", "start": 0.4, "end": 0.5},
        {"word": "shelf", "start": 0.5, "end": 0.7},
        {"word": "animation", "start": 0.7, "end": 1.1},
    ]
    ms, source = sentence_recording_ms(
        0, "The shelf animation is fast.", "The shelf animation is fast.", words, [], 9000
    )
    assert ms == 400
    assert source == "word"
    # No words: segments give the time.
    ms2, source2 = sentence_recording_ms(
        0,
        "The shelf animation is fast.",
        "The shelf animation is fast.",
        [],
        [{"text": "The shelf animation is fast.", "start": 1.2, "end": 3.0}],
        9000,
    )
    assert ms2 == 1200
    assert source2 == "segment"
    # Nothing timed: estimate from position, and say so.
    full = "First. Second sentence here."
    ms3, source3 = sentence_recording_ms(7, "Second sentence here.", full, [], [], 10000)
    assert source3 == "estimated"
    assert 0 < ms3 < 10000


def test_scene_follows_video_time():
    scenes = REVISIONS[str(REV_A)]["scenes"]
    assert scene_at(scenes, 0) == "Cache shelf"
    assert scene_at(scenes, 7999) == "Cache shelf"
    assert scene_at(scenes, 8000) == "Lookup table"
    assert scene_at(scenes, 99999) is None


def test_first_sentence_before_any_anchor_still_belongs_to_the_session():
    events = [
        {
            "client_seq": 0,
            "at_ms": 1000,
            "type": "revision",
            "payload": {"revision_id": str(REV_A), "candidate_id": str(CAND_A)},
        },
        {"client_seq": 1, "at_ms": 1000, "type": "play", "payload": {"at_ms": 0}},
    ]
    timeline = ContextTimeline(events, {REV_A: CAND_A})
    state = timeline.snapshot(0)
    assert state.revision_id == REV_A
    assert state.candidate_id == CAND_A


def test_withdrawal_removes_the_item_before_the_phrase():
    raw = "Make the arrow bigger. No, forget that. Keep the shelf timing, this part works."
    moments = build_moments(
        raw,
        words=[],
        segments=[],
        duration_ms=6000,
        timeline=ContextTimeline([], {}),
        revision_info={},
        candidate_titles={},
    )
    assert len(moments) == 3
    plan = ReviewPlan(
        items=[
            ReviewItem(kind="change_request", quote="Make the arrow bigger."),
            ReviewItem(kind="praise", quote="Keep the shelf timing, this part works."),
        ],
        reply_text="ok",
    )
    pinned = pin_items(plan, raw, moments, set())
    withdrawals = apply_withdrawals(pinned, raw, moments)
    assert withdrawals[0]["withdrawn_quote"] == "Make the arrow bigger."
    assert pinned[0].withdrawn and pinned[0].withdrawn_by == "No, forget that"
    assert not pinned[1].withdrawn


def test_paraphrased_quote_is_dropped_by_code():
    raw = "Make the arrow bigger."
    moments = build_moments(
        raw,
        words=[],
        segments=[],
        duration_ms=1000,
        timeline=ContextTimeline([], {}),
        revision_info={},
        candidate_titles={},
    )
    plan = ReviewPlan(
        items=[ReviewItem(kind="change_request", quote="Enlarge the arrow please.")],
        reply_text="ok",
    )
    assert pin_items(plan, raw, moments, set()) == []


def _mk_moments(text, words, events, titles=None):
    timeline = ContextTimeline(events, {REV_A: CAND_A, REV_B: CAND_B})
    return build_moments(
        text,
        words=words,
        segments=[],
        duration_ms=20000,
        timeline=timeline,
        revision_info=REVISIONS,
        candidate_titles=titles or TITLES,
    )


def _switch_events(cand_b_at=9000):
    return [
        {
            "client_seq": 0,
            "at_ms": 500,
            "type": "candidate",
            "payload": {"candidate_id": str(CAND_A)},
        },
        {"client_seq": 1, "at_ms": 500, "type": "play", "payload": {"at_ms": 0}},
        {
            "client_seq": 2,
            "at_ms": cand_b_at,
            "type": "candidate",
            "payload": {"candidate_id": str(CAND_B)},
        },
    ]


def test_rule_a_announcement_governs_later_sentences():
    # "Now switching to the second take" announces CAND_B; the sentences after it
    # belong to B even though the screen still shows A until the switch event.
    text = "Now switching to the second take. The intro here is too long. Trim it."
    words = [
        {"word": "Now", "start": 0.5, "end": 0.7},
        {"word": "The", "start": 2.5, "end": 2.7},
        {"word": "Trim", "start": 5.0, "end": 5.2},
    ]
    moments = _mk_moments(text, words, _switch_events(cand_b_at=9000))
    # On screen, all three began while A was showing.
    assert all(m.candidate_id == str(CAND_A) for m in moments)
    intended = resolve_intended_candidates(moments, _switch_events(cand_b_at=9000), TITLES)
    assert intended[0] == CAND_B  # the announcement itself
    assert intended[1] == CAND_B  # governed by the announcement
    assert intended[2] == CAND_B


def test_rule_c_unannounced_switch_mid_sentence_goes_to_new_candidate():
    # No announcement; a switch event lands 2 s after the sentence began and the
    # sentence continues, so the sentence belongs to the new candidate.
    text = "The intro here is too long. Trim the first ten seconds."
    words = [
        {"word": "The", "start": 1.0, "end": 1.2},
        {"word": "Trim", "start": 4.0, "end": 4.2},
    ]
    events = _switch_events(cand_b_at=3000)
    moments = _mk_moments(text, words, events)
    assert moments[0].candidate_id == str(CAND_A)  # on screen at 1.0 s
    intended = resolve_intended_candidates(moments, events, TITLES)
    assert intended[0] == CAND_B  # rule (c) reassigns it
    assert intended[1] == CAND_B


def test_rule_c_guard_next_sentence_announcing_blocks_it():
    # The next sentence opens its own thought by announcing a candidate, so the
    # current sentence is NOT a bridge: it stays with the on-screen candidate.
    text = "Make the labels bigger. In the second take, trim the intro."
    words = [
        {"word": "Make", "start": 1.0, "end": 1.2},
        {"word": "In", "start": 4.0, "end": 4.2},
    ]
    events = _switch_events(cand_b_at=3000)
    moments = _mk_moments(text, words, events)
    intended = resolve_intended_candidates(moments, events, TITLES)
    assert intended[0] == CAND_A  # guard: rule (c) does not fire
    assert intended[1] == CAND_B  # announces + on screen


def test_rule_d_default_is_where_the_sentence_began():
    text = "The shelf animation is too fast. Slow it down a little here."
    words = [
        {"word": "The", "start": 1.0, "end": 1.2},
        {"word": "Slow", "start": 4.0, "end": 4.2},
    ]
    events = _switch_events(cand_b_at=9000)  # switch far after both sentences
    moments = _mk_moments(text, words, events)
    intended = resolve_intended_candidates(moments, events, TITLES)
    assert intended[0] == CAND_A
    assert intended[1] == CAND_A


def test_announcement_candidate_matches_title():
    assert announcement_candidate("Now switching to the second take.", TITLES) == CAND_B
    assert announcement_candidate("Make the labels bigger.", TITLES) is None


def test_item_spanning_candidates_uses_the_last_sentence():
    # Rule (b): an item whose sentences lie on different candidates goes to the
    # candidate of its LAST sentence.
    text = "The intro is too long. Trim the first ten seconds."
    words = [
        {"word": "The", "start": 1.0, "end": 1.2},
        {"word": "Trim", "start": 4.0, "end": 4.2},
    ]
    events = _switch_events(cand_b_at=3000)
    moments = _mk_moments(text, words, events)
    intended = resolve_intended_candidates(moments, events, TITLES)
    plan = ReviewPlan(
        items=[
            ReviewItem(
                kind="change_request",
                quote="The intro is too long. Trim the first ten seconds.",
            )
        ],
        reply_text="x",
    )
    pinned = pin_items(
        plan,
        text,
        moments,
        known_candidate_ids={str(CAND_A), str(CAND_B)},
        intended=intended,
        candidate_titles={str(CAND_A): "Shelf growth", str(CAND_B): "Second take"},
    )
    assert len(pinned) == 1
    # The item spans sentence 0 (intended B via rule c) and sentence 1 (B); the
    # last sentence decides -> B, and the video time is valid for B.
    assert pinned[0].candidate_id == str(CAND_B)
    assert pinned[0].video_time_valid is True


def test_video_time_from_another_candidate_is_dropped():
    # When the chosen candidate differs from the one on screen, the video time
    # belongs to another video: no time (whole video).
    text = "The intro is too long. Trim the first ten seconds."
    words = [
        {"word": "The", "start": 1.0, "end": 1.2},
        {"word": "Trim", "start": 4.0, "end": 4.2},
    ]
    # No switch event: sentence 0 on screen A, but an announcement of B governs
    # it, so the chosen candidate (B) differs from the on-screen one (A).
    events = [
        {
            "client_seq": 0,
            "at_ms": 500,
            "type": "candidate",
            "payload": {"candidate_id": str(CAND_A)},
        },
        {"client_seq": 1, "at_ms": 500, "type": "play", "payload": {"at_ms": 0}},
    ]
    moments = _mk_moments(text, words, events)
    intended = [CAND_B, CAND_B]  # force B as intended (announced)
    plan = ReviewPlan(
        items=[ReviewItem(kind="change_request", quote="The intro is too long.")],
        reply_text="x",
    )
    pinned = pin_items(
        plan,
        text,
        moments,
        known_candidate_ids={str(CAND_A), str(CAND_B)},
        intended=intended,
        candidate_titles={str(CAND_A): "Shelf growth", str(CAND_B): "Second take"},
    )
    assert pinned[0].candidate_id == str(CAND_B)
    assert pinned[0].on_screen_candidate_id == str(CAND_A)
    assert pinned[0].video_time_valid is False
    assert pinned[0].video_at_ms is None


def test_plain_reply_is_built_from_facts():
    facts = {
        "candidates": [
            {
                "candidate_id": "c1",
                "title": "Shelf one",
                "changes": ["Bigger labels"],
                "kept": ["Keep timing"],
            },
            {"candidate_id": "c2", "title": "Second take", "changes": ["Trim intro"], "kept": []},
        ],
        "which_video": [],
        "questions": [{"quote": "Why the shelf?", "answer": ""}],
    }
    reply = _render_plain_reply(facts)
    assert "For Shelf one:" in reply and "Bigger labels" in reply and "Keep timing" in reply
    assert "For Second take:" in reply and "Trim intro" in reply
    assert "do not explain" in reply  # the unanswered question is said plainly


def test_model_reply_must_name_each_change_under_its_candidate():
    facts = {
        "candidates": [
            {"candidate_id": "c1", "title": "Shelf one", "changes": ["Bigger labels"], "kept": []},
        ],
        "which_video": [],
        "questions": [],
    }
    good = "For Shelf one: I will change 'Bigger labels'."
    assert _model_reply_consistent(facts, good) is True
    # Missing the candidate title -> inconsistent.
    assert _model_reply_consistent(facts, "I will make the labels bigger.") is False
    # Change named before the candidate title -> not attributed to it.
    assert _model_reply_consistent(facts, "Bigger labels, for Shelf one.") is False
    # Empty reply -> inconsistent.
    assert _model_reply_consistent(facts, "") is False


def test_session_started_after_picking_a_video_keeps_its_revision() -> None:
    """Seen live 2026-12-19: the owner picked a video, then started talking. Only playhead
    events were sent (no "revision" event), each naming the revision; the remark lost its
    video and the director answered "I could not tell which video you meant"."""
    rev = uuid.uuid4()
    cand = uuid.uuid4()
    events = [
        {
            "type": "playhead",
            "at_ms": 1025 + 1000 * i,
            "client_seq": i,
            "payload": {"at_ms": 40000, "revision_id": str(rev)},
        }
        for i in range(5)
    ]
    timeline = ContextTimeline(events, {rev: cand})
    for recording_ms in (0, 1760, 3000, 9000):
        state = timeline.snapshot(recording_ms)
        assert state.revision_id == rev
        assert state.candidate_id == cand
    assert timeline.snapshot(1760).video_at_ms == 40000


def test_plain_reply_does_not_double_the_full_stop():
    """Seen live: "…for this whole stretch.'." The quote's own full stop is dropped."""
    from studio.director.review.store import _render_plain_reply

    text = _render_plain_reply(
        {
            "candidates": [
                {"title": "Where The Table Lives", "changes": ["Keep it in frame."], "kept": []}
            ],
            "which_video": [],
            "questions": [],
        }
    )
    assert text == "For Where The Table Lives: I will change 'Keep it in frame'."
