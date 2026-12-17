"""Every part of the app can be the first one that is loaded."""

import subprocess
import sys

import pytest


@pytest.mark.parametrize(
    "module",
    [
        "studio.production.creative",
        "studio.production.creative.prompts",
        "studio.director.intake",
        "studio.director.production_intake",
        "studio.director.workflows",
        "studio.core.cli",
        "studio.app",
    ],
)
def test_module_loads_first(module: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", f"import {module}"], capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr[-1500:]
