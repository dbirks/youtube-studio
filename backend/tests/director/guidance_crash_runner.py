"""Subprocess entry point for guidance-learning SIGKILL and two-worker tests.

Runs one learning pass with a fixed grouping (no model) against the test
database and prints the result JSON. Started by test_guidance_learning.py with
STUDIO_DATABASE_URL, STUDIO_MEDIA_DIR, GUIDANCE_TRIGGER, and
GUIDANCE_GROUPING_FILE set; STUDIO_DIRECTOR_PAUSE_STEP can pause it inside the
write transaction at ``guidance.before_write``.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from studio.config import Settings
from studio.director.explore_steps import set_runtime_settings
from studio.director.guidance_learning import learn_guidance_proposals
from studio.director.schemas import GuidanceGrouping


def main() -> None:
    settings = Settings(
        database_url=os.environ["STUDIO_DATABASE_URL"],
        media_dir=os.environ.get("STUDIO_MEDIA_DIR", "/tmp/studio-test-media"),
        allowed_origins="http://testserver",
        sse_heartbeat_s=0.15,
        inference_api_key=None,
    )
    set_runtime_settings(settings)
    grouping_file = Path(os.environ["GUIDANCE_GROUPING_FILE"])
    grouping = GuidanceGrouping.model_validate(json.loads(grouping_file.read_text()))
    trigger = os.environ["GUIDANCE_TRIGGER"]
    result = asyncio.run(learn_guidance_proposals(trigger, grouping=grouping))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
