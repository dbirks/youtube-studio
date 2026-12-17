"""Worker for DBOS application-version experiments (v1/v2 workflow source + pinned version)."""

from __future__ import annotations

import os
import time

from dbos import DBOS
from dbos._utils import GlobalParams

from . import db
from .config import DBOS_SCHEMA, DBOS_VERSION_APP_NAME, DB_URL, QUEUE_VERSION, dbos_config


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def main() -> None:
    variant = env("SPIKE_VERSION_VARIANT", "v1")
    if variant == "v1":
        from . import version_v1  # noqa: F401
    else:
        from . import version_v2  # noqa: F401
    executor_id = env("SPIKE_EXECUTOR_ID") or "version-worker"
    app_version = env("SPIKE_APP_VERSION") or None
    cfg = dbos_config(executor_id, app_version)
    cfg["name"] = DBOS_VERSION_APP_NAME
    DBOS(config=cfg)
    DBOS.launch()
    queue_name = env("SPIKE_VERSION_QUEUE") or QUEUE_VERSION
    DBOS.register_queue(queue_name, global_concurrency=1, polling_interval_sec=0.05)
    run_id = env("SPIKE_RUN_ID")
    db.set_marker(
        run_id,
        "worker_ready",
        {
            "pid": os.getpid(),
            "variant": variant,
            "executor_id": executor_id,
            "app_version": GlobalParams.app_version,
            "schema": DBOS_SCHEMA,
        },
    )
    # Keep the process alive for queue/recovery threads; tests terminate it.
    while True:
        time.sleep(0.2)


if __name__ == "__main__":
    main()
