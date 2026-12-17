"""Manual live scene-code comparison using round-1 timing, with real preview compile."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

from tests.production_creative.live_seed import (
    parse_report_inputs,
    spawn_live_renderer,
    stop_live_proc,
)

from studio.config import Settings
from studio.director.config import load_runtime_config
from studio.production.creative.scene import build_render_job, scene_context_prompt
from studio.production.creative.scene_agents import run_scene_initial
from studio.production.creative.schemas import ScreenScript
from studio.production.media.render import render

OUT = Path(__file__).resolve().parents[2] / "out" / "production_creative" / "live"


async def main() -> None:
    cfg, _ = load_runtime_config(Settings())
    work = list((OUT / "round-1" / "work").glob("*/checkpoints"))
    if not work:
        raise SystemExit("round-1 timing checkpoints missing")
    timing = json.loads((work[0] / "timing.json").read_text())
    screen = ScreenScript.model_validate(
        json.loads((work[0] / "script.json").read_text())["screen"]
    )
    inp = parse_report_inputs()
    context = scene_context_prompt(
        timing=timing,
        screen=screen,
        treatment=inp["treatments"][0],
        mental_object=inp["mental_object"],
        title="N-gram and per-layer embeddings explainer",
    )
    results: dict = {}
    spool = OUT / "scene-compare-spool"
    renderer = spawn_live_renderer(spool, OUT / "scene-compare-renderer.log")
    try:
        for model in ("qwen4-35b-a3b", "deepseek-v4-1-flash"):
            os.environ["STUDIO_CREATIVE_SCENE_MODEL"] = model
            os.environ["STUDIO_CREATIVE_SCENE_EFFORT"] = "none"
            os.environ["STUDIO_CREATIVE_SCENE_MAX_TOKENS"] = "16000"
            started = time.monotonic()
            code, usage = await run_scene_initial(context, cfg)
            gen_s = round(time.monotonic() - started, 1)
            (OUT / f"scene-{model}.ts").write_text(code, encoding="utf-8")
            job = build_render_job(timing, screen, mode="preview")
            started = time.monotonic()
            outcome = await render(
                job,
                "preview",
                scene_code=code,
                narration_path=timing["narration_path"],
                spool=spool,
                deadline_s=300,
                poll_interval_s=0.5,
            )
            preview_s = round(time.monotonic() - started, 1)
            results[model] = {
                "gen_s": gen_s,
                "preview_s": preview_s,
                "usage": usage.model_dump(),
                "chars": len(code),
                "lines": len(code.splitlines()),
                "state": outcome.state,
                "error": outcome.result.error,
                "layout_problems": outcome.result.layout_problems,
                "layout_summary": outcome.result.layout_summary,
                "frames": outcome.result.outputs.get("frames"),
            }
    finally:
        stop_live_proc(renderer)
    (OUT / "scene-compare.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results, indent=2)[:5000])


if __name__ == "__main__":
    asyncio.run(main())
