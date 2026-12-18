"""check(): the nine Revision checks on a real (small) MP4 - format, duration
within 50 ms, words from the MP4's audio, caption timing and text equality,
loudness, layout problems, claims and synthetic-voice disclosure."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from studio.production.media.checks import (
    FinalInput,
    check,
)
from studio.production.media.ffmedia import run_ffmpeg
from studio.production.media.loudness import measure_loudness, normalize_loudness
from studio.production.media.render import RenderResult
from studio.production.media.script import (
    ClaimInfo,
    CueRow,
    Script,
    VoiceInfo,
)
from studio.voice.glossary import Glossary

from .fake_inference import FakeInference, tone_pcm, wav_bytes

SCRIPT_DATA = {
    "language": "en",
    "segments": [
        {"id": "s1", "written": "The table is huge.", "scene_id": "a"},
        {"id": "s2", "written": "One lookup does not read a row.", "scene_id": "a"},
    ],
    "scenes": [{"id": "a", "title": "Table"}],
    "markers": [],
}
EXPECTED_SPOKEN = "The table is huge. One lookup does not read a row."
WRONG_HEARD = "The table is huge. One lookup does read a row."  # dropped "not"

GOOD_CUES = [
    CueRow(start_ms=0, end_ms=1000, text="The table is huge."),
    CueRow(start_ms=1000, end_ms=2000, text="One lookup does not read a row."),
]


def make_final(tmp_path: Path, media: dict, **overrides) -> FinalInput:
    data = {
        "video_path": media["final"],
        "narration_path": media["narration"],
        "render_result": RenderResult(state="done"),
        "script": Script.model_validate(SCRIPT_DATA),
        "cues": list(GOOD_CUES),
        "claims": [ClaimInfo(id="c1", status="sourced")],
        "voice": VoiceInfo(),
    }
    data.update(overrides)
    return FinalInput.model_validate(data)


@pytest.fixture(scope="module")
def media(tmp_path_factory) -> dict:
    """A real 2 s 1080x1920 MP4 with normalized narration, plus a quiet one."""
    directory = tmp_path_factory.mktemp("checks-media")
    narration = directory / "narration.wav"
    narration.write_bytes(wav_bytes(tone_pcm(2.0, amplitude=8000.0)))
    asyncio.run(normalize_loudness(narration))

    def encode(audio: Path, video: Path) -> Path:
        asyncio.run(
            run_ffmpeg(
                [
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=1080x1920:rate=30:duration=2.0",
                    "-i",
                    str(audio),
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-shortest",
                    "-r",
                    "30",
                    str(video),
                ]
            )
        )
        return video

    final = encode(narration, directory / "final.mp4")
    quiet_audio = directory / "narration-quiet.wav"
    quiet_audio.write_bytes(wav_bytes(tone_pcm(2.0, amplitude=300.0)))
    quiet_final = encode(quiet_audio, directory / "final-quiet.mp4")
    wrong_length_audio = directory / "narration-3s.wav"
    wrong_length_audio.write_bytes(wav_bytes(tone_pcm(3.0, amplitude=8000.0)))
    return {
        "final": final,
        "narration": narration,
        "quiet_final": quiet_final,
        "wrong_length_narration": wrong_length_audio,
    }


def items_by_code(items) -> dict:
    return {item.code: item for item in items}


async def test_all_checks_pass_on_a_good_render(tmp_path, media):
    fake = FakeInference()
    fake.default_verdict = {"text": EXPECTED_SPOKEN}
    items = await check(make_final(tmp_path, media), client=fake, glossary=Glossary([]))
    by_code = items_by_code(items)
    assert [item.code for item in items] == [
        "format",
        "duration",
        "words",
        "captions",
        "caption_text",
        "loudness",
        "layout",
        "claims",
        "disclosure",
    ]
    assert by_code["format"].status == "pass", by_code["format"].detail
    assert by_code["duration"].status == "pass", by_code["duration"].detail
    assert by_code["words"].status == "pass", by_code["words"].detail
    assert by_code["captions"].status == "pass", by_code["captions"].detail
    assert by_code["caption_text"].status == "pass"
    assert by_code["loudness"].status == "pass", by_code["loudness"].detail
    assert by_code["layout"].status == "pass"
    assert by_code["claims"].status == "pass"
    assert by_code["disclosure"].status == "pass"


async def test_format_check_fails_on_wrong_resolution(tmp_path, media):
    wrong = tmp_path / "wrong-res.mp4"
    await run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=30:duration=1.0",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=1.0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(wrong),
        ]
    )
    final = make_final(tmp_path, media, video_path=wrong)
    items = items_by_code(await check(final, client=FakeInference(), glossary=Glossary([])))
    assert items["format"].status == "fail"
    assert "640x360" in items["format"].detail


async def test_duration_check_uses_the_50ms_limit(tmp_path, media):
    fake = FakeInference()
    fake.default_verdict = {"text": EXPECTED_SPOKEN}
    final = make_final(tmp_path, media, narration_path=media["wrong_length_narration"])
    items = items_by_code(await check(final, client=fake, glossary=Glossary([])))
    assert items["duration"].status == "fail"
    assert "limit 50 ms" in items["duration"].detail


async def test_words_check_reads_the_mp4_audio_and_catches_a_dropped_not(tmp_path, media):
    fake = FakeInference()
    fake.default_verdict = {"text": WRONG_HEARD}
    final = make_final(tmp_path, media)
    items = items_by_code(await check(final, client=fake, glossary=Glossary([])))
    assert items["words"].status == "fail"  # fatal: dropped "not"
    assert "not" in items["words"].detail
    # The words come from the MP4's audio: the fake is only asked once, and
    # about the extracted 16 kHz mono file.
    assert len(fake.transcription_calls) == 1


async def test_caption_timing_check(tmp_path, media):
    fake = FakeInference()
    fake.default_verdict = {"text": EXPECTED_SPOKEN}
    # A cue ending past the audio end.
    late = [
        CueRow(start_ms=0, end_ms=1000, text="The table is huge."),
        CueRow(start_ms=1000, end_ms=5000, text="One lookup does not read a row."),
    ]
    final = make_final(tmp_path, media, cues=late)
    items = items_by_code(await check(final, client=fake, glossary=Glossary([])))
    assert items["captions"].status == "fail"
    assert "past audio end" in items["captions"].detail
    # Overlapping cues.
    overlap = [
        CueRow(start_ms=0, end_ms=1200, text="The table is huge."),
        CueRow(start_ms=1000, end_ms=2000, text="One lookup does not read a row."),
    ]
    final = make_final(tmp_path, media, cues=overlap)
    items = items_by_code(await check(final, client=fake, glossary=Glossary([])))
    assert items["captions"].status == "fail"
    assert "overlaps" in items["captions"].detail
    # A caption shown too briefly is style: a warning, the video stays.
    brief = [
        CueRow(start_ms=0, end_ms=400, text="The table is huge."),
        CueRow(start_ms=400, end_ms=2000, text="One lookup does not read a row."),
    ]
    final = make_final(tmp_path, media, cues=brief)
    items = items_by_code(await check(final, client=fake, glossary=Glossary([])))
    assert items["captions"].status == "warn", items["captions"].detail
    assert "duration" in items["captions"].detail


async def test_caption_text_equality_check(tmp_path, media):
    fake = FakeInference()
    fake.default_verdict = {"text": EXPECTED_SPOKEN}
    wrong_text = [
        CueRow(start_ms=0, end_ms=1000, text="The table is huge."),
        CueRow(start_ms=1000, end_ms=2000, text="One lookup does read a row."),
    ]
    final = make_final(tmp_path, media, cues=wrong_text)
    items = items_by_code(await check(final, client=fake, glossary=Glossary([])))
    assert items["caption_text"].status == "fail"
    assert "differs from the script" in items["caption_text"].detail
    # One failure never hides another: layout still reports its own status.
    assert items["layout"].status == "pass"


async def test_loudness_check(tmp_path, media):
    fake = FakeInference()
    fake.default_verdict = {"text": EXPECTED_SPOKEN}
    # The normalized render passes near -16 LUFS with TP <= -1.
    facts = await measure_loudness(media["final"])
    assert facts.integrated_lufs is not None
    assert abs(facts.integrated_lufs + 16.0) <= 2.5, facts
    items = items_by_code(
        await check(make_final(tmp_path, media), client=fake, glossary=Glossary([]))
    )
    assert items["loudness"].status == "pass", items["loudness"].detail
    # A near-silent render fails.
    quiet = make_final(tmp_path, media, video_path=media["quiet_final"])
    items = items_by_code(await check(quiet, client=fake, glossary=Glossary([])))
    assert items["loudness"].status == "fail", items["loudness"].detail


async def test_layout_claims_and_disclosure_checks(tmp_path, media):
    fake = FakeInference()
    fake.default_verdict = {"text": EXPECTED_SPOKEN}
    render_result = RenderResult(
        state="done",
        layout_problems=[
            {"frame": 5, "code": "text_overlaps_caption", "message": "title over captions"}
        ],
    )
    final = make_final(tmp_path, media, render_result=render_result)
    items = items_by_code(await check(final, client=fake, glossary=Glossary([])))
    assert items["layout"].status == "fail"
    assert "text_overlaps_caption" in items["layout"].detail

    assumed = make_final(
        tmp_path,
        media,
        claims=[ClaimInfo(id="c1", status="sourced"), ClaimInfo(id="c2", status="assumed")],
    )
    items = items_by_code(await check(assumed, client=fake, glossary=Glossary([])))
    assert items["claims"].status == "warn"

    undisclosed = make_final(tmp_path, media, voice=VoiceInfo(model="", voice=""))
    all_items = await check(undisclosed, client=fake, glossary=Glossary([]))
    items = items_by_code(all_items)
    assert items["disclosure"].status == "fail"
    assert all(item.to_row().status in ("pass", "warn", "fail") for item in all_items)
