"""Application factory: error format, origin check, health, readiness, routing."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException

from studio.capture.routes import router as capture_router
from studio.capture.runner import FinalizeRunner
from studio.capture.storage import ChunkStorage
from studio.config import Settings
from studio.core.publish_runner import PublishRunner
from studio.core.routes import include_core_routes
from studio.core.services.narration import NarrationCheckRunner
from studio.db import make_engine, make_session_factory
from studio.director.intake import DirectorJobLauncher, DirectorWorker
from studio.errors import ApiError
from studio.web import register_frontend_routes

#: Map of HTTP status -> error code for framework-raised exceptions.
_STATUS_CODES = {
    400: "bad_request",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    422: "validation_error",
}


def _error_envelope(code: str, message: str, **details: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"code": code, "message": message}
    payload.update(details)
    return {"error": payload}


def _head_revision(settings: Settings) -> str | None:
    """The single alembic head revision, or None when it cannot be determined."""
    from alembic.script import ScriptDirectory

    migrations_dir = settings.migrations_dir or Path("migrations")
    try:
        heads = ScriptDirectory(str(migrations_dir)).get_heads()
    except Exception:  # noqa: BLE001 - readiness reports, never raises
        return None
    if len(heads) != 1:
        return None
    return str(heads[0])


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    await app.state.storage.cleanup_stale()
    await app.state.finalize_runner.start()
    await app.state.narration_runner.start()
    await app.state.publish_runner.start()
    if app.state.director_worker is not None:
        await app.state.director_worker.start()
    try:
        yield
    finally:
        if app.state.director_worker is not None:
            await app.state.director_worker.stop(destroy_dbos=True)
        await app.state.publish_runner.stop()
        await app.state.narration_runner.stop()
        await app.state.finalize_runner.stop()
        await app.state.engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings if settings is not None else Settings()
    app = FastAPI(title="YouTube Studio backend", lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = make_engine(settings.database_url)
    app.state.session_factory = make_session_factory(app.state.engine)
    app.state.storage = ChunkStorage(settings.media_dir)
    app.state.job_launcher = DirectorJobLauncher()
    app.state.director_worker = DirectorWorker(settings) if "worker" in settings.role_set else None
    app.state.finalize_runner = FinalizeRunner(
        app.state.engine,
        app.state.session_factory,
        settings,
        app.state.storage,
    )
    app.state.narration_runner = NarrationCheckRunner(
        app.state.engine, app.state.session_factory, settings, app.state.storage
    )
    # Without an upload address (the default) nothing is ever sent.
    app.state.publish_runner = PublishRunner(
        app.state.engine,
        app.state.session_factory,
        settings,
        youtube_base_url=settings.youtube_base_url,
    )

    @app.middleware("http")
    async def origin_check(request: Request, call_next):
        # Contract: mutating requests with an Origin header outside the allowlist
        # are rejected with 403 bad_origin. Requests without Origin (curl, native
        # apps, tests) pass; the allowlist guards browser-based callers.
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            origin = request.headers.get("origin")
            if origin is not None and origin not in settings.allowed_origin_set:
                return JSONResponse(
                    status_code=403,
                    content=_error_envelope("bad_origin", "origin is not allowed", origin=origin),
                )
        return await call_next(request)

    @app.exception_handler(ApiError)
    async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_envelope())

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _STATUS_CODES.get(exc.status_code, f"http_{exc.status_code}")
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_envelope(code, str(exc.detail)),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=_error_envelope("validation_error", "request validation failed"),
        )

    @app.exception_handler(Exception)
    async def handle_unhandled(request: Request, exc: Exception) -> JSONResponse:
        # Never leak internals; the message stays in plain words.
        return JSONResponse(
            status_code=500,
            content=_error_envelope("internal_error", "internal error"),
        )

    @app.get("/healthz")
    async def healthz(request: Request) -> JSONResponse:
        problems: list[str] = []
        try:
            async with request.app.state.session_factory() as session:
                await session.execute(text("SELECT 1"))
        except Exception as exc:  # noqa: BLE001 - health check reports, never raises
            problems.append(f"database: {type(exc).__name__}")
        try:
            probe = request.app.state.storage.media_dir / ".healthz-probe"
            probe.parent.mkdir(parents=True, exist_ok=True)
            probe.write_bytes(b"ok")
            probe.unlink()
        except Exception as exc:  # noqa: BLE001
            problems.append(f"media_dir: {type(exc).__name__}")
        if problems:
            return JSONResponse(
                status_code=503, content={"status": "degraded", "problems": problems}
            )
        return JSONResponse(status_code=200, content={"status": "ok"})

    @app.get("/readyz")
    async def readyz(request: Request) -> JSONResponse:
        # Readiness (not liveness): the database is reachable and migrated to
        # the newest revision. Unlike /healthz this scans the alembic script
        # directory, so use it as a readiness probe (docs/deployment.md).
        problems: list[str] = []
        revision: str | None = None
        try:
            async with request.app.state.session_factory() as session:
                await session.execute(text("SELECT 1"))
        except Exception as exc:  # noqa: BLE001 - readiness check reports, never raises
            problems.append(f"database: {type(exc).__name__}")
        if not problems:
            try:
                async with request.app.state.session_factory() as session:
                    row = (
                        await session.execute(text("SELECT version_num FROM alembic_version"))
                    ).first()
                    revision = str(row[0]) if row is not None else None
            except Exception as exc:  # noqa: BLE001
                problems.append(f"migrations: not applied ({type(exc).__name__})")
            else:
                if revision is None:
                    problems.append("migrations: alembic_version is empty")
                else:
                    head = _head_revision(request.app.state.settings)
                    if head is None:
                        problems.append("migrations: cannot determine the head revision")
                    elif revision != head:
                        problems.append(f"migrations: database at {revision}, head is {head}")
        if problems:
            return JSONResponse(
                status_code=503, content={"status": "not_ready", "problems": problems}
            )
        return JSONResponse(status_code=200, content={"status": "ready", "revision": revision})

    app.include_router(capture_router)
    include_core_routes(app)
    if settings.frontend_dir is not None:
        # Registered last so API routes and /healthz//readyz keep priority.
        register_frontend_routes(app, settings.frontend_dir)
    return app
