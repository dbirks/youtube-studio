"""Automatic speech recognition for voice notes and narration checks.

``transcribe`` sends audio to an OpenAI-compatible ``/audio/transcriptions``
endpoint. Two model behaviours were observed on the development endpoint
(2026-12-16) and shape this module:

- ``qwen3-asr-1-7b``: accurate words (writes ``PLE`` for spoken ``P L E``),
  segment times only.
- ``nemotron-3-5-asr-0-6b``: word times with ``response_format=verbose_json``
  and ``timestamp_granularities[]=word``, but mishears technical terms.

So the pipeline checks words with the accurate model and takes timing from the
word-times model; this module returns whatever the chosen model provides and
reports which fields came back.

Audio over ``max_chunk_s`` (default 10 minutes) is split at silences with an
overlap so boundary words survive imperfect silence detection, each chunk is
transcribed, times are offset back onto the original timeline, and the overlap
zone is reconciled. The final chunk always ends at the end of the audio: the
tail is never dropped.

Some models return no word list at all (segment times only, or neither). The
result text is therefore merged from the chunks' own text across the overlap on
normalized tokens, so a wordless chunk still contributes its full text: when
any chunk returned text, the result text is never empty.
"""

from __future__ import annotations

import asyncio
import tempfile
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

from studio.voice import audio
from studio.voice.align import AsrWord
from studio.voice.client import InferenceClient
from studio.voice.textnorm import normalize

#: Chunks longer than this are split (task requirement: 10 minutes).
DEFAULT_MAX_CHUNK_S = 600.0
#: Overlap between consecutive chunks (seconds).
DEFAULT_OVERLAP_S = 5.0
#: Sample rate for the silence analysis and the chunk WAVs.
ANALYSIS_RATE = 16000


@dataclass(frozen=True)
class AsrSegment:
    text: str
    start_s: float
    end_s: float


@dataclass
class TranscriptResult:
    text: str
    words: list[AsrWord] = field(default_factory=list)
    segments: list[AsrSegment] = field(default_factory=list)
    model: str = ""
    raw: dict | bytes | None = None
    duration_s: float = 0.0
    chunked: bool = False
    chunk_count: int = 1
    #: Problems found while reconciling chunk overlaps (empty when clean).
    reconciliation_issues: list[str] = field(default_factory=list)


def parse_transcription(raw: dict, model: str, *, duration_s: float = 0.0) -> TranscriptResult:
    """Parse a verbose_json transcription response into a TranscriptResult."""
    text = str(raw.get("text", ""))
    words: list[AsrWord] = []
    for item in raw.get("words") or []:
        if not isinstance(item, dict):
            continue
        word = str(item.get("word", ""))
        try:
            start = float(item.get("start", 0.0))
            end = float(item.get("end", start))
        except (TypeError, ValueError):
            continue
        confidence = item.get("confidence")
        words.append(
            AsrWord(
                text=word,
                start_s=start,
                end_s=max(end, start),
                confidence=float(confidence) if isinstance(confidence, (int, float)) else None,
            )
        )
    segments: list[AsrSegment] = []
    for item in raw.get("segments") or []:
        if not isinstance(item, dict):
            continue
        try:
            start = float(item.get("start", 0.0))
            end = float(item.get("end", start))
        except (TypeError, ValueError):
            continue
        segments.append(AsrSegment(text=str(item.get("text", "")), start_s=start, end_s=end))
    duration = float(raw.get("duration") or duration_s or 0.0)
    return TranscriptResult(
        text=text, words=words, segments=segments, model=model, raw=raw, duration_s=duration
    )


async def _transcribe_file(
    client: InferenceClient,
    path: str | Path,
    model: str,
    word_times: bool,
) -> dict:
    raw = await client.transcriptions(
        model=model,
        file_path=str(path),
        response_format="verbose_json",
        word_times=word_times,
    )
    if not isinstance(raw, dict):
        raise TypeError("expected a verbose_json transcription response")
    return raw


def _canonical_token_keys(tokens: list[str]) -> list[str]:
    """Canonical match keys for surface tokens.

    Tokens that normalize to nothing (punctuation, fragments) get a unique key
    so they never match anything and are always kept.
    """
    keys: list[str] = []
    for index, token in enumerate(tokens):
        normalized = normalize(token)
        keys.append(normalized[0].canonical if normalized else f"\x00unmatched-{index}")
    return keys


