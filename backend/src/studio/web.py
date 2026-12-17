"""Static serving of the built frontend SPA from STUDIO_FRONTEND_DIR.

The app serves its own pages: when ``STUDIO_FRONTEND_DIR`` points at a Vite
build, a final catch-all route serves it from the same port as the API. It is
registered after every API route, so API paths, ``/healthz`` and ``/readyz``
keep priority. Unset (or empty) means no pages are served at all.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse

#: Vite emits content-hashed filenames under assets/; a given build never
#: changes them, so browsers may keep them for a year.
ASSET_CACHE_CONTROL = "public, max-age=31536000, immutable"
#: index.html is revalidated on every request so a new deploy is picked up.
NO_CACHE = "no-cache"

_NOT_FOUND = {"error": {"code": "not_found", "message": "not found"}}


def _resolve_inside(root: Path, rel: str) -> Path | None:
    """Resolve *rel* under *root*, or None when it escapes the build tree.

    *rel* must already be percent-decoded and free of NUL bytes, leading
    slashes and backslashes (the caller rejects those). Symlinks and ``..``
    segments are resolved and the result must stay inside the build tree.
    """
    root_resolved = root.resolve()
    candidate = (root / rel).resolve()
    if candidate == root_resolved or not candidate.is_relative_to(root_resolved):
        return None
    return candidate


def _cache_headers(candidate: Path) -> dict[str, str]:
    if candidate.parent.name == "assets":
        return {"Cache-Control": ASSET_CACHE_CONTROL}
    return {"Cache-Control": NO_CACHE}


def register_frontend_routes(app: FastAPI, frontend_dir: Path) -> None:
    """Register the SPA catch-all; call it after all API routes are mounted."""

    @app.get("/{path:path}", include_in_schema=False)
    async def frontend(path: str):
        # Never shadow API routes or unknown API paths with the SPA shell.
        first = path.split("/", 1)[0]
        if first == "api":
            return JSONResponse(status_code=404, content=_NOT_FOUND)
        # Decode once, then reject anything that could escape the build tree
        # before it reaches the filesystem.
        decoded = unquote(path)
        if "\x00" in decoded or decoded.startswith("/") or "\\" in decoded:
            return JSONResponse(status_code=404, content=_NOT_FOUND)
        # ASYNC240: tiny local stat calls in a route handler; acceptable here.
        candidate = _resolve_inside(frontend_dir, decoded)
        if candidate is not None and candidate.is_file():  # noqa: ASYNC240
            return FileResponse(candidate, headers=_cache_headers(candidate))
        if first == "assets":
            # A tab from before an update asks for a file that is gone. A page
            # instead of the script would fail in a confusing way.
            return JSONResponse(status_code=404, content=_NOT_FOUND)
        index = frontend_dir / "index.html"
        if index.is_file():  # noqa: ASYNC240
            return FileResponse(index, headers={"Cache-Control": NO_CACHE})
        return JSONResponse(
            status_code=404,
            content={"error": {"code": "not_found", "message": "frontend build not present"}},
        )
