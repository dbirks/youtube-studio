"""Tests for the shared models.json inference fallback (studio.core.inference).

Uses a temporary HOME with a fake models.json and a fake URL
(http://inference.invalid/v1); the real endpoint URL and key are never read
into or printed by these tests.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from studio.core.inference import dev_fallback_base_url

FAKE_URL = "http://inference.invalid/v1"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # Never inherit the developer's real endpoint or key.
    monkeypatch.delenv("STUDIO_INFERENCE_BASE_URL", raising=False)
    monkeypatch.delenv("LLMC_API_KEY", raising=False)
    monkeypatch.delenv("STUDIO_INFERENCE_API_KEY", raising=False)


def _write_models_json(home: Path, data: dict) -> None:
    target = home / ".pi" / "agent"
    target.mkdir(parents=True)
    (target / "models.json").write_text(json.dumps(data), encoding="utf-8")


def test_reads_base_url_and_strips_trailing_slash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_models_json(tmp_path, {"providers": {"collective": {"baseUrl": FAKE_URL + "/"}}})
    assert dev_fallback_base_url() == FAKE_URL


def test_env_var_wins_over_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_models_json(tmp_path, {"providers": {"collective": {"baseUrl": FAKE_URL}}})
    monkeypatch.setenv("STUDIO_INFERENCE_BASE_URL", "http://elsewhere.invalid/v1")
    assert dev_fallback_base_url() is None


def test_missing_file_returns_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert dev_fallback_base_url() is None


def test_malformed_file_returns_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".pi").mkdir()
    (tmp_path / ".pi" / "agent").mkdir()
    (tmp_path / ".pi" / "agent" / "models.json").write_text("{not json", encoding="utf-8")
    assert dev_fallback_base_url() is None


def test_no_collective_key_returns_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_models_json(tmp_path, {"providers": {"other": {"baseUrl": FAKE_URL}}})
    assert dev_fallback_base_url() is None
