"""Offline stand-in for the inference client: no network, fully deterministic.

``speech`` returns a tone whose duration and pitch encode the requested text
and the call number for that text, so ``transcriptions`` can map an uploaded
file back to ``(text, call)`` by content hash and return a scripted verdict.
Files the fake did not generate (the joined narration, second-opinion region
clips) fall back to ``default_verdict`` or a duration bucket
(``verdicts_by_duration``), which is how the second-opinion branches are
driven offline.

Test hooks: ``block_file`` + ``block_after_calls`` make the Nth transcription
call wait until ``block_file`` disappears (for SIGKILL restart tests), and
``call_log`` appends one JSON line per transcription call so a test can
observe progress and then kill the worker.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import wave
from pathlib import Path

import numpy as np

TONE_RATE = 24000


def tone_pcm(
    duration_s: float, rate: int = TONE_RATE, freq: float = 440.0, amplitude: float = 8000.0
) -> np.ndarray:
    """A sine tone with 5 ms fades at both ends (a clean energy onset)."""
    samples = max(1, int(round(duration_s * rate)))
    t = np.arange(samples) / rate
    pcm = (np.sin(2 * np.pi * freq * t) * amplitude).astype("<i2")
    fade = max(1, int(0.005 * rate))
    if len(pcm) > 2 * fade:
        ramp = np.linspace(0.0, 1.0, fade)
        pcm[:fade] = (pcm[:fade] * ramp).astype("<i2")
        pcm[-fade:] = (pcm[-fade:] * ramp[::-1]).astype("<i2")
    return pcm


def wav_bytes(pcm: np.ndarray, rate: int = TONE_RATE) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(np.asarray(pcm, dtype="<i2").tobytes())
    return buffer.getvalue()


def wav_duration_s(data: bytes) -> float | None:
    try:
        with wave.open(io.BytesIO(data), "rb") as handle:
            return handle.getnframes() / handle.getframerate()
    except (wave.Error, EOFError):
        return None


def words_for(text: str, duration_s: float) -> list[dict]:
    """Evenly spaced word times covering ``text`` over ``duration_s``."""
    parts = [word for word in text.split() if word.strip()]
    count = max(1, len(parts))
    return [
        {
            "word": word,
            "start": index * duration_s / count,
            "end": (index + 1) * duration_s / count,
        }
        for index, word in enumerate(parts)
    ]


class FakeInference:
    """Duck-typed stand-in for ``studio.voice.client.InferenceClient``."""

    def __init__(self, *, sample_rate: int = TONE_RATE) -> None:
        self.sample_rate = sample_rate
        #: (spoken text, call index) -> verdict {"text", "words"?}
        self.verdicts: dict[tuple[str, int], dict] = {}
        #: rounded clip duration (s) -> verdict, for clips the fake did not generate
        self.verdicts_by_duration: dict[float, dict] = {}
        #: verdict for files the fake cannot attribute (joined audio, regions)
        self.default_verdict: dict = {"text": ""}
        self.speech_calls: list[dict] = []
        self.transcription_calls: list[dict] = []
        self._speech_count: dict[str, int] = {}
        self._wav_by_hash: dict[str, tuple[str, int]] = {}
        # Test hooks (also read by the worker scripts from a JSON config).
        self.block_file: Path | None = None
        self.block_after_calls: int | None = None
        self.call_log: Path | None = None

    # -- deterministic audio generation ---------------------------------------

    def duration_for(self, text: str, call: int) -> float:
        return 0.4 + 0.05 * len(text) + 0.1 * call

    def freq_for(self, text: str, call: int) -> float:
        # Content-dependent so equal-length texts still get distinct tones
        # (and therefore distinct file hashes).
        digest = int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)
        return 300.0 + (digest % 500) + 0.3 * len(text) + 11.0 * call

    def set_verdict(
        self, text: str, call: int, heard: str, words: list[dict] | None = None
    ) -> None:
        verdict: dict = {"text": heard}
        if words is not None:
            verdict["words"] = words
        self.verdicts[(text, call)] = verdict

    # -- client interface -------------------------------------------------------

    async def speech(
        self,
        *,
        model: str,
        voice: str,
        input: str,
        response_format: str = "wav",
        speed: float | None = None,
    ) -> bytes:
        call = self._speech_count.get(input, 0)
        self._speech_count[input] = call + 1
        pcm = tone_pcm(self.duration_for(input, call), self.sample_rate, self.freq_for(input, call))
        wav = wav_bytes(pcm, self.sample_rate)
        self._wav_by_hash[hashlib.sha256(wav).hexdigest()] = (input, call)
        self.speech_calls.append(
            {"model": model, "voice": voice, "text": input, "call": call, "speed": speed}
        )
        return wav

    async def transcriptions(
        self,
        *,
        model: str,
        file_path: str,
        response_format: str = "json",
        word_times: bool = False,
        language: str | None = None,
    ) -> dict:
        self._record_call(model, file_path, response_format, word_times)
        await self._maybe_block()
        data = await asyncio.to_thread(Path(file_path).read_bytes)
        key = self._wav_by_hash.get(hashlib.sha256(data).hexdigest())
        verdict = self.verdicts.get(key) if key is not None else None
        if verdict is None:
            duration = wav_duration_s(data)
            if duration is not None:
                verdict = self.verdicts_by_duration.get(round(duration, 2))
        if verdict is None:
            verdict = self.default_verdict
        return dict(verdict)

    # -- test hooks ---------------------------------------------------------------

    def _record_call(
        self, model: str, file_path: str, response_format: str, word_times: bool
    ) -> None:
        entry = {
            "model": model,
            "file": Path(file_path).name,
            "response_format": response_format,
            "word_times": word_times,
        }
        self.transcription_calls.append(entry)
        if self.call_log is not None:
            with open(self.call_log, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")

    async def _maybe_block(self) -> None:
        if self.block_file is None:
            return
        if self.block_after_calls is not None:
            if len(self.transcription_calls) != self.block_after_calls:
                return
        await asyncio.to_thread(self._wait_until_released)

    def _wait_until_released(self) -> None:
        import time as time_module

        while self.block_file is not None and self.block_file.exists():
            time_module.sleep(0.05)
