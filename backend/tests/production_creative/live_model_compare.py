"""Manual live comparison helper: DeepSeek vs Qwen4 for script and scene code."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

from tests.production_creative.live_seed import parse_report_inputs

from studio.config import Settings
from studio.director.config import RuntimeModels, load_runtime_config
from studio.production.creative.agents import run_script_agent
from studio.production.creative.claims import ledger_prompt
from studio.production.creative.prompts import build_script_user_prompt
from studio.production.creative.scene import scene_context_prompt
from studio.production.creative.scene_agents import run_scene_initial

OUT = Path(__file__).resolve().parents[2] / "out" / "production_creative" / "live"


async def compare_scripts(cfg: RuntimeModels, inputs: dict) -> dict:
    claims = {}
    for idx, (body, status) in enumerate(inputs["claims"]):
        claims[f"claim-{idx + 1}"] = {
            "id": f"claim-{idx + 1}",
            "text": body,
            "status": (
                status if status in ("sourced", "assumed", "disputed", "measured") else "assumed"
            ),
        }
    prompt = build_script_user_prompt(
        title="N-gram and per-layer embeddings explainer",
        goal="Explain per-layer embeddings and n-gram lookup tables, "
        "and compare DeepSeek and Qwen.",
        mental_object=inputs["mental_object"],
        treatment=inputs["treatments"][0],
        ledger_text=ledger_prompt(claims),
    )
    results = {}
    for model in ("deepseek-v4-1-flash", "qwen4-35b-a3b"):
        os.environ["STUDIO_CREATIVE_SCRIPT_MODEL"] = model
        started = time.monotonic()
        try:
            screen, usage = await run_script_agent(prompt, claims, cfg)
            elapsed = round(time.monotonic() - started, 2)
            results[model] = {
                "ok": True,
                "seconds": elapsed,
                "usage": usage.model_dump(),
                "screen": screen.model_dump(),
                "words": sum(len(line.text.split()) for line in screen.lines),
            }
        except Exception as exc:  # noqa: BLE001
            results[model] = {
                "ok": False,
                "seconds": round(time.monotonic() - started, 2),
                "error": str(exc)[:600],
            }
    return results


async def compare_scene_code(
    cfg: RuntimeModels, timing_bytes: str, screen_bytes: str, treatment: dict
) -> dict:
    timing = json.loads(timing_bytes)
    screen = json.loads(screen_bytes)
    from studio.production.creative.schemas import ScreenScript

    context = scene_context_prompt(
        timing=timing,
        screen=ScreenScript.model_validate(screen),
        treatment=treatment,
        mental_object={"summary": "conditional memory lookup at selected layers"},
        title="N-gram and per-layer embeddings explainer",
    )
    results = {}
    for model in ("deepseek-v4-1-flash", "qwen4-35b-a3b"):
        os.environ["STUDIO_CREATIVE_SCENE_MODEL"] = model
        started = time.monotonic()
        try:
            code, usage = await run_scene_initial(context, cfg)
            results[model] = {
                "ok": True,
                "seconds": round(time.monotonic() - started, 2),
                "usage": usage.model_dump(),
                "lines": len(code.splitlines()),
                "code_chars": len(code),
                "head": code[:400],
            }
        except Exception as exc:  # noqa: BLE001
            results[model] = {
                "ok": False,
                "seconds": round(time.monotonic() - started, 2),
                "error": str(exc)[:600],
            }
    return results


async def main() -> None:
    settings = Settings()
    models, _limits = load_runtime_config(settings)
    inputs = parse_report_inputs()
    OUT.mkdir(parents=True, exist_ok=True)
    scripts = await compare_scripts(models, inputs)
    payload = {"script_compare": scripts}
    # Scene comparison optionally follows the first live round's timing/manifest.
    round_dir = OUT / "round-1"
    work = round_dir / "work"
    checkpoints = list(work.glob("*/checkpoints/timing.json"))
    screens = list(work.glob("*/checkpoints/script.json"))
    if checkpoints and screens:
        timing_text = checkpoints[0].read_text()
        screen_obj = json.loads(screens[0].read_text())["screen"]
        payload["scene_compare"] = await compare_scene_code(
            models, timing_text, json.dumps(screen_obj), inputs["treatments"][0]
        )
    (OUT / "model-compare.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in payload.items()}, indent=2)[:6000])


if __name__ == "__main__":
    asyncio.run(main())
