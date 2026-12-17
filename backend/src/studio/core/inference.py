"""Shared inference endpoint fallback for local development.

One copy of "read the base URL from ~/.pi/agent/models.json when
STUDIO_INFERENCE_BASE_URL is unset", used by the director config and the
voices service. The file is a local, never-committed development artifact;
the URL it holds identifies a private endpoint and must never be printed
or logged.
"""

from __future__ import annotations

import json
import os
from pathlib import Path


def dev_fallback_base_url() -> str | None:
    """Return the models.json base URL, or None; env var wins over the file.

    Returns None when STUDIO_INFERENCE_BASE_URL is set, when
    ~/.pi/agent/models.json is missing or unreadable, or when it holds no
    ``providers.collective.baseUrl``. Callers only reach this after the DB
    settings section and the environment provided no URL; the return value
    may contain private endpoint details, so never log it.
    """
    if os.environ.get("STUDIO_INFERENCE_BASE_URL", "").strip():
        return None
    models_json = Path.home() / ".pi" / "agent" / "models.json"
    if not models_json.is_file():
        return None
    try:
        data = json.loads(models_json.read_text(encoding="utf-8"))
        url = data.get("providers", {}).get("collective", {}).get("baseUrl")
        return str(url).rstrip("/") if url else None
    except (OSError, ValueError, AttributeError):
        return None
