"""Run narrate() once in its own process; print a JSON summary.

Used by the SIGKILL-restart and two-worker tests: every run is a fresh
process with a fresh FakeInference built from a JSON config, so two runs are
comparable byte-for-byte and a killed run can be restarted.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fake_inference import FakeInference  # noqa: E402

from studio.production.media.narration import narrate  # noqa: E402
from studio.production.media.script import parse_script  # noqa: E402
from studio.voice.glossary import Glossary  # noqa: E402


def build_fake(config: dict) -> FakeInference:
    fake = FakeInference()
    fake.default_verdict = config.get("default_verdict", {"text": ""})
    for item in config.get("verdicts", []):
        fake.set_verdict(item["text"], item.get("call", 0), item["heard"], item.get("words"))
    for item in config.get("verdicts_by_duration", []):
        fake.verdicts_by_duration[float(item["duration"])] = item["verdict"]
    if config.get("block_file"):
        fake.block_file = Path(config["block_file"])
    if config.get("block_after_calls") is not None:
        fake.block_after_calls = int(config["block_after_calls"])
    if config.get("call_log"):
        fake.call_log = Path(config["call_log"])
    return fake


def build_glossary(config: dict) -> Glossary:
    if config.get("empty_glossary", True):
        return Glossary([])
    from studio.voice.glossary import load_default_glossary

    return load_default_glossary()


def _list_names(out_dir: str) -> list[str]:
    return sorted(path.name for path in Path(out_dir).iterdir())


async def run(script_path: str, out_dir: str, fake_config: str | None) -> dict:
    script_text = await asyncio.to_thread(Path(script_path).read_text)
    script = parse_script(json.loads(script_text))
    config: dict = {}
    if fake_config:
        config = json.loads(await asyncio.to_thread(Path(fake_config).read_text))
    fake = build_fake(config)
    result = await narrate(
        script, fake, glossary=build_glossary(config), out_dir=out_dir, max_retakes=3
    )
    summary = {
        "status": result.status,
        "failed_segment_ids": result.failed_segment_ids,
        "duration_s": round(result.duration_s, 4),
        "segments": [
            {
                "id": segment.id,
                "status": segment.check.status,
                "heard": segment.check.heard,
                "differences": [diff.describe() for diff in segment.check.differences],
                "failures": segment.check.failures,
                "attempts": [
                    {
                        "index": attempt.index,
                        "ok": attempt.ok,
                        "kept": attempt.kept,
                        "heard": attempt.heard,
                        "differences": attempt.differences,
                    }
                    for attempt in segment.check.attempts
                ],
                "start_ms": round(segment.start_s * 1000),
                "end_ms": round(segment.end_s * 1000),
            }
            for segment in result.segments
        ],
        "files": await asyncio.to_thread(_list_names, out_dir),
        "speech_calls": len(fake.speech_calls),
    }
    return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--script", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--fake-config", default=None)
    args = parser.parse_args()
    summary = asyncio.run(run(args.script, args.out, args.fake_config))
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
