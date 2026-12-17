"""Server-side speech-level check on decoded PCM.

Input is raw s16le mono PCM (what ffmpeg emits for ``-f s16le -ac 1``).
The check is deliberately simple and conservative: filing a quiet note is better
than losing audio, so anything that is not clearly speech-level counts as
"possibly speech" unless the analysis outright fails (handled by the caller).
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

#: RMS threshold in s16 counts (full scale is 32768). ~-36 dBFS.
#: Named constant per task requirement; tune against real captures, not guesses.
SPEECH_RMS_THRESHOLD = 500.0

#: A capture needs at least this many speech-level frames (~300 ms) to count as speech.
MIN_SPEECH_FRAMES = 10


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


def analyze_pcm_file(path: Path) -> SpeechAnalysis:
    """Scan a whole s16le mono PCM file in numpy blocks frame by frame."""
    speech_frames = 0
    total_frames = 0
    max_rms = 0.0
    with open(path, "rb") as handle:
        while True:
            block = handle.read(BLOCK_BYTES)
            if not block:
                break
            samples = np.frombuffer(block, dtype="<i2")
            full_frames = len(samples) // FRAME_SAMPLES
            if full_frames:
                frames = samples[: full_frames * FRAME_SAMPLES].reshape(full_frames, FRAME_SAMPLES)
                rms = _frame_rms(frames)
                speech_frames += int(np.count_nonzero(rms >= SPEECH_RMS_THRESHOLD))
                block_max = float(rms.max())
                if block_max > max_rms:
                    max_rms = block_max
                total_frames += full_frames
            remainder = len(samples) - full_frames * FRAME_SAMPLES
            if remainder:
                tail_rms = float(_frame_rms(samples[-remainder:]))
                if tail_rms > max_rms:
                    max_rms = tail_rms
                if tail_rms >= SPEECH_RMS_THRESHOLD:
                    speech_frames += 1
                total_frames += 1
    return SpeechAnalysis(
        speech=speech_frames >= MIN_SPEECH_FRAMES,
        speech_frames=speech_frames,
        total_frames=total_frames,
        max_rms=max_rms,
    )
