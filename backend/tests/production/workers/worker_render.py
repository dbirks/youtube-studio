"""Run render() once in its own process; print the outcome JSON.

Exit code 2 marks a deadline (RenderDeadlineError). Used by the restart and
two-worker tests so each worker is a separate process sharing only the spool.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from studio.production.media.render import (
    RenderDeadlineError,
    RenderJob,
    render,
)


async def run(args: argparse.Namespace) -> dict:
    job_text = await asyncio.to_thread(Path(args.job).read_text)
    job = RenderJob.model_validate(json.loads(job_text))
    scene_code = await asyncio.to_thread(Path(args.scene).read_text)
    try:
        outcome = await render(
            job,
            args.mode,
            scene_code=scene_code,
            narration_path=args.narration,
            spool=args.spool,
            deadline_s=args.deadline,
        )
    except RenderDeadlineError as exc:
        return {"deadline": True, "job_id": exc.job_id}
    return {
        "deadline": False,
        "job_id": outcome.job_id,
        "state": outcome.state,
        "error_code": outcome.error_code,
        "out_dir": str(outcome.out_dir),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--job", required=True)
    parser.add_argument("--mode", default="final")
    parser.add_argument("--scene", required=True)
    parser.add_argument("--narration", required=True)
    parser.add_argument("--spool", required=True)
    parser.add_argument("--deadline", type=float, default=60.0)
    args = parser.parse_args()
    summary = asyncio.run(run(args))
    print(json.dumps(summary))
    if summary.get("deadline"):
        sys.exit(2)


if __name__ == "__main__":
    main()
