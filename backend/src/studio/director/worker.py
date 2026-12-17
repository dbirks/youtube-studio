"""Standalone worker process entrypoint (`python -m studio.director.worker`)."""

from __future__ import annotations

import asyncio
import importlib
import logging
import os
import signal

from studio.config import Settings
from studio.director.intake import DirectorWorker

logger = logging.getLogger("studio.director.worker")


def _load_test_hook_if_configured() -> None:
    """Optional test hook loader for subprocess crash tests."""
    hook_mod = os.environ.get("STUDIO_DIRECTOR_TEST_SETUP", "").strip()
    if not hook_mod:
        return
    mod_name, _, fn_name = hook_mod.partition(":")
    mod = importlib.import_module(mod_name)
    fn = getattr(mod, fn_name or "setup")
    fn()


async def _run_worker() -> None:
    _load_test_hook_if_configured()
    settings = Settings()
    schema = os.environ.get("STUDIO_DBOS_SCHEMA", "").strip() or "dbos_director"
    executor_id = os.environ.get("STUDIO_EXECUTOR_ID", "").strip() or None
    worker = DirectorWorker(
        settings,
        executor_id=executor_id,
        dbos_schema=schema,
        poll_interval_s=0.1,
    )
    stop_ev = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_ev.set)
        except NotImplementedError:
            pass

    await worker.start()
    from studio.director import hooks

    hooks.record_marker("worker_ready", {"executor_id": worker.executor_id})
    logger.info("director worker started (executor_id=%s)", worker.executor_id)
    try:
        await stop_ev.wait()
    finally:
        try:
            async with asyncio.timeout(3.0):
                await worker.stop(destroy_dbos=True)
        except TimeoutError:
            pass


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    asyncio.run(_run_worker())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
