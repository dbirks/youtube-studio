"""Shared builders for the production tests: deterministic scripts and
narrations built from the fake tone generator, so tests and worker scripts
agree byte-for-byte."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

try:  # imported as production.builders by pytest
    from .fake_inference import tone_pcm, wav_bytes
except ImportError:  # standalone: worker scripts put this directory on sys.path
    from fake_inference import tone_pcm, wav_bytes
from studio.production.media.narration import (
    NarrationResult,
    SegmentNarration,
    SegmentWordCheck,
)
from studio.voice.asr import AsrWord
from studio.voice.glossary import Glossary

RATE = 24000
LEAD_S = 0.3  # time.LEAD_SILENCE_MS / 1000


def make_script_dict(**overrides) -> dict:
    """A small valid script: 3 segments, 2 scenes, no glossary terms."""
    data = {
        "language": "en",
        "segments": [
            {"id": "s1", "written": "The table is huge.", "scene_id": "a"},
            {"id": "s2", "written": "One lookup reads one row.", "scene_id": "a"},
            {"id": "s3", "written": "It fits in memory.", "scene_id": "b"},
        ],
        "scenes": [
            {"id": "a", "title": "Table", "showing": "a huge table", "simplifies": "indexing"},
            {"id": "b", "title": "Memory", "showing": "one row", "simplifies": "the rest"},
        ],
        "markers": [],
    }
    data.update(overrides)
    return data


def write_script(data: dict, path: Path) -> Path:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


def segment_duration_s(spoken: str) -> float:
    """The fake speech duration for one text (call 0)."""
    return 0.4 + 0.05 * len(spoken)


def build_narration(script, work_dir: Path, glossary: Glossary | None = None) -> NarrationResult:
    """A deterministic NarrationResult for ``script`` (tones, known offsets)."""
    from studio.production.media.script import Script

    assert isinstance(script, Script)
    glossary = glossary if glossary is not None else Glossary([])
    work_dir.mkdir(parents=True, exist_ok=True)
    parts: list[np.ndarray] = []
    segments: list[SegmentNarration] = []
    cursor = 0
    for index, segment in enumerate(script.segments):
        spoken = glossary.expand(segment.written).spoken_text
        pcm = tone_pcm(segment_duration_s(spoken), RATE)
        wav_path = work_dir / f"segment-{segment.id}.wav"
        wav_path.write_bytes(wav_bytes(pcm, RATE))
        start = cursor
        end = cursor + len(pcm)
        segments.append(
            SegmentNarration(
                id=segment.id,
                written=segment.written,
                spoken=spoken,
                expansion=None,
                wav_path=wav_path,
                start_sample=start,
                end_sample=end,
                start_s=start / RATE,
                end_s=end / RATE,
                pause_after_ms=segment.pause_after_ms,
                check=SegmentWordCheck(
                    id=segment.id,
                    status="pass",
                    ok=True,
                    heard="",
                    differences=[],
                    second_opinion=None,
                    attempts=[],
                    failures=[],
                ),
            )
        )
        cursor = end
        parts.append(pcm)
        if index < len(script.segments) - 1:
            pause = max(0, int(round(segment.pause_after_ms / 1000 * RATE)))
            parts.append(np.zeros(pause, dtype="<i2"))
            cursor += pause
    joined = np.concatenate(parts) if parts else np.zeros(0, dtype="<i2")
    joined_path = work_dir / "narration.wav"
    joined_path.write_bytes(wav_bytes(joined, RATE))
    return NarrationResult(
        joined_path=joined_path,
        sample_rate=RATE,
        duration_s=len(joined) / RATE,
        segments=segments,
        status="pass",
        failed_segment_ids=[],
    )


def auto_words(narration: NarrationResult) -> list[AsrWord]:
    """Evenly spaced word times inside each segment, on the padded timeline."""
    words: list[AsrWord] = []
    for segment in narration.segments:
        tokens = segment.spoken.split()
        count = max(1, len(tokens))
        span = segment.end_s - segment.start_s
        for local, token in enumerate(tokens):
            start = segment.start_s + LEAD_S + span * local / count
            end = segment.start_s + LEAD_S + span * (local + 1) / count
            words.append(AsrWord(text=token, start_s=start, end_s=end))
    return words
