"""narrate(): word check per segment, second opinion on every difference,
retakes (<= 3 attempts), failed checks reported with the words heard, and
process-level restart/two-worker behaviour via worker scripts."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from studio.production.media.narration import (
    MAX_RETAKE_ATTEMPTS,
    narrate,
    renarrate_reworded,
)
from studio.production.media.script import parse_script
from studio.voice.glossary import Glossary

from .builders import make_script_dict, segment_duration_s, write_script
from .fake_inference import FakeInference, words_for

BACKEND = Path(__file__).resolve().parent.parent.parent
WORKER = BACKEND / "tests" / "production" / "workers" / "worker_narrate.py"

S1 = "The table is huge."
S2 = "One lookup does not read a row."
S2_WRONG = "One lookup does read a row."  # dropped "not" -> fatal
S3 = "It fits in memory."


def base_script(**overrides) -> dict:
    data = make_script_dict(**overrides)
    if "segments" not in overrides:
        data["segments"] = [
            {"id": "s1", "written": S1, "scene_id": "a"},
            {"id": "s2", "written": S2, "scene_id": "a"},
            {"id": "s3", "written": S3, "scene_id": "b"},
        ]
    return data


def correct_verdicts() -> list[dict]:
    return [
        {"text": S1, "call": 0, "heard": S1},
        {"text": S2, "call": 0, "heard": S2},
        {"text": S3, "call": 0, "heard": S3},
    ]


def make_fake(verdicts: list[dict] | None = None, **kwargs) -> FakeInference:
    fake = FakeInference()
    for item in verdicts or []:
        fake.set_verdict(item["text"], item.get("call", 0), item["heard"], item.get("words"))
    for key, value in kwargs.items():
        setattr(fake, key, value)
    return fake


async def test_all_segments_pass(tmp_path):
    script = parse_script(base_script())
    fake = make_fake(correct_verdicts())
    result = await narrate(script, fake, glossary=Glossary([]), out_dir=tmp_path)
    assert result.status == "pass"
    assert result.failed_segment_ids == []
    assert [segment.id for segment in result.segments] == ["s1", "s2", "s3"]
    # Durations: s1 1.3 s + pause + s2 1.95 s + pause + s3 1.3 s = 5.15 s.
    assert result.duration_s == pytest.approx(5.15, abs=0.02)
    assert (tmp_path / "narration.wav").exists()
    assert (tmp_path / "segment-s1.wav").exists()
    assert (tmp_path / "segment-s2.wav").exists()
    assert (tmp_path / "segment-s3.wav").exists()
    # Offsets are contiguous with the pauses.
    assert result.segments[0].start_s == pytest.approx(0.0, abs=0.01)
    assert result.segments[1].start_s == pytest.approx(1.6, abs=0.02)
    assert result.segments[2].start_s == pytest.approx(3.85, abs=0.02)


async def test_retake_succeeds(tmp_path):
    script = parse_script(base_script())
    fake = make_fake(
        [
            {"text": S1, "call": 0, "heard": S1},
            {"text": S2, "call": 0, "heard": S2_WRONG},
            {"text": S2, "call": 1, "heard": S2},
            {"text": S3, "call": 0, "heard": S3},
        ]
    )
    result = await narrate(script, fake, glossary=Glossary([]), out_dir=tmp_path)
    assert result.status == "pass"
    segment = result.segments[1]
    assert segment.check.ok
    assert len(segment.check.attempts) == 2
    assert segment.check.attempts[0].ok is False
    assert segment.check.attempts[1].kept is True
    # The retake was synthesized once (call 1), so the joined audio is 0.1 s longer.
    assert result.duration_s == pytest.approx(5.25, abs=0.02)


async def test_retake_fails_after_max_attempts(tmp_path):
    script = parse_script(base_script())
    wrong_words = words_for(S2_WRONG, segment_duration_s(S2))
    verdicts = [{"text": S1, "call": 0, "heard": S1}, {"text": S3, "call": 0, "heard": S3}]
    for call in range(MAX_RETAKE_ATTEMPTS + 1):
        verdicts.append({"text": S2, "call": call, "heard": S2_WRONG, "words": wrong_words})
    fake = make_fake(verdicts)
    result = await narrate(script, fake, glossary=Glossary([]), out_dir=tmp_path)
    assert result.status == "fail"
    assert result.failed_segment_ids == ["s2"]
    segment = result.segments[1]
    assert not segment.check.ok
    assert len(segment.check.attempts) == MAX_RETAKE_ATTEMPTS + 1
    assert segment.check.heard == S2_WRONG
    assert any(S2_WRONG in failure for failure in segment.check.failures)
    assert any("retake attempt" in failure for failure in segment.check.failures)
    # The words actually heard are reported with the failure.
    assert S2_WRONG in " ".join(segment.check.failures)


async def test_dropped_not_is_fatal_and_never_hidden(tmp_path):
    script = parse_script(base_script())
    wrong_words = words_for(S2_WRONG, segment_duration_s(S2))
    verdicts = [
        {"text": S1, "call": 0, "heard": S1},
        {"text": S2, "call": 0, "heard": S2_WRONG, "words": wrong_words},
        {"text": S3, "call": 0, "heard": S3},
    ]
    fake = make_fake(verdicts)
    result = await narrate(script, fake, glossary=Glossary([]), out_dir=tmp_path)
    segment = result.segments[1]
    omitted = [d for d in segment.check.differences if d.kind == "omitted"]
    assert any(d.expected_canonical == "not" for d in omitted)
    assert segment.check.second_opinion is not None
    assert segment.check.second_opinion.status == "fail"
    assert segment.check.status == "fail"
    assert not segment.check.ok


async def test_nonfatal_mishearing_warns_without_retake(tmp_path):
    script = parse_script(
        base_script(
            segments=[
                {"id": "s1", "written": S1, "scene_id": "a"},
                {"id": "s2", "written": "One lookup reads a row.", "scene_id": "a"},
                {"id": "s3", "written": S3, "scene_id": "b"},
            ]
        )
    )
    heard = "One lookup read a row."  # substituted, non-fatal
    verdicts = [
        {"text": S1, "call": 0, "heard": S1},
        {
            "text": "One lookup reads a row.",
            "call": 0,
            "heard": heard,
            "words": words_for(heard, segment_duration_s("One lookup reads a row.")),
        },
        {"text": S3, "call": 0, "heard": S3},
    ]
    fake = make_fake(verdicts)  # regions fall back to the empty default verdict
    result = await narrate(script, fake, glossary=Glossary([]), out_dir=tmp_path)
    segment = result.segments[1]
    assert segment.check.status == "warn"
    assert segment.check.failures == []  # a warning is not a failure
    assert segment.check.attempts == []  # no retake was made
    s2_speech = [call for call in fake.speech_calls if call["text"].startswith("One lookup")]
    assert len(s2_speech) == 1


async def test_second_opinion_rescues_a_nonfatal_difference(tmp_path):
    script = parse_script(
        base_script(
            segments=[
                {"id": "s1", "written": S1, "scene_id": "a"},
                {"id": "s2", "written": "One lookup reads a row.", "scene_id": "a"},
                {"id": "s3", "written": S3, "scene_id": "b"},
            ]
        )
    )
    spoken = "One lookup reads a row."
    heard = "One lookup read a row."
    fake = make_fake(
        [
            {"text": S1, "call": 0, "heard": S1},
            {
                "text": spoken,
                "call": 0,
                "heard": heard,
                "words": words_for(heard, segment_duration_s(spoken)),
            },
            {"text": S3, "call": 0, "heard": S3},
        ]
    )
    # The region clip covers the whole segment (1.5 s at 16 kHz): the second
    # recogniser hears the expected words and rules the difference out.
    fake.verdicts_by_duration[round(segment_duration_s(spoken), 2)] = {"text": spoken}
    result = await narrate(script, fake, glossary=Glossary([]), out_dir=tmp_path)
    segment = result.segments[1]
    assert segment.check.status == "warn"
    assert segment.check.second_opinion is not None
    assert segment.check.second_opinion.status == "warn"
    assert any(
        resolved.diff.kind == "substituted" and resolved.status == "recogniser"
        for resolved in segment.check.second_opinion.differences
    )
    s2_speech = [call for call in fake.speech_calls if call["text"].startswith("One lookup")]
    assert len(s2_speech) == 1  # no retake needed


# --------------------------------------------------------------------------
# Process-level tests: SIGKILL restart and two workers at once.
# --------------------------------------------------------------------------


def run_worker(script_path: Path, out_dir: Path, config: dict | None, timeout: float = 120) -> dict:
    cmd = [
        "uv",
        "run",
        "python",
        str(WORKER),
        "--script",
        str(script_path),
        "--out",
        str(out_dir),
    ]
    if config is not None:
        config_path = out_dir.parent / "fake-config.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        cmd += ["--fake-config", str(config_path)]
    proc = subprocess.run(cmd, cwd=BACKEND, capture_output=True, text=True, timeout=timeout)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_narrate_survives_sigkill_and_restarts_cleanly(tmp_path):
    script_path = write_script(base_script(), tmp_path / "script.json")
    block_file = tmp_path / "block"
    block_file.write_text("")
    call_log = tmp_path / "calls.log"
    out_dir = tmp_path / "run1"
    config = {
        "verdicts": [
            {"text": S1, "call": 0, "heard": S1},
            {
                "text": S2,
                "call": 0,
                "heard": S2_WRONG,
                "words": words_for(S2_WRONG, segment_duration_s(S2)),
            },
        ],
        "default_verdict": {"text": ""},
        "block_file": str(block_file),
        "block_after_calls": 2,
        "call_log": str(call_log),
    }
    cmd = [
        "uv",
        "run",
        "python",
        str(WORKER),
        "--script",
        str(script_path),
        "--out",
        str(out_dir),
        "--fake-config",
        str(tmp_path / "run1-config.json"),
    ]
    (tmp_path / "run1-config.json").write_text(json.dumps(config), encoding="utf-8")
    proc = subprocess.Popen(
        cmd, cwd=BACKEND, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        if call_log.exists() and len(call_log.read_text().splitlines()) >= 2:
            break
        if proc.poll() is not None:
            pytest.fail(f"worker exited early: {proc.stderr.read()}")
        time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail("worker never reached the blocked transcription call")
    proc.kill()
    proc.wait(timeout=30)
    # Killed mid-function: segment audio exists, the joined narration does not,
    # and no partial temporary files are left behind.
    assert (out_dir / "segment-s1.wav").exists()
    assert (out_dir / "segment-s2.wav").exists()
    assert (out_dir / "segment-s3.wav").exists()
    assert not (out_dir / "narration.wav").exists()
    assert not list(out_dir.glob(".tmp-*"))
    assert not list(out_dir.glob("*.tmp"))

    # Restart with the retake succeeding: the run completes and produces the
    # same files a clean run produces, byte for byte.
    restart_config = {
        "verdicts": [
            {"text": S1, "call": 0, "heard": S1},
            {"text": S2, "call": 0, "heard": S2_WRONG},
            {"text": S2, "call": 1, "heard": S2},
            {"text": S3, "call": 0, "heard": S3},
        ],
        "default_verdict": {"text": ""},
    }
    restarted = run_worker(script_path, tmp_path / "run1", restart_config)
    assert restarted["status"] == "pass"
    assert restarted["segments"][1]["attempts"] and len(restarted["segments"][1]["attempts"]) == 2
    clean = run_worker(script_path, tmp_path / "run2", restart_config)
    for name in restarted["files"]:
        left = (tmp_path / "run1" / name).read_bytes()
        right = (tmp_path / "run2" / name).read_bytes()
        assert left == right, f"{name} differs between restarted and clean runs"
    assert clean["duration_s"] == restarted["duration_s"]


def test_two_workers_at_once_produce_identical_output(tmp_path):
    script_path = write_script(base_script(), tmp_path / "script.json")
    config = {"verdicts": correct_verdicts(), "default_verdict": {"text": ""}}
    shared = tmp_path / "shared"
    shared.mkdir()
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    cmd = [
        "uv",
        "run",
        "python",
        str(WORKER),
        "--script",
        str(script_path),
        "--out",
        str(shared),
        "--fake-config",
        str(config_path),
    ]
    procs = [
        subprocess.Popen(
            cmd, cwd=BACKEND, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        for _ in range(2)
    ]
    for proc in procs:
        stdout, stderr = proc.communicate(timeout=120)
        assert proc.returncode == 0, stderr
        summary = json.loads(stdout)
        assert summary["status"] == "pass"
    assert not list(shared.glob(".tmp-*"))
    # A third, independent run produces byte-identical files.
    reference = tmp_path / "reference"
    run_worker(script_path, reference, config)
    for path in sorted(shared.iterdir()):
        if path.name == "fake-config.json":
            continue
        other = reference / path.name
        assert other.exists(), f"{path.name} missing from the reference run"
        assert path.read_bytes() == other.read_bytes(), f"{path.name} differs"


def test_each_retake_is_said_differently_with_the_same_words():
    """The voice gives the same sound for the same text: a retake must change speed or pauses."""
    from studio.production.media.narration import _retake_delivery
    from studio.voice.textnorm import canonical_text
    from studio.voice.tts import VoiceProfile

    spoken = "Doesn't En-gram's second layer earn its cost?"
    profile = VoiceProfile(model="kokoro-82m", voice="af_heart")
    takes = [_retake_delivery(spoken, profile, index) for index in (1, 2, 3)]
    assert len({(text, take.speed) for text, take in takes}) == 3
    assert takes[1][0] == "Doesn't, En-gram's second layer earn its cost?"
    for text, _take in takes:
        assert canonical_text(text) == canonical_text(spoken)


async def _first_narration_failing_on_s2(tmp_path):
    """The narration whose s2 fails after every retake (the reword trigger)."""
    script = parse_script(base_script())
    wrong_words = words_for(S2_WRONG, segment_duration_s(S2))
    verdicts = [
        {"text": S1, "call": 0, "heard": S1},
        {"text": S3, "call": 0, "heard": S3},
    ]
    for call in range(MAX_RETAKE_ATTEMPTS + 1):
        verdicts.append({"text": S2, "call": call, "heard": S2_WRONG, "words": wrong_words})
    fake = make_fake(verdicts)
    first = await narrate(script, fake, glossary=Glossary([]), out_dir=tmp_path / "first")
    assert first.status == "fail"
    assert first.failed_segment_ids == ["s2"]
    return script, first


REWORDED_S2 = "One lookup reads no row at all."


def _reworded_script():
    data = base_script()
    data["segments"][1]["written"] = REWORDED_S2
    return parse_script(data)


async def test_renarrate_reworded_keeps_other_takes_and_revoices_the_changed_segment(tmp_path):
    _script, first = await _first_narration_failing_on_s2(tmp_path)
    fake = make_fake([{"text": REWORDED_S2, "call": 0, "heard": REWORDED_S2}])
    result = await renarrate_reworded(
        _reworded_script(), first, fake, glossary=Glossary([]), out_dir=tmp_path / "second"
    )
    assert result.status == "pass"
    assert result.failed_segment_ids == []
    # Only the changed sentence was synthesized: one speech call, none for s1/s3.
    assert [call["text"] for call in fake.speech_calls] == [REWORDED_S2]
    # The unchanged segments keep their exact previous audio files.
    assert result.segments[0].wav_path == first.segments[0].wav_path
    assert result.segments[2].wav_path == first.segments[2].wav_path
    assert result.segments[0].check.status == "pass"
    # The changed segment carries the new written text and a fresh wav.
    assert result.segments[1].written == REWORDED_S2
    assert result.segments[1].wav_path != first.segments[1].wav_path
    assert result.segments[1].check.ok


async def test_renarrate_reworded_keeps_a_failure_that_was_not_reworded(tmp_path):
    script, first = await _first_narration_failing_on_s2(tmp_path)
    fake = make_fake([])
    result = await renarrate_reworded(
        script, first, fake, glossary=Glossary([]), out_dir=tmp_path / "second"
    )
    # Nothing changed: the failure stays and no speech request is made.
    assert result.status == "fail"
    assert result.failed_segment_ids == ["s2"]
    assert result.segments[1].written == S2
    assert fake.speech_calls == []


async def test_renarrate_reworded_reports_a_reworded_segment_that_still_fails(tmp_path):
    _script, first = await _first_narration_failing_on_s2(tmp_path)
    wrong_words = words_for(S2_WRONG, segment_duration_s(REWORDED_S2))
    verdicts = []
    for call in range(MAX_RETAKE_ATTEMPTS + 1):
        verdicts.append(
            {"text": REWORDED_S2, "call": call, "heard": S2_WRONG, "words": wrong_words}
        )
    fake = make_fake(verdicts)
    result = await renarrate_reworded(
        _reworded_script(), first, fake, glossary=Glossary([]), out_dir=tmp_path / "second"
    )
    assert result.status == "fail"
    assert result.failed_segment_ids == ["s2"]
    segment = result.segments[1]
    assert segment.written == REWORDED_S2
    assert len(segment.check.attempts) == MAX_RETAKE_ATTEMPTS + 1
