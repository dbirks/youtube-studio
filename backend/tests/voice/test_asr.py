"""ASR: response parsing, silence splitting, overlap reconciliation, tail kept."""

import io
import wave

import httpx
import numpy as np

from studio.voice import audio
from studio.voice.asr import (
    merge_chunk_texts,
    parse_transcription,
    reconcile_chunks,
    transcribe,
)
from studio.voice.client import InferenceClient

RATE = 16000


def _pcm_with_silences() -> np.ndarray:
    """25 s of 1 kHz tone with 0.5 s silences at 5, 11, 17 s."""
    total = np.zeros(25 * RATE, dtype="<i2")
    tone = (np.sin(2 * np.pi * 440 * np.arange(len(total)) / RATE) * 8000).astype("<i2")
    total[:] = tone
    for start in (5.0, 11.0, 17.0):
        lo = int(start * RATE)
        hi = int((start + 0.5) * RATE)
        total[lo:hi] = 0
    return total


def _wav_bytes(pcm: np.ndarray, rate: int) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm.tobytes())
    return buffer.getvalue()


def test_parse_transcription_words_and_segments():
    raw = {
        "text": "hello world",
        "duration": 1.5,
        "words": [
            {"word": "hello", "start": 0.1, "end": 0.4, "confidence": 0.9},
            {"word": "world", "start": 0.5, "end": 0.9},
        ],
        "segments": [{"text": "hello world", "start": 0.0, "end": 1.0}],
    }
    result = parse_transcription(raw, "model-x")
    assert result.text == "hello world"
    assert [w.text for w in result.words] == ["hello", "world"]
    assert result.words[0].confidence == 0.9
    assert result.words[1].confidence is None
    assert result.segments[0].end_s == 1.0
    assert result.duration_s == 1.5


def test_parse_transcription_segment_times_only():
    raw = {"text": "hi", "segments": [{"text": "hi", "start": 0.0, "end": 0.5}]}
    result = parse_transcription(raw, "qwen3-asr-1-7b")
    assert result.words == []
    assert len(result.segments) == 1


def test_split_points_at_silences_respects_bounds():
    pcm = _pcm_with_silences()
    chunks = audio.split_points_at_silences(pcm, RATE, max_chunk_s=6.0, overlap_s=1.0)
    assert chunks[0][0] == 0.0
    assert chunks[-1][1] == len(pcm) / RATE  # tail never dropped
    # The silence at 5.0-5.5 s is inside the first window -> cut at its midpoint.
    assert abs(chunks[0][1] - 5.25) < 1e-9
    for start, end in chunks:
        assert 0.0 <= start < end
        assert end - start <= 6.0 + 1.0 + 1e-9  # max chunk + overlap allowance
    # Consecutive chunks overlap by the configured overlap (within silence slack).
    for (_, end_a), (start_b, _) in zip(chunks, chunks[1:], strict=False):
        assert start_b < end_a
    # Chunks cover the whole audio without gaps.
    pairs = list(zip(chunks, chunks[1:], strict=False))
    assert all(end_a >= start_b - 1e-9 for (_, end_a), (start_b, _) in pairs)


def test_split_short_audio_single_chunk():
    pcm = np.zeros(RATE * 3, dtype="<i2")
    chunks = audio.split_points_at_silences(pcm, RATE, max_chunk_s=600.0, overlap_s=5.0)
    assert chunks == [(0.0, 3.0)]


def test_split_without_silences_falls_back_to_fixed_cuts():
    pcm = (np.sin(2 * np.pi * 440 * np.arange(25 * RATE) / RATE) * 8000).astype("<i2")
    chunks = audio.split_points_at_silences(pcm, RATE, max_chunk_s=10.0, overlap_s=2.0)
    assert chunks[-1][1] == 25.0
    assert len(chunks) >= 3


def test_reconcile_chunks_deduplicates_overlap():
    from studio.voice.align import AsrWord

    previous = [
        AsrWord("The", 0.0, 0.3),
        AsrWord("model", 0.4, 0.8),
        AsrWord("works", 0.9, 1.3),  # inside the overlap zone
    ]
    following = [
        AsrWord("works", 0.1, 0.5),  # heard again in the next chunk
        AsrWord("well", 0.7, 1.0),
    ]
    merged, issues = reconcile_chunks(previous, following, overlap_start_s=0.5, overlap_end_s=2.0)
    texts = [w.text for w in merged]
    assert texts.count("works") == 1  # overlap word kept exactly once
    assert "well" in texts
    assert "model" in texts  # unmatched overlap word kept, not dropped
    assert issues  # ...and flagged for review
    starts = [w.start_s for w in merged]
    assert starts == sorted(starts)
    assert all(w.start_s <= w.end_s for w in merged)


def test_reconcile_chunks_reports_unmatched_duplicates():
    from studio.voice.align import AsrWord

    previous = [AsrWord("works", 0.6, 0.9)]
    following = [AsrWord("wokrs", 0.6, 0.9)]  # ASR misheard it in the next chunk
    merged, issues = reconcile_chunks(previous, following, overlap_start_s=0.5, overlap_end_s=2.0)
    assert issues  # duplication flagged, words not silently dropped
    assert len(merged) == 2


