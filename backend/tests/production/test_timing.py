"""time(): word times, caption cues, contiguous scene bounds changing in the
pause, marker times in ms (repeated phrases, numbers), the 300/900 ms padding,
and loudness normalized once before any timing is computed. Plus a
SIGKILL-restart test via a worker script."""

from __future__ import annotations

import json
import subprocess
import time as time_module
from pathlib import Path

import pytest

from studio.production.media.script import (
    Script,
    ScriptValidationError,
    parse_script,
    validate_script,
)
from studio.production.media.timing import (
    LEAD_SILENCE_MS,
    TRAIL_SILENCE_MS,
    time,
)
from studio.voice.captions import export_srt, export_vtt, validate_cues
from studio.voice.glossary import Glossary

from .builders import auto_words, build_narration, make_script_dict, write_script

BACKEND = Path(__file__).resolve().parent.parent.parent
WORKER = BACKEND / "tests" / "production" / "workers" / "worker_time.py"

# make_script_dict segments: s1 "The table is huge." (1.3 s),
# s2 "One lookup reads one row." (25 chars -> 1.65 s), s3 "It fits in
# memory." (1.3 s), pauses 0.3 s -> joined 4.85 s; padded: 0.3 + 4.85 + 0.9
# = 6.05 s. Loudness normalization runs before timing; observed not to change
# the file length, but keep a small tolerance.
PADDED_DURATION_MS = 6050
DURATION_TOLERANCE_MS = 120


async def timed(script_dict: dict, tmp_path: Path, **kwargs):
    script = parse_script(script_dict)
    narration = build_narration(script, tmp_path / "narr", Glossary([]))
    return (
        script,
        narration,
        await time(script, narration, asr_words=auto_words(narration), **kwargs),
    )


async def test_padding_words_cues_scenes_and_markers(tmp_path):
    data = make_script_dict(markers=[{"name": "m-row", "segment_id": "s2", "phrase": "one row"}])
    script, _narration, result = await timed(data, tmp_path)
    # Padding: 300 ms before the first word, 900 ms after the last
    # (loudness normalization runs before timing and may add a few ms).
    assert PADDED_DURATION_MS <= result.duration_ms <= PADDED_DURATION_MS + DURATION_TOLERANCE_MS
    assert LEAD_SILENCE_MS == 300 and TRAIL_SILENCE_MS == 900
    # Words: every written word of the script, in order, in ms.
    written = [word for segment in script.segments for word in segment.written.split()]
    assert len(result.words) == len(written)
    assert [word.surface for word in result.words] == written
    first = result.words[0]
    assert first.segment_id == "s1" and first.index == 0
    # The first word starts at the lead silence, snapped to the first onset.
    assert 290 <= first.start_ms <= 420
    # The last word ends 900 ms before the end (the trailing silence).
    last = result.words[-1]
    assert 850 <= result.duration_ms - last.end_ms <= 950
    # Cues: valid, inside the audio, and their text is the script's words.
    assert result.caption_violations == []
    assert validate_cues(result.cues, audio_duration_s=result.duration_ms / 1000) == []
    for cue in result.cues:
        assert 0 <= cue.start_s < cue.end_s <= result.duration_ms / 1000 + 1e-6
    cue_text = " ".join(cue.text for cue in result.cues)
    assert " ".join(written) == cue_text
    export_srt(result.cues)  # serialisable
    export_vtt(result.cues)
    # Scenes: contiguous, covering the whole video, changing in the pause.
    assert result.scenes[0].start_ms == 0
    assert result.scenes[-1].end_ms == result.duration_ms
    for earlier, later in zip(result.scenes, result.scenes[1:], strict=False):
        assert earlier.end_ms == later.start_ms
    # Scene b starts in the pause between s2 (ends 3.25 s) and s3 (starts
    # 3.55 s): the midpoint, 3.7 s.
    assert result.scenes[1].start_ms == 3700
    # Marker: the start of "one row" as spoken, in ms (s2 starts at 1.9 s;
    # "one" is its 4th of 5 words).
    assert result.markers["m-row"] == result.words[7].start_ms
    assert 2700 <= result.markers["m-row"] <= 3100


