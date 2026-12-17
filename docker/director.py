"""Run the director worker (DBOS queues) without the API, from the app image.

Deployment glue: `studio serve` currently runs only the API process (the
worker role logs "no worker yet"), so the compose director service starts
this script instead. DirectorWorker ensures the director tables itself and
shuts down cleanly on SIGINT/SIGTERM.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal

from studio.config import Settings
from studio.director.intake import DirectorWorker

logger = logging.getLogger("studio.director.entry")


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    settings = Settings()
    worker = DirectorWorker(settings)
    await worker.start()
    logger.info("director worker started (executor=%s)", worker.executor_id)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    await worker.stop(destroy_dbos=True)
    logger.info("director worker stopped")


if __name__ == "__main__":
    asyncio.run(main())
