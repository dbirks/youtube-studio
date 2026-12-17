"""Speech-level analysis tests: correctness on small inputs and numpy speed."""

import time
from pathlib import Path

import numpy as np

from studio.capture.speech import FRAME_SAMPLES, SPEECH_RMS_THRESHOLD, analyze_pcm_file


def test_analyze_20_minutes_of_48khz_pcm_under_3s(tmp_path: Path):
    samples = 20 * 60 * 48000
    data = np.full(samples, 1000, dtype="<i2")
    path = tmp_path / "20min.pcm"
    data.tofile(path)

    started = time.perf_counter()
    analysis = analyze_pcm_file(path)
    elapsed = time.perf_counter() - started

    assert elapsed < 3.0, f"20-minute analysis took {elapsed:.2f}s"
    assert analysis.total_frames == samples // FRAME_SAMPLES
    assert analysis.speech_frames == analysis.total_frames
    assert analysis.speech is True
    assert 999.0 <= analysis.max_rms <= 1001.0


def test_small_pcm_speech_threshold_and_tail(tmp_path: Path):
    samples = np.zeros(FRAME_SAMPLES * 12 + 100, dtype="<i2")
    # Silence at 1.0 kHz amplitude (RMS ~1000) for 12 frames, then silence.
    amplitude = int(SPEECH_RMS_THRESHOLD) + 100
    samples[: FRAME_SAMPLES * 12] = amplitude
    path = tmp_path / "small.pcm"
    samples.tofile(path)

    analysis = analyze_pcm_file(path)
    assert analysis.total_frames == 13  # 12 full frames + one trailing partial frame
    assert analysis.speech_frames == 12
    assert analysis.speech is True
    assert analysis.max_rms == float(amplitude)


def test_small_pcm_silence(tmp_path: Path):
    samples = np.zeros(FRAME_SAMPLES * 10, dtype="<i2")
    path = tmp_path / "silence.pcm"
    samples.tofile(path)

    analysis = analyze_pcm_file(path)
    assert analysis.total_frames == 10
    assert analysis.speech_frames == 0
    assert analysis.speech is False
    assert analysis.max_rms == 0.0
