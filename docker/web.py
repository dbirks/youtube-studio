"""Serve the Studio API and the built frontend SPA from one port.

Deployment glue, not application code: the backend does not mount static
files yet (reported to the owner), so this wrapper registers a final
catch-all route that serves the Vite build from STUDIO_FRONTEND_DIR. API
routes and /healthz keep priority because they are registered first by
studio.app.create_app. Once the app mounts its own statics, run
`studio serve` directly and drop this file.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi.responses import FileResponse, JSONResponse

import studio.app
import studio.config

DIST = Path(os.environ.get("STUDIO_FRONTEND_DIR", "/srv/studio/frontend"))

settings = studio.config.Settings()
host = os.environ.get("STUDIO_HOST", settings.host)
port = int(os.environ.get("STUDIO_PORT", settings.port))

app = studio.app.create_app(settings)


@app.get("/{path:path}", include_in_schema=False)
async def frontend(path: str):
    # Never shadow API routes or unknown API paths with the SPA shell.
    first = path.split("/", 1)[0]
    if first == "api":
        return JSONResponse(
            status_code=404,
            content={"error": {"code": "not_found", "message": "not found"}},
        )
    if path:
        candidate = (DIST / path).resolve()
        # ASYNC240: tiny local stat calls in a route handler; acceptable here.
        if candidate.is_file() and candidate.is_relative_to(DIST.resolve()):  # noqa: ASYNC240
            return FileResponse(candidate)
    index = DIST / "index.html"
    if index.is_file():
        return FileResponse(index)
    return JSONResponse(
        status_code=404,
        content={"error": {"code": "not_found", "message": "frontend build not present"}},
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=host, port=port)