def merge_chunk_texts(
    previous: str,
    following: str,
    *,
    window_tokens: int = 40,
    min_match_tokens: int = 2,
) -> tuple[str, list[str]]:
    """Merge two consecutive chunks' texts across their speech overlap.

    The overlap zone is the tail of *previous* against the head of *following*.
    Canonical tokens (via ``normalize``) are matched between the last
    *window_tokens* of *previous* and the first *window_tokens* of *following*:
    equal blocks of at least *min_match_tokens* tokens are kept once, as the
    previous chunk's copy, and unmatched tokens on either side are kept, so
    doubtful words survive. When nothing matches at all, both texts are kept in
    full and an issue is reported (possible duplicated speech).
    """
    previous = (previous or "").strip()
    following = (following or "").strip()
    if not previous:
        return following, []
    if not following:
        return previous, []
    prev_tokens = previous.split()
    new_tokens = following.split()
    prev_keys = _canonical_token_keys(prev_tokens[-window_tokens:])
    new_keys = _canonical_token_keys(new_tokens[:window_tokens])
    matcher = SequenceMatcher(None, prev_keys, new_keys, autojunk=False)
    matched_new: set[int] = set()
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal" and (i2 - i1) >= min_match_tokens:
            matched_new.update(range(j1, j2))
    if not matched_new:
        return " ".join(prev_tokens + new_tokens), [
            "no overlap match between consecutive chunk texts; "
            "possible duplicated speech, both sides kept"
        ]
    merged = prev_tokens + [t for j, t in enumerate(new_tokens) if j not in matched_new]
    return " ".join(merged), []


def _offset_words(words: list[AsrWord], offset_s: float) -> list[AsrWord]:
    return [
        AsrWord(
            text=w.text,
            start_s=w.start_s + offset_s,
            end_s=w.end_s + offset_s,
            confidence=w.confidence,
        )
        for w in words
    ]


def reconcile_chunks(
    previous: list[AsrWord],
    following: list[AsrWord],
    *,
    overlap_start_s: float,
    overlap_end_s: float,
) -> tuple[list[AsrWord], list[str]]:
    """Merge two chunk word lists across their overlap zone (absolute times).

    Words from ``previous`` that end before the overlap zone are kept. Inside
    the zone, canonical tokens are matched between the chunks: matched words are
    kept once (the copy nearer the middle of its chunk, i.e. better isolated),
    and unmatched duplicates are reported as issues. Words of ``following``
    inside the zone that match nothing are kept.
    """
    issues: list[str] = []
    head = [w for w in previous if w.end_s <= overlap_start_s]
    tail = [w for w in previous if w.end_s > overlap_start_s]
    zone = [w for w in following if w.start_s < overlap_end_s]
    outside = [w for w in following if w.start_s >= overlap_end_s]

    tail_keys = [normalize(w.text)[0].canonical if normalize(w.text) else "" for w in tail]
    zone_keys = [normalize(w.text)[0].canonical if normalize(w.text) else "" for w in zone]
    matcher = SequenceMatcher(None, tail_keys, zone_keys, autojunk=False)
    matched_zone: set[int] = set()
    keep_tail_indices: set[int] = set()
    for tag, i1, i2, j1, _j2 in matcher.get_opcodes():
        if tag != "equal":
            continue
        for k in range(i2 - i1):
            prev_index = i1 + k
            zone_index = j1 + k
            prev_word = tail[prev_index]
            zone_word = zone[zone_index]
            # Prefer the copy whose start is further from its chunk edge:
            # previous-chunk copies near the chunk end vs following-chunk copies
            # near the chunk start are both risky; keep the later (following) copy
            # when it starts inside the overlap (it had the boundary in context).
            chosen = zone_word if zone_word.start_s >= prev_word.start_s else prev_word
            if chosen is zone_word:
                head.append(zone_word)
            else:
                head.append(prev_word)
            # The zone copy is consumed either way; without this mark the final
            # unmatched-zone pass would append the chosen word a second time.
            matched_zone.add(zone_index)
            keep_tail_indices.add(prev_index)
    for index, word in enumerate(tail):
        if index not in keep_tail_indices:
            # Unmatched overlap word: keep it (never silently drop) and flag it;
            # the next chunk may have heard the same word differently.
            head.append(word)
            issues.append(
                f"unmatched overlap word {word.text!r} at {word.start_s:.2f}s "
                "kept from previous chunk; check for duplication"
            )
    for index, word in enumerate(zone):
        if index not in matched_zone:
            head.append(word)
    head.sort(key=lambda w: w.start_s)
    return head + outside, issues