async def test_repeated_marker_phrase_uses_occurrence(tmp_path):
    data = make_script_dict(
        segments=[
            {"id": "s1", "written": "The table is huge.", "scene_id": "a"},
            {"id": "s2", "written": "The lookup reads the row.", "scene_id": "a"},
            {"id": "s3", "written": "It fits in memory.", "scene_id": "b"},
        ],
        markers=[
            {"name": "first-the", "segment_id": "s2", "phrase": "the", "occurrence": 1},
            {"name": "second-the", "segment_id": "s2", "phrase": "the", "occurrence": 2},
        ],
    )
    _script, _narration, result = await timed(data, tmp_path)
    first = result.markers["first-the"]
    second = result.markers["second-the"]
    assert second > first
    # Both land inside segment s2's speech window (starts at 1.9 s).
    assert 1900 <= first < second <= 3500


async def test_marker_phrase_with_a_number_matches(tmp_path):
    data = make_script_dict(
        segments=[
            {"id": "s1", "written": "The table is huge.", "scene_id": "a"},
            {"id": "s2", "written": "One lookup reads one row.", "scene_id": "a"},
            {"id": "s3", "written": "It reads 203 GB of data.", "scene_id": "b"},
        ],
        markers=[{"name": "m-size", "segment_id": "s3", "phrase": "203 GB"}],
    )
    _script, _narration, result = await timed(data, tmp_path)
    # "203" is the third word of s3 (It reads 203 GB ...), global index 11;
    # s3 starts at 3.8 s after padding.
    assert result.markers["m-size"] == result.words[11].start_ms
    assert 4200 <= result.markers["m-size"] <= 4700


async def test_loudness_normalized_once_before_timing(tmp_path):
    data = make_script_dict()
    script = parse_script(data)
    narration = build_narration(script, tmp_path / "narr", Glossary([]))
    timed_path = tmp_path / "narration-timed.wav"
    result = await time(script, narration, asr_words=auto_words(narration), out_path=timed_path)
    assert result.narration_path == timed_path
    assert timed_path.exists()
    # Normalization changed the audio (loudness moved) but not its duration,
    # and it happened before alignment: the word times still match the file.
    assert timed_path.read_bytes() != narration.joined_path.read_bytes()
    from studio.voice import audio

    padded = audio.decode_pcm(timed_path, result.sample_rate)
    assert len(padded) / result.sample_rate == pytest.approx(result.duration_ms / 1000, abs=0.01)


async def test_time_requires_words_source(tmp_path):
    script = parse_script(make_script_dict())
    narration = build_narration(script, tmp_path / "narr", Glossary([]))
    with pytest.raises(ValueError):
        await time(script, narration)


async def test_time_rejects_invalid_script(tmp_path):
    data = make_script_dict(markers=[{"name": "m", "segment_id": "s1", "phrase": "elephant"}])
    script = Script.model_validate(data)  # semantic validation happens in time()
    assert validate_script(script)  # the marker phrase is not in the segment
    narration = build_narration(script, tmp_path / "narr", Glossary([]))
    with pytest.raises(ScriptValidationError):
        await time(script, narration, asr_words=[])


async def test_unrepairable_short_cue_survives_as_a_violation(tmp_path):
    # A two-word sentence spoken too fast, with no pause after it and a
    # two-word sentence after that: no merge fits inside the sentence rules,
    # no silence to extend into, and the neighbour cannot lend a word. The
    # cue stays short as a reported violation instead of breaking the video.
    data = make_script_dict(
        segments=[
            {"id": "s1", "written": "The table is huge.", "scene_id": "a"},
            {"id": "s2", "written": "Go now.", "scene_id": "a", "pause_after_ms": 0},
            {"id": "s3", "written": "Stop here.", "scene_id": "b"},
        ],
    )
    script = parse_script(data)
    narration = build_narration(script, tmp_path / "narr", Glossary([]))
    result = await time(script, narration, asr_words=auto_words(narration))
    short = [v for v in result.caption_violations if "duration" in v]
    assert short, result.caption_violations
    assert "Go now." in " ".join(cue.text for cue in result.cues)


