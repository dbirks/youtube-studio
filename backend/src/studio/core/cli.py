"""Studio CLI entrypoint: `studio openapi`, `studio serve` and `studio worker`.

`studio serve` runs the API and/or the DBOS worker honoring STUDIO_ROLES (the
app factory starts an in-process worker when the roles include it). `studio
worker` always runs just the worker, without the web server — the role that
docker/director.py used to cover.
"""

import argparse
import asyncio
import contextlib
import importlib
import json
import logging
import os
import signal
import sys

import uvicorn

from studio.app import create_app
from studio.config import Settings
from studio.director.config import DEFAULT_DBOS_SCHEMA
from studio.director.intake import DirectorWorker

logger = logging.getLogger("studio.cli")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="studio", description="YouTube Studio backend CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("openapi", help="Print OpenAPI JSON schema to stdout")
    serve_p = sub.add_parser("serve", help="Run API and/or worker honoring STUDIO_ROLES")
    serve_p.add_argument("--host", default=None, help="Bind host (defaults to STUDIO_HOST)")
    serve_p.add_argument(
        "--port", type=int, default=None, help="Bind port (defaults to STUDIO_PORT)"
    )
    sub.add_parser("worker", help="Run the director worker (DBOS queues) without the API")
    return parser


def _load_test_hook_if_configured() -> None:
    """Optional test hook loaders for subprocess tests.

    ``STUDIO_DIRECTOR_TEST_SETUP``/``STUDIO_CREATIVE_TEST_SETUP`` name a
    ``module:function`` that installs deterministic test models/fakes in the
    worker process before any job runs (same pattern as the creative tests'
    standalone worker script). Unset in production: nothing is loaded.
    """
    for env_name in ("STUDIO_DIRECTOR_TEST_SETUP", "STUDIO_CREATIVE_TEST_SETUP"):
        hook = os.environ.get(env_name, "").strip()
        if not hook:
            continue
        # The hook usually lives in the repository's tests package; make the
        # working directory importable (the console script does not do this).
        cwd = os.getcwd()
        if cwd not in sys.path:
            sys.path.insert(0, cwd)
        mod_name, _, fn_name = hook.partition(":")
        mod = importlib.import_module(mod_name)
        fn = getattr(mod, fn_name or "setup")
        fn()


async def _run_worker(settings: Settings) -> None:
    """Run the DirectorWorker until SIGINT/SIGTERM, then shut it down cleanly."""
    _load_test_hook_if_configured()
    # Before the start: a stop signal during start-up must also end cleanly.
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    # Same schema/executor env contract as the standalone director worker
    # module, so tests (and deployments) can isolate a worker's DBOS state.
    schema = os.environ.get("STUDIO_DBOS_SCHEMA", "").strip() or DEFAULT_DBOS_SCHEMA
    worker = DirectorWorker(settings, dbos_schema=schema)
    await worker.start()
    logger.info("director worker started (executor=%s)", worker.executor_id)
    await stop.wait()
    await worker.stop(destroy_dbos=True)
    logger.info("director worker stopped")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    args = _build_parser().parse_args(argv)
    settings = Settings()

    if args.command == "openapi":
        app = create_app(settings)
        try:
            sys.stdout.write(json.dumps(app.openapi(), indent=2) + "\n")
            sys.stdout.flush()
        except BrokenPipeError:
            pass
        return 0

    if args.command == "worker":
        # Explicit worker request: STUDIO_ROLES does not gate this command.
        asyncio.run(_run_worker(settings))
        return 0

    if args.command == "serve":
        roles = settings.role_set
        if not roles:
            logger.warning("STUDIO_ROLES is empty; nothing to run")
            return 0
        if "api" in roles:
            host = args.host if args.host is not None else settings.host
            port = args.port if args.port is not None else settings.port
            # The app factory starts the in-process worker when the roles
            # include it, so one process can run both roles.
            uvicorn.run(
                "studio.app:create_app",
                factory=True,
                host=host,
                port=port,
            )
            return 0
        if "worker" in roles:
            # Worker-only: no HTTP server, just the DBOS queues in this process.
            asyncio.run(_run_worker(settings))
            return 0
        logger.warning("STUDIO_ROLES has neither 'api' nor 'worker'; nothing to run")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
