"""Studio CLI entrypoint: `studio openapi` and `studio serve`."""

import argparse
import json
import logging
import sys

import uvicorn

from studio.app import create_app
from studio.config import Settings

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
    return parser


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

    if args.command == "serve":
        roles = settings.role_set
        if not roles:
            logger.warning("STUDIO_ROLES is empty; nothing to run")
            return 0
        if "worker" in roles:
            logger.info("no worker yet")
        if "api" in roles:
            host = args.host if args.host is not None else settings.host
            port = args.port if args.port is not None else settings.port
            uvicorn.run(
                "studio.app:create_app",
                factory=True,
                host=host,
                port=port,
            )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