def test_caption_timing_warning_is_a_warn_check_never_a_failure():
    from studio.production.media.timing import caption_timing_warning

    clean = caption_timing_warning([])
    assert clean["code"] == "caption_timing"
    assert clean["status"] == "pass"
    warned = caption_timing_warning(
        ["cue 17: duration 0.56s < 0.8s", "cue 38: duration 0.48s < 0.8s"]
    )
    assert warned["code"] == "caption_timing"
    assert warned["status"] == "warn"
    assert "0.56s" in warned["detail"] and "0.48s" in warned["detail"]
    # The shape is the extra-check row shape step_checks appends.
    from studio.production.media.script import CheckRow

    CheckRow(**warned)


# --------------------------------------------------------------------------
# SIGKILL mid-function: the worker blocks inside the joined-audio
# transcription; the restart must reproduce the same padded audio.
# --------------------------------------------------------------------------


def run_time_worker(script_path: Path, work_dir: Path, config: dict | None) -> dict:
    cmd = [
        "uv",
        "run",
        "python",
        str(WORKER),
        "--script",
        str(script_path),
        "--work-dir",
        str(work_dir),
    ]
    if config is not None:
        config_path = work_dir.parent / "time-config.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        cmd += ["--config", str(config_path)]
    proc = subprocess.run(cmd, cwd=BACKEND, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_time_survives_sigkill_and_restarts_cleanly(tmp_path):
    script_path = write_script(make_script_dict(), tmp_path / "script.json")
    block_file = tmp_path / "block"
    block_file.write_text("")
    call_log = tmp_path / "calls.log"
    work_dir = tmp_path / "run1"
    blocked_config = {
        "block_file": str(block_file),
        "block_after_calls": 1,
        "call_log": str(call_log),
        "default_verdict": {"text": ""},
    }
    proc = subprocess.Popen(
        [
            "uv",
            "run",
            "python",
            str(WORKER),
            "--script",
            str(script_path),
            "--work-dir",
            str(work_dir),
            "--config",
            str(tmp_path / "blocked-config.json"),
        ],
        cwd=BACKEND,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    (tmp_path / "blocked-config.json").write_text(json.dumps(blocked_config), encoding="utf-8")
    deadline = time_module.time() + 60
    while time_module.time() < deadline:
        if call_log.exists() and call_log.read_text().strip():
            break
        if proc.poll() is not None:
            pytest.fail(f"worker exited early: {proc.stderr.read()}")
        time_module.sleep(0.1)
    else:
        proc.kill()
        pytest.fail("worker never reached the transcription call")
    proc.kill()
    proc.wait(timeout=30)
    # Killed mid-function: the padded WAV was written before the transcription,
    # and no partial temporary files are left behind.
    assert (work_dir / "narration-timed.wav").exists()
    assert not list(work_dir.glob(".tmp-*"))
    assert not list(work_dir.glob("*.tmp"))
    blocked_bytes = (work_dir / "narration-timed.wav").read_bytes()

    # Restart with explicit word times: same padded audio, valid result.
    restarted = run_time_worker(script_path, work_dir, {"auto_words": True})
    assert (
        PADDED_DURATION_MS <= restarted["duration_ms"] <= PADDED_DURATION_MS + DURATION_TOLERANCE_MS
    )
    assert (work_dir / "narration-timed.wav").read_bytes() == blocked_bytes
    # A clean run in a fresh directory produces the same audio and timings.
    clean = run_time_worker(script_path, tmp_path / "run2", {"auto_words": True})
    summary_keys = [key for key in restarted if key != "narration_path"]
    assert {key: clean[key] for key in summary_keys} == {
        key: restarted[key] for key in summary_keys
    }
    assert (tmp_path / "run2" / "narration-timed.wav").read_bytes() == blocked_bytes
