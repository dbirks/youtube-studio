"""Shared configuration for the durable-director spike."""

from __future__ import annotations

import os

DB_URL = os.environ.get(
    "SPIKE_DB_URL", "postgresql://studio:studio@127.0.0.1:55440/studio_spike"
)
DBOS_SCHEMA = "dbos_spike_a"
DBOS_APP_NAME = "spike_a_director"
DBOS_VERSION_APP_NAME = "spike_a_version"

# Fake model timing knobs (seconds) and crash controls, read from env by worker.
CHILD_DELAY_S = float(os.environ.get("SPIKE_CHILD_DELAY_S", "0.7"))
DIRECTOR_DELAY_S = float(os.environ.get("SPIKE_DIRECTOR_DELAY_S", "0.0"))
SLOW_CHILD_DELAY_S = float(os.environ.get("SPIKE_SLOW_CHILD_DELAY_S", "30.0"))

MAX_DEPTH = int(os.environ.get("SPIKE_MAX_DEPTH", "2"))
QUEUE_CHILDREN = "spike_a_children"
QUEUE_LIMITED = "spike_a_limited"
QUEUE_VERSION = "spike_a_version_queue"


def dbos_config(executor_id: str, application_version: str | None = None) -> dict:
    """DBOS config for Postgres in studio_spike; DBOS tables in a separate schema."""
    cfg: dict = {
        "name": DBOS_APP_NAME,
        "system_database_url": DB_URL,
        "dbos_system_schema": DBOS_SCHEMA,
        "executor_id": executor_id,
        "log_level": "ERROR",
        "console_log_level": "ERROR",
        "notification_listener_polling_interval_sec": 0.05,
        "notification_coalesce_sec": 0.01,
        "scheduler_polling_interval_sec": 0.2,
        "use_listen_notify": True,
    }
    if application_version is not None:
        cfg["application_version"] = application_version
    return cfg