def _client_with_chunk_responses(responses: list[dict]) -> InferenceClient:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        index = min(calls["count"], len(responses) - 1)
        calls["count"] += 1
        return httpx.Response(200, json=responses[index])

    return InferenceClient(
        "https://example.test/v1", api_key="***", transport=httpx.MockTransport(handler)
    )


async def test_transcribe_single_chunk(tmp_path):
    wav_path = tmp_path / "note.wav"
    audio.write_wav(wav_path, np.zeros(RATE * 2, dtype="<i2"), RATE)
    client = _client_with_chunk_responses(
        [
            {
                "text": "hello there",
                "duration": 2.0,
                "segments": [{"text": "hello there", "start": 0.0, "end": 1.8}],
                "words": [
                    {"word": "hello", "start": 0.1, "end": 0.5},
                    {"word": "there", "start": 0.6, "end": 1.0},
                ],
            }
        ]
    )
    result = await transcribe(client, wav_path, model="qwen3-asr-1-7b", word_times=True)
    assert not result.chunked
    assert result.text == "hello there"
    assert [w.text for w in result.words] == ["hello", "there"]
    assert result.model == "qwen3-asr-1-7b"
    assert result.reconciliation_issues == []


async def test_transcribe_long_audio_chunks_and_keeps_tail(tmp_path):
    # 25 s audio with silences; force chunking with a small max chunk size.
    pcm = _pcm_with_silences()
    wav_path = tmp_path / "long-note.wav"
    audio.write_wav(wav_path, pcm, RATE)
    responses = []
    for chunk_index in range(10):
        responses.append(
            {
                "text": f"chunk {chunk_index} words here",
                "duration": 8.0,
                "segments": [{"text": f"chunk {chunk_index}", "start": 0.0, "end": 7.0}],
                "words": [
                    {"word": "chunk", "start": 0.2, "end": 0.6},
                    {"word": str(chunk_index), "start": 0.7, "end": 1.1},
                    {"word": "words", "start": 1.2, "end": 1.6},
                    {"word": "here", "start": 1.7, "end": 2.1},
                ],
            }
        )
    client = _client_with_chunk_responses(responses)
    result = await transcribe(
        client, wav_path, model="qwen3-asr-1-7b", max_chunk_s=8.0, overlap_s=1.0
    )
    assert result.chunked
    assert result.chunk_count >= 3
    # The last chunk must reach the end of the audio: the tail is never dropped.
    assert result.raw is not None
    assert result.raw["chunk_count"] == result.chunk_count
    assert abs(result.raw["chunks"][-1][1] - result.duration_s) < 1e-6
    # Words from the last chunk are present on the timeline.
    last_chunk_start = result.raw["chunks"][-1][0]
    assert any(w.start_s >= last_chunk_start for w in result.words)
    # Every chunk's unique number appears in the reconciled words.
    numbers = [w.text for w in result.words if w.text.isdigit()]
    assert len(set(numbers)) >= result.chunk_count - 1


def test_merge_chunk_texts_keeps_overlap_once():
    previous = "the quick brown fox jumps over the lazy dog"
    following = "the lazy dog runs far away"
    merged, issues = merge_chunk_texts(previous, following)
    assert issues == []
    assert merged == "the quick brown fox jumps over the lazy dog runs far away"
    assert merged.count(" lazy ") == 1  # overlap words kept exactly once


def test_merge_chunk_texts_flags_when_nothing_matches():
    previous = "alpha beta gamma"
    following = "delta epsilon zeta"
    merged, issues = merge_chunk_texts(previous, following)
    assert merged == "alpha beta gamma delta epsilon zeta"  # nothing dropped
    assert issues  # ...but possible duplication is reported


def test_merge_chunk_texts_misheard_overlap_keeps_doubtful_words():
    previous = "we discuss per layer embeddings now"
    following = "per layer embeddings now and beyond"
    merged, issues = merge_chunk_texts(previous, following)
    assert issues == []
    assert merged.count("embeddings") == 1  # the matched block is kept once
    assert "beyond" in merged


def test_merge_chunk_texts_single_token_overlap_is_not_matched():
    # A one-token coincidence must not drop words; both sides survive.
    previous = "because the"
    following = "the data shows"
    merged, issues = merge_chunk_texts(previous, following)
    assert merged == "because the the data shows"
    assert issues


def test_merge_chunk_texts_empty_sides():
    assert merge_chunk_texts("", "hello there")[0] == "hello there"
    assert merge_chunk_texts("hello there", "")[0] == "hello there"


def _word_list(texts_with_times: list[tuple[str, float]]) -> list[dict]:
    return [{"word": w, "start": t, "end": t + 0.3} for w, t in texts_with_times]


def _text_only_response(text: str) -> dict:
    """A qwen3-asr-style response: text and segments, no words at all."""
    return {
        "text": text,
        "duration": 8.0,
        "segments": [{"text": text, "start": 0.0, "end": 7.5}],
    }


