# syntax=docker/dockerfile:1
# App image: FastAPI backend + built Vite frontend served from one port.
# Non-root, migrations on start, settings from STUDIO_* environment.
# Also runs the director worker via `command: studio worker` (compose).
# See docs/deployment.md. Build context: repo root.

# ---------- Frontend build (Vite SPA, pnpm frozen lockfile) ----------
FROM node:26-slim AS frontend-build
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/*
# pnpm 12.23.0 standalone binary, matching frontend/package.json
# "packageManager". Node 26 no longer ships corepack, so fetch the pinned
# release tarball directly (no npm/npx) and take the pnpm executable.
RUN node -e "fetch('https://github.com/pnpm/pnpm/releases/download/v12.23.0/pnpm-linux-x64.tar.gz').then(async (r) => { if (!r.ok) throw new Error('pnpm download failed: HTTP ' + r.status); const fs = await import('node:fs'); fs.writeFileSync('/tmp/pnpm.tar.gz', Buffer.from(await r.arrayBuffer())); })" \
 && tar xzf /tmp/pnpm.tar.gz -C /usr/local/bin pnpm \
 && chmod +x /usr/local/bin/pnpm \
 && rm -f /tmp/pnpm.tar.gz
WORKDIR /build
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src ./src
RUN pnpm build

# ---------- Backend install (uv, frozen lockfile) ----------
FROM python:3.13-slim AS backend-build
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy
WORKDIR /opt/studio
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/src ./src
COPY backend/alembic.ini ./alembic.ini
COPY backend/migrations ./migrations
# --no-editable: the runtime image carries the installed wheel, not the src tree.
RUN uv sync --frozen --no-dev --no-editable

# ---------- Runtime ----------
FROM python:3.13-slim AS runtime
# ffmpeg for media processing; non-root runtime user.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --create-home --shell /usr/sbin/nologin studio
WORKDIR /opt/studio
COPY --from=backend-build /opt/studio/.venv /opt/studio/.venv
COPY --from=backend-build /opt/studio/alembic.ini ./alembic.ini
COPY --from=backend-build /opt/studio/migrations ./migrations
COPY --from=frontend-build /build/dist /srv/studio/frontend
COPY docker/entrypoint.sh ./
# What the scene writer reads: the drawing toolkit's reference and one example scene.
COPY docs/contracts/renderer.md ./reference/renderer.md
COPY renderer/demos/find-one-row/scene.ts ./reference/example-scene.ts
RUN mkdir -p /data/media /data/spool \
 && chown -R studio:studio /data /opt/studio /srv/studio
USER studio
ENV PATH="/opt/studio/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    STUDIO_HOST=0.0.0.0 \
    STUDIO_PORT=8000 \
    STUDIO_MEDIA_DIR=/data/media \
    STUDIO_ROLES=api \
    STUDIO_FRONTEND_DIR=/srv/studio/frontend \
    STUDIO_CREATIVE_RENDERER_CONTRACT=/opt/studio/reference/renderer.md \
    STUDIO_CREATIVE_DEMO_SCENE=/opt/studio/reference/example-scene.ts
# An image whose writer cannot read them would fail on every video: stop the build instead.
RUN python -c "from studio.production.creative.prompts import demo_api_example, kit_reference; assert 'k.card(' in kit_reference() and 'defineScene' in demo_api_example()"
EXPOSE 8000
# Liveness probe: database SELECT 1 plus a media-dir write, via /healthz.
# Readiness (DB migrated to head) is GET /readyz; compose uses it for the
# app service so dependents wait for migrations. See docs/deployment.md.
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
  CMD ["python", "-c", "import os, sys, urllib.request; r = urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('STUDIO_PORT', '8000') + '/healthz', timeout=4); sys.exit(0 if r.status == 200 else 1)"]
# Entrypoint applies alembic migrations unless STUDIO_SKIP_MIGRATIONS=1,
# then execs the command. Default command serves API + frontend + in-process
# worker per STUDIO_ROLES; the director role runs `studio worker` instead.
ENTRYPOINT ["/opt/studio/entrypoint.sh"]
CMD ["studio", "serve"]
