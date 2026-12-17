"""Run time() once in its own process on a deterministic in-memory narration;
print a JSON summary. Used by the SIGKILL-restart test: the first run blocks
inside the joined-audio transcription (fake client hook) so the test can kill
it; the second run supplies word times directly and must reproduce the same
padded narration bytes and a valid result.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from builders import auto_words, build_narration  # noqa: E402
from fake_inference import FakeInference  # noqa: E402

from studio.production.media.script import parse_script  # noqa: E402
from studio.production.media.timing import time as time_stage  # noqa: E402
from studio.voice.glossary import Glossary  # noqa: E402


async def run(script_path: str, work_dir: str, config: dict) -> dict:
    script_text = await asyncio.to_thread(Path(script_path).read_text)
    script = parse_script(json.loads(script_text))
    work = Path(work_dir)
    narration = build_narration(script, work, Glossary([]))
    out_path = work / "narration-timed.wav"
    if config.get("auto_words"):
        result = await time_stage(
            script, narration, asr_words=auto_words(narration), out_path=out_path
        )
    else:
        fake = FakeInference()
        fake.default_verdict = config.get("default_verdict", {"text": ""})
        if config.get("block_file"):
            fake.block_file = Path(config["block_file"])
        if config.get("block_after_calls") is not None:
            fake.block_after_calls = int(config["block_after_calls"])
        if config.get("call_log"):
            fake.call_log = Path(config["call_log"])
        result = await time_stage(script, narration, client=fake, out_path=out_path)
    return {
        "duration_ms": result.duration_ms,
        "narration_path": str(result.narration_path),
        "word_count": len(result.words),
        "first_word_ms": result.words[0].start_ms if result.words else None,
        "last_word_end_ms": result.words[-1].end_ms if result.words else None,
        "cues": [
            {
                "start_ms": round(cue.start_s * 1000),
                "end_ms": round(cue.end_s * 1000),
                "text": cue.text,
            }
            for cue in result.cues
        ],
        "scenes": [
            {"id": scene.id, "start_ms": scene.start_ms, "end_ms": scene.end_ms}
            for scene in result.scenes
        ],
        "markers": result.markers,
        "caption_violations": result.caption_violations,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--script", required=True)
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--config", default=None)
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text()) if args.config else {}
    summary = asyncio.run(run(args.script, args.work_dir, config))
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
