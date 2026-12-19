"""The final_frames check flags a large blown-out (near-pure white) region, naming its time.

Frames are generated with ffmpeg (the project has no image library): a dark background with
drawbox shapes, the same decoder path blown_out_region uses on extracted final frames.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from studio.production.creative.scene import (
    BLOWN_OUT_MAX_FRACTION,
    blown_out_frames,
    blown_out_region,
)

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")

BACKGROUND = "0x120a1f"


def make_frame(path: Path, *drawboxes: str) -> Path:
    chain = f"color=c={BACKGROUND}:s=1080x1920:d=0.04"
    for box in drawboxes:
        chain += f",drawbox={box}"
    proc = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            chain,
            "-frames:v",
            "1",
            "-y",
            str(path),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")[:300]
    return path


def test_large_white_blob_is_flagged(tmp_path: Path):
    # 504x800 block-aligned white blob: 19.4% of the frame, one connected region.
    frame = make_frame(tmp_path / "blob.png", "x=288:y=560:w=504:h=800:color=white:t=fill")
    region = blown_out_region(frame)
    assert region is not None
    assert region["fraction"] >= BLOWN_OUT_MAX_FRACTION
    assert 0.18 <= region["fraction"] <= 0.21


def test_caption_like_white_text_does_not_warn(tmp_path: Path):
    # Twelve pure-white text-like strokes: 7.4% of the frame in total, but no single
    # connected region reaches 2%. Caption text and labels must never trip the check.
    boxes = tuple(f"x=144:y={320 + i * 96}:w=800:h=16:color=white:t=fill" for i in range(12))
    frame = make_frame(tmp_path / "text.png", *boxes)
    assert blown_out_region(frame) is None


def test_palette_text_colour_blob_does_not_warn(tmp_path: Path):
    # The palette's brightest text (#ede7fb, lowest channel 231) is below the near-pure-white
    # threshold, so even a large blob of it is not blown out.
    frame = make_frame(tmp_path / "palette.png", "x=288:y=560:w=504:h=800:color=0xede7fb:t=fill")
    assert blown_out_region(frame) is None


def test_normal_palette_geometry_does_not_warn(tmp_path: Path):
    # A large lavender region (the kit's default slab colour) is not near-pure white.
    frame = make_frame(tmp_path / "lavender.png", "x=144:y=384:w=792:h=1152:color=0xc9b6ff:t=fill")
    assert blown_out_region(frame) is None


def test_blown_out_frames_names_the_time(tmp_path: Path):
    paths = []
    for index in range(10):
        name = tmp_path / f"mp4-frame-{index:02d}.png"
        if index >= 8:
            make_frame(name, "x=288:y=560:w=504:h=800:color=white:t=fill")
        else:
            make_frame(name)
        paths.append(name)
    regions = blown_out_frames(paths, 84000)
    assert [region["frame"] for region in regions] == [8, 9]
    # Frames are sampled at (index + 0.5) / count of the duration, like extract_mp4_frames.
    assert [region["time_ms"] for region in regions] == [71400, 79800]
    assert all(region["fraction"] > BLOWN_OUT_MAX_FRACTION for region in regions)


def test_blown_out_frames_skips_undecodable_files(tmp_path: Path):
    good = make_frame(tmp_path / "good.png", "x=288:y=560:w=504:h=800:color=white:t=fill")
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not a png")
    regions = blown_out_frames([broken, good], 10000)
    assert [region["frame"] for region in regions] == [1]