async def test_transcribe_chunks_without_words_keep_text(tmp_path):
    # The live failure: a >600 s note on qwen3-asr (no word list) returned ''.
    pcm = _pcm_with_silences()  # 25 s; max_chunk_s=8 -> chunks (0,8),(7,16),(15,25)
    wav_path = tmp_path / "long-note.wav"
    audio.write_wav(wav_path, pcm, RATE)
    texts = [
        "alpha beta gamma delta",
        "gamma delta epsilon zulu",
        "epsilon zulu echo foxtrot",
    ]
    client = _client_with_chunk_responses([_text_only_response(t) for t in texts])
    result = await transcribe(
        client, wav_path, model="qwen3-asr-1-7b", max_chunk_s=8.0, overlap_s=1.0
    )
    assert result.chunked and result.chunk_count == 3
    assert result.words == []  # the model gave no words
    assert result.text  # never empty when the service returned text
    for word in ("alpha", "beta", "gamma", "delta", "epsilon", "zulu", "echo", "foxtrot"):
        assert result.text.count(word) == 1, f"{word!r} duplicated or lost"
    # Segments in the overlap zone are not reported twice.
    seg_texts = [s.text for s in result.segments]
    assert seg_texts == [texts[0]]
    assert result.reconciliation_issues == []


async def test_transcribe_mixed_word_and_text_only_chunks_keep_all_text(tmp_path):
    pcm = _pcm_with_silences()
    wav_path = tmp_path / "mixed-note.wav"
    audio.write_wav(wav_path, pcm, RATE)
    responses = [
        {
            **_text_only_response("one two three four"),
            "words": _word_list([("one", 0.2), ("two", 0.6), ("three", 1.0), ("four", 1.4)]),
        },
        _text_only_response("three four five six"),  # text only, no words
        {
            **_text_only_response("five six seven eight"),
            "words": _word_list([("five", 0.2), ("six", 0.6), ("seven", 1.0), ("eight", 1.4)]),
        },
    ]
    client = _client_with_chunk_responses(responses)
    result = await transcribe(
        client, wav_path, model="qwen3-asr-1-7b", max_chunk_s=8.0, overlap_s=1.0
    )
    assert result.chunked
    for word in ("one", "two", "three", "four", "five", "six", "seven", "eight"):
        assert result.text.count(word) == 1, f"{word!r} duplicated or lost"
    # Words survive only where the model gave them, with absolute times:
    # chunk 0 starts at 0.0, chunk 2 at 15.0 s.
    assert [w.text for w in result.words] == [
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
        "seven",
        "eight",
    ]
    assert result.words[4].start_s == 15.2  # "five" = chunk-2 local 0.2 + 15.0


async def test_transcribe_overlap_end_is_previous_chunk_end(tmp_path, monkeypatch):
    # The overlap zone ends where the previous chunk ended; passing the whole
    # new chunk as the zone would let later words be matched away.
    from studio.voice import asr as asr_mod

    seen: list[tuple[float, float]] = []
    real_reconcile = asr_mod.reconcile_chunks

    def spy(previous, following, *, overlap_start_s, overlap_end_s):
        seen.append((overlap_start_s, overlap_end_s))
        return real_reconcile(
            previous, following, overlap_start_s=overlap_start_s, overlap_end_s=overlap_end_s
        )

    monkeypatch.setattr(asr_mod, "reconcile_chunks", spy)
    pcm = _pcm_with_silences()
    wav_path = tmp_path / "zone-note.wav"
    audio.write_wav(wav_path, pcm, RATE)
    responses = [
        {
            **_text_only_response(f"chunk {i} words"),
            "words": _word_list([(f"w{i}", 0.2), ("tail", 0.5)]),
        }
        for i in range(3)
    ]
    client = _client_with_chunk_responses(responses)
    await transcribe(client, wav_path, model="qwen3-asr-1-7b", max_chunk_s=8.0, overlap_s=1.0)
    # Chunks are (0,8),(7,16),(15,25): zones are [7,8] and [15,16].
    assert seen == [(7.0, 8.0), (15.0, 16.0)]


def test_reconcile_overlap_end_difference_shown():
    """overlap_end_s must be the previous chunk's end, not the new chunk's end.

    With the correct zone [9.0, 10.0], the previous chunk's "zig" stays (flagged)
    and the outside "zig" at 12.0 s is new speech. With the wrong zone (the whole
    new chunk), the outside "zig" swallows the previous copy silently.
    """
    from studio.voice.align import AsrWord

    previous = [AsrWord("zig", 9.2, 9.6)]  # ends inside the overlap zone
    following = [AsrWord("zag", 9.1, 9.5), AsrWord("zig", 12.0, 12.4)]
    merged, issues = reconcile_chunks(previous, following, overlap_start_s=9.0, overlap_end_s=10.0)
    texts = [w.text for w in merged]
    assert texts.count("zig") == 2  # overlap copy kept + the later real occurrence
    assert "zag" in texts
    assert issues  # doubtful unmatched overlap words flagged
    merged_bad, _issues_bad = reconcile_chunks(
        previous, following, overlap_start_s=9.0, overlap_end_s=20.0
    )
    assert [w.text for w in merged_bad].count("zig") == 1  # previous copy matched away