async def transcribe(
    client: InferenceClient,
    path: str | Path,
    *,
    model: str,
    word_times: bool = False,
    max_chunk_s: float = DEFAULT_MAX_CHUNK_S,
    overlap_s: float = DEFAULT_OVERLAP_S,
) -> TranscriptResult:
    """Transcribe an audio file; chunk long audio at silences, keep the tail."""
    path = Path(path)
    pcm = await asyncio.to_thread(audio.decode_pcm, path, ANALYSIS_RATE)
    duration_s = len(pcm) / ANALYSIS_RATE
    chunks = audio.split_points_at_silences(
        pcm, ANALYSIS_RATE, max_chunk_s=max_chunk_s, overlap_s=overlap_s
    )
    raws: list[dict] = []
    words: list[AsrWord] = []
    segments: list[AsrSegment] = []
    issues: list[str] = []
    merged_text = ""
    prev_end_s = 0.0
    # The overlap carries about overlap_s seconds of speech (~3 words/s); the
    # window is generous so a misheard boundary still matches.
    text_window = max(32, int(overlap_s * 8))
    with tempfile.TemporaryDirectory(prefix="studio-asr-") as tmp:
        for index, (start_s, end_s) in enumerate(chunks):
            first = int(start_s * ANALYSIS_RATE)
            last = int(end_s * ANALYSIS_RATE) if end_s < duration_s else len(pcm)
            chunk_pcm = pcm[first:last]
            chunk_path = Path(tmp) / f"chunk-{index}.wav"
            await asyncio.to_thread(audio.write_wav, chunk_path, chunk_pcm, ANALYSIS_RATE)
            raw = await _transcribe_file(client, chunk_path, model, word_times)
            raws.append(raw)
            part = parse_transcription(raw, model, duration_s=end_s - start_s)
            # A chunk with no word list (segment-times-only models) still has
            # text; keep it so the result text never loses a chunk.
            chunk_text = part.text.strip() or " ".join(w.text for w in part.words)
            if index == 0:
                merged_text = chunk_text
                words = _offset_words(part.words, start_s)
                segments = [
                    AsrSegment(text=s.text, start_s=s.start_s + start_s, end_s=s.end_s + start_s)
                    for s in part.segments
                ]
            else:
                merged_text, text_issues = merge_chunk_texts(
                    merged_text, chunk_text, window_tokens=text_window
                )
                issues.extend(text_issues)
                new_words = _offset_words(part.words, start_s)
                if new_words and words:
                    words, chunk_issues = reconcile_chunks(
                        words,
                        new_words,
                        overlap_start_s=start_s,
                        # The overlap zone ends where the PREVIOUS chunk ended,
                        # not at the end of this chunk; words after it are new
                        # speech and must never be matched away.
                        overlap_end_s=prev_end_s,
                    )
                    issues.extend(chunk_issues)
                elif new_words:
                    words = new_words
                # Segments starting inside the overlap zone were already
                # reported by the previous chunk; keeping them again would
                # duplicate them. Times stay absolute.
                segments.extend(
                    [
                        AsrSegment(
                            text=s.text, start_s=s.start_s + start_s, end_s=s.end_s + start_s
                        )
                        for s in part.segments
                        if s.start_s + start_s >= prev_end_s - 1e-6
                    ]
                )
            prev_end_s = end_s
    text = merged_text
    total_raw: dict = {
        "text": text,
        "words": [
            {"word": w.text, "start": w.start_s, "end": w.end_s, "confidence": w.confidence}
            for w in words
        ],
        "segments": [{"text": s.text, "start": s.start_s, "end": s.end_s} for s in segments],
        "duration": duration_s,
        "model": model,
        "chunk_count": len(chunks),
        "chunks": [[start_s, end_s] for start_s, end_s in chunks],
        "chunk_raw": raws if len(raws) > 1 else None,
    }
    if not chunks[-1][1] >= duration_s - 0.05:
        issues.append("final chunk does not reach the end of the audio")
    return TranscriptResult(
        text=text,
        words=words,
        segments=segments,
        model=model,
        raw=total_raw,
        duration_s=duration_s,
        chunked=len(chunks) > 1,
        chunk_count=len(chunks),
        reconciliation_issues=issues,
    )
