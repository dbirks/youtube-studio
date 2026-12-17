"""Server-side speech-level check on decoded PCM.

Input is raw s16le mono PCM (what ffmpeg emits for ``-f s16le -ac 1``).
The check is deliberately simple and conservative: filing a quiet note is better
than losing audio, so anything above ~-46 dBFS RMS across at least 4 frames
counts as speech, and decode/analysis failures are handled by the caller as speech.
"""

from dataclasses import dataclass
from pathlib import Path

import numpy as np

#: Frame size: 30 ms of audio at 48 kHz.
FRAME_SAMPLES = 1440
FRAME_BYTES = FRAME_SAMPLES * 2  # s16le = 2 bytes per sample

#: Number of frames analysed per numpy block.
BLOCK_FRAMES = 4096
BLOCK_BYTES = FRAME_BYTES * BLOCK_FRAMES

#: RMS threshold in s16 counts (full scale is 32768). ~-46 dBFS.
SPEECH_RMS_THRESHOLD = 164.0

#: A capture needs at least this many speech-level frames (~120 ms) to count as speech.
MIN_SPEECH_FRAMES = 4


@dataclass(frozen=True)
class SpeechAnalysis:
    speech: bool
    speech_frames: int
    total_frames: int
    max_rms: float


def _frame_rms(samples: np.ndarray) -> np.ndarray:
    squared = np.square(samples, dtype=np.int64)
    if squared.ndim == 1:
        return np.sqrt(squared.sum(dtype=np.int64) / len(samples))
    sums = squared.sum(axis=1, dtype=np.int64)
    return np.sqrt(sums / FRAME_SAMPLES)


class SpeechStreamAnalyzer:
    """Incrementally analyze streaming s16le mono PCM without buffering on disk."""

    def __init__(self) -> None:
        self._tail = bytearray()
        self.speech_frames = 0
        self.total_frames = 0
        self.max_rms = 0.0

    def feed(self, data: bytes) -> None:
        if not data:
            return
        if self._tail:
            self._tail.extend(data)
            full_bytes = (len(self._tail) // FRAME_BYTES) * FRAME_BYTES
            if full_bytes:
                chunk = bytes(self._tail[:full_bytes])
                del self._tail[:full_bytes]
                self._process_full_frames(chunk)
            return

        full_bytes = (len(data) // FRAME_BYTES) * FRAME_BYTES
        if full_bytes:
            self._process_full_frames(memoryview(data)[:full_bytes])
        remainder = len(data) - full_bytes
        if remainder:
            self._tail.extend(data[full_bytes:])

    def _process_full_frames(self, view: bytes | memoryview) -> None:
        samples = np.frombuffer(view, dtype="<i2")
        full_frames = len(samples) // FRAME_SAMPLES
        if not full_frames:
            return
        frames = samples.reshape(full_frames, FRAME_SAMPLES)
        rms = _frame_rms(frames)
        self.speech_frames += int(np.count_nonzero(rms >= SPEECH_RMS_THRESHOLD))
        block_max = float(rms.max())
        if block_max > self.max_rms:
            self.max_rms = block_max
        self.total_frames += full_frames

    def finish(self) -> SpeechAnalysis:
        # Handle any trailing partial frame (at least one 2-byte s16le sample).
        usable_bytes = (len(self._tail) // 2) * 2
        if usable_bytes:
            tail_bytes = bytes(self._tail[:usable_bytes])
            self._tail.clear()
            samples = np.frombuffer(tail_bytes, dtype="<i2")
            tail_rms = float(_frame_rms(samples))
            if tail_rms > self.max_rms:
                self.max_rms = tail_rms
            if tail_rms >= SPEECH_RMS_THRESHOLD:
                self.speech_frames += 1
            self.total_frames += 1
        else:
            self._tail.clear()
        return SpeechAnalysis(
            speech=self.speech_frames >= MIN_SPEECH_FRAMES,
            speech_frames=self.speech_frames,
            total_frames=self.total_frames,
            max_rms=self.max_rms,
        )


def analyze_pcm_file(path: Path) -> SpeechAnalysis:
    """Scan a whole s16le mono PCM file in numpy blocks frame by frame."""
    analyzer = SpeechStreamAnalyzer()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(BLOCK_BYTES)
            if not block:
                break
            analyzer.feed(block)
    return analyzer.finish()
