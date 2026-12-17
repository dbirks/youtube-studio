"""Word-times step (director.review.timing): never fail the review over timings.

A live review run once got no word times (all recording times 0) and the
remarks could not be placed. These tests pin the recovery behaviour:

- an exception from the primary model must not stop the word-times model from
  being asked;
- no words back, or every word time 0, retries the word-times model (at most
  two more times, with a short wait);
- if it still fails, empty words and source "none" are returned so moments
  estimate from position; the step never raises.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from studio.capture.storage import ChunkStorage
from studio.config import Settings
from studio.director.config import RuntimeModels
from studio.director.explore_steps import set_runtime_settings
from studio.director.review import workflow
from studio.voice.asr import AsrWord, TranscriptResult
from studio.voice.client import InferenceClient

MODELS_JSON = (
    '{"inference_base_url": "https://example.test/v1", '
    '"asr_model": "accurate-model", "asr_word_model": "wordy-model"}'
)


def _result(words: list[tuple[str, float, float]], text: str = "") -> TranscriptResult:
    return TranscriptResult(
        text=text or " ".join(w for w, _, _ in words),
        words=[AsrWord(text=w, start_s=s, end_s=e) for w, s, e in words],
        model="m",
    )


ZERO_RESULT = _result([("alpha", 0.0, 0.0), ("beta", 0.0, 0.0)])
GOOD_RESULT = _result([("alpha", 1.0, 1.3), ("beta", 1.5, 1.8)])


class FakeTranscriber:
    """Scripted ``transcribe`` replacement.

    Per model, a queue of outcomes (TranscriptResult or exception). The last
    queued outcome sticks, so ``["down"]`` keeps failing and
    ``[zero, good]`` returns zero once, then good.
    """

    def __init__(self, outcomes: dict[str, list[Any]]) -> None:
        self.outcomes = {k: list(v) for k, v in outcomes.items()}
        self.calls: list[str] = []

    async def __call__(self, client: InferenceClient, path: Path, *, model: str, word_times: bool):
        self.calls.append(model)
        queue = self.outcomes.get(model)
        if queue is None:
            raise AssertionError(f"unexpected model {model!r}")
        outcome = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(outcome, Exception):
            raise outcome
        assert word_times
        return outcome


def _models(asr: str = "accurate-model", word: str = "wordy-model") -> RuntimeModels:
    return RuntimeModels(
        director_model="d",
        image_model="i",
        task_model="t",
        asr_model=asr,
        asr_word_model=word,
        base_url="https://example.test/v1",
        api_key="test-key",
    )


def _client() -> InferenceClient:
    return InferenceClient(
        "https://example.test/v1",
        api_key="***",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})),
    )


async def _run(fake: FakeTranscriber, monkeypatch, models: RuntimeModels) -> tuple[list, str]:
    monkeypatch.setattr(workflow, "transcribe", fake)
    monkeypatch.setattr(workflow, "WORD_TIME_RETRY_WAIT_S", 0.0)  # keep tests fast
    return await workflow._fetch_word_times(_client(), Path("note.ogg"), models)


async def test_primary_times_used_word_model_not_asked(monkeypatch):
    fake = FakeTranscriber({"accurate-model": [GOOD_RESULT]})
    words, source = await _run(fake, monkeypatch, _models())
    assert source == "word"
    assert words == [
        {"word": "alpha", "start": 1.0, "end": 1.3},
        {"word": "beta", "start": 1.5, "end": 1.8},
    ]
    assert fake.calls == ["accurate-model"]


async def test_primary_exception_does_not_stop_word_model(monkeypatch):
    fake = FakeTranscriber({"accurate-model": [RuntimeError("boom")], "wordy-model": [GOOD_RESULT]})
    words, source = await _run(fake, monkeypatch, _models())
    assert source == "word_model"
    assert words[0]["word"] == "alpha"
    assert fake.calls == ["accurate-model", "wordy-model"]


async def test_primary_all_zero_times_goes_to_word_model(monkeypatch):
    fake = FakeTranscriber({"accurate-model": [ZERO_RESULT], "wordy-model": [GOOD_RESULT]})
    _words, source = await _run(fake, monkeypatch, _models())
    assert source == "word_model"
    assert fake.calls == ["accurate-model", "wordy-model"]


async def test_all_zero_times_then_success(monkeypatch):
    # Word model answers, but the first answer has every time 0: ask again.
    fake = FakeTranscriber(
        {
            "accurate-model": [_result([], text="some text")],
            "wordy-model": [ZERO_RESULT, GOOD_RESULT],
        }
    )
    words, source = await _run(fake, monkeypatch, _models())
    assert source == "word_model"
    assert words == [
        {"word": "alpha", "start": 1.0, "end": 1.3},
        {"word": "beta", "start": 1.5, "end": 1.8},
    ]
    assert fake.calls == ["accurate-model", "wordy-model", "wordy-model"]


async def test_all_attempts_fail_returns_no_words(monkeypatch):
    fake = FakeTranscriber(
        {"accurate-model": [RuntimeError("boom")], "wordy-model": [RuntimeError("down")]}
    )
    words, source = await _run(fake, monkeypatch, _models())
    assert words == []
    assert source == "none"
    # One ask plus at most two more retries of the word model; no exception.
    assert fake.calls == ["accurate-model", "wordy-model", "wordy-model", "wordy-model"]


async def test_no_separate_word_model_configured(monkeypatch):
    fake = FakeTranscriber({"only-model": [RuntimeError("boom")]})
    words, source = await _run(fake, monkeypatch, _models(asr="only-model", word="only-model"))
    assert words == []
    assert source == "none"
    assert fake.calls == ["only-model"]


# --- the DBOS step itself, end to end with a scripted transcribe -------------


@pytest.fixture
def timing_settings(database_url: str, tmp_path: Path):
    """Runtime settings + a capture row + models config, for step tests."""
    from studio.director.db import get_sync_engine

    settings = Settings(
        database_url=database_url,
        media_dir=tmp_path / "media",
        allowed_origins="http://testserver",
        sse_heartbeat_s=0.15,
        inference_api_key=None,
    )
    set_runtime_settings(settings)
    eng = get_sync_engine(database_url)
    cap_id = uuid.uuid4()
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO setting (section, data, secrets, updated_at) "
                "VALUES ('models', CAST(:models AS jsonb), '{}'::jsonb, now())"
            ),
            {"models": MODELS_JSON},
        )
        conn.execute(
            text(
                "INSERT INTO capture (id, client_id, kind, state, mime_type, started_at, "
                "last_activity_at, finalized_at, saved_through_ms) "
                "VALUES (:id, :clid, 'review', 'finalized', 'audio/webm', now(), now(), "
                "now(), 20000)"
            ),
            {"id": cap_id, "clid": uuid.uuid4()},
        )
    audio_path = ChunkStorage(settings.media_dir).joined_audio_path(cap_id)
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"placeholder")  # never decoded: transcribe is scripted
    yield cap_id
    set_runtime_settings(None)


async def test_step_recovers_from_primary_failure(timing_settings, monkeypatch):
    monkeypatch.setattr(workflow, "WORD_TIME_RETRY_WAIT_S", 0.0)
    fake = FakeTranscriber({"accurate-model": [RuntimeError("boom")], "wordy-model": [GOOD_RESULT]})
    monkeypatch.setattr(workflow, "transcribe", fake)
    out = json.loads(await workflow.step_review_timing(str(timing_settings), str(uuid.uuid4())))
    assert out["source"] == "word_model"
    assert out["words"][0] == {"word": "alpha", "start": 1.0, "end": 1.3}
    assert fake.calls == ["accurate-model", "wordy-model"]


async def test_step_all_zero_times_then_success(timing_settings, monkeypatch):
    monkeypatch.setattr(workflow, "WORD_TIME_RETRY_WAIT_S", 0.0)
    fake = FakeTranscriber(
        {
            "accurate-model": [ZERO_RESULT],
            "wordy-model": [ZERO_RESULT, GOOD_RESULT],
        }
    )
    monkeypatch.setattr(workflow, "transcribe", fake)
    out = json.loads(await workflow.step_review_timing(str(timing_settings), str(uuid.uuid4())))
    assert out["source"] == "word_model"
    assert len(out["words"]) == 2
    assert fake.calls == ["accurate-model", "wordy-model", "wordy-model"]


async def test_step_never_fails_when_everything_fails(timing_settings, monkeypatch):
    monkeypatch.setattr(workflow, "WORD_TIME_RETRY_WAIT_S", 0.0)
    fake = FakeTranscriber(
        {"accurate-model": [RuntimeError("boom")], "wordy-model": [RuntimeError("down")]}
    )
    monkeypatch.setattr(workflow, "transcribe", fake)
    out = json.loads(await workflow.step_review_timing(str(timing_settings), str(uuid.uuid4())))
    assert out == {"words": [], "source": "none"}  # moments estimate; review continues
    assert fake.calls == ["accurate-model", "wordy-model", "wordy-model", "wordy-model"]
