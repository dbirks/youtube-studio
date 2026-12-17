"""A healthy but slow model must have time to write everything it is allowed to write."""

import pytest

from studio.director.config import build_model_settings


@pytest.mark.parametrize("max_tokens", [4096, 8192, 16384])
def test_timeout_covers_the_whole_answer_at_half_the_measured_speed(max_tokens):
    settings = build_model_settings(max_tokens=max_tokens, timeout_s=120.0)
    assert settings["timeout"] >= max_tokens / 18.0


def test_a_longer_explicit_timeout_is_kept():
    assert build_model_settings(max_tokens=100, timeout_s=500.0)["timeout"] == 500.0
