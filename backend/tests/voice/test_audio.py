"""Energy onset heuristics: segment start estimates and local word onsets."""

import numpy as np

from studio.voice.audio import energy_start_estimate, local_onset_estimate

RATE = 24000


def _speech_burst(start_s: float, duration_s: float, total_s: float, amplitude: int = 8000):
    pcm = np.zeros(int(total_s * RATE), dtype="<i2")
    first = int(start_s * RATE)
    last = min(len(pcm), int((start_s + duration_s) * RATE))
    t = np.arange(last - first) / RATE
    pcm[first:last] = (np.sin(2 * np.pi * 220 * t) * amplitude).astype("<i2")
    return pcm


def test_energy_start_estimate_finds_burst_start():
    pcm = _speech_burst(1.0, 2.0, 5.0)
    est = energy_start_estimate(pcm, RATE, 0.9, window_s=0.8)
    assert est is not None
    assert 0.98 <= est <= 1.06


def test_energy_start_estimate_finds_soft_start():
    # A quiet first word (low amplitude) after silence: the global-threshold
    # edge detector can miss it, the local one must not.
    pcm = _speech_burst(0.5, 1.0, 4.0, amplitude=3000)
    pcm2 = _speech_burst(2.0, 1.0, 4.0, amplitude=12000)  # loud later word sets the peak
    for i in range(int(2.0 * RATE), min(len(pcm), len(pcm2))):
        pcm[i] = pcm2[i]
    est = energy_start_estimate(pcm, RATE, 0.4, window_s=0.8)
    assert est is not None
    assert 0.48 <= est <= 0.56


def test_energy_start_estimate_window_miss_returns_none():
    pcm = _speech_burst(3.0, 1.0, 5.0)
    assert energy_start_estimate(pcm, RATE, 0.0, window_s=0.5) is None


def test_local_onset_estimate_finds_rising_edge():
    # Quiet gap, then a loud word at 2.0s.
    pcm = _speech_burst(0.0, 1.5, 4.0)
    pcm2 = _speech_burst(2.0, 1.5, 4.0)
    for i in range(int(2.0 * RATE), min(len(pcm), len(pcm2))):
        pcm[i] = pcm2[i]
    est = local_onset_estimate(pcm, RATE, 2.0, window_s=0.45)
    assert est is not None
    assert 1.96 <= est <= 2.06


def test_local_onset_estimate_no_edge_returns_none():
    # Continuous loud speech: no quiet frame before the target, so no local
    # edge to report.
    pcm = _speech_burst(0.0, 4.0, 4.0)
    assert local_onset_estimate(pcm, RATE, 2.0, window_s=0.2) is None
