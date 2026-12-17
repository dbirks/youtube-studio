# Deployment: images, compose stack, CI

Status: implemented 2026-12-17; verified locally on the owner's dev machine
(Docker 29.10.1, Arch kernel 7.3.6, unprivileged user namespaces enabled).
Implements part of [ADR 0011](adr/0011-isolation-and-delivery.md) and
[ADR 0013](adr/0013-render-isolation.md). The owner handles Kubernetes/Tailnet
deployment; nothing here touches cluster manifests.

## Images

### App image (`Dockerfile`, context: repo root)

Multi-stage:

1. **frontend-build**: `node:26-slim`, pnpm 12.23.0 (pinned standalone binary;
   Node 26 no longer ships corepack), `pnpm install --frozen-lockfile`,
   `pnpm build` → Vite `dist/`.
2. **backend-build**: `python:3.13-slim` + `ghcr.io/astral-sh/uv:0.13.10`,
   `uv sync --frozen --no-dev --no-editable` (the runtime carries the installed
   wheel, not the source tree).
3. **runtime**: `python:3.13-slim` + `ffmpeg` (apt), non-root user `studio`
   (uid 10001). Carries the venv, `alembic.ini`, `migrations/`, the frontend
   build at `/srv/studio/frontend`, and the glue file from `docker/`:
   - `entrypoint.sh` — runs `alembic upgrade head` unless
     `STUDIO_SKIP_MIGRATIONS=1`, then execs the command.

   The app serves its own pages and worker; there are no `web.py` /
   `director.py` wrappers anymore. `studio serve` runs the API and the built
   SPA (from `STUDIO_FRONTEND_DIR`) and, per `STUDIO_ROLES`, an in-process
   DBOS worker; `studio worker` runs only the DBOS worker, without the web
   server.

Environment (all `STUDIO_*`, see `backend/src/studio/config.py`):
`STUDIO_DATABASE_URL`, `STUDIO_MEDIA_DIR` (default `/data/media`),
`STUDIO_HOST`/`STUDIO_PORT` (image defaults `0.0.0.0:8000`),
`STUDIO_ROLES`, `STUDIO_ALLOWED_ORIGINS`, `STUDIO_INFERENCE_BASE_URL`,
`STUDIO_FRONTEND_DIR` (directory with the built SPA; unset/empty serves no
pages), `STUDIO_MIGRATIONS_DIR` (used by `/readyz`; defaults to `./migrations`,
which is `/opt/studio/migrations` in the image),
`LLMC_API_KEY` (inference; empty disables). Probes: `GET /healthz` is the
cheap liveness check (database `SELECT 1` + media-dir write probe); `GET
/readyz` additionally requires the database to be migrated to the newest
alembic revision and answers plain JSON (`{"status": "ready", "revision":
"0006"}` or 503 `{"status": "not_ready", "problems": [...]}`). The image
HEALTHCHECK uses `/healthz`; the compose `app` service uses `/readyz`. Default
command serves API+frontend+worker per `STUDIO_ROLES`; the director runs the
same image with `command: ["studio", "worker"]`.

### Kubernetes notes (owner-operated; nothing here touches cluster manifests)

- `livenessProbe`: `GET /healthz` — cheap, no migration scan; a failure means
  the process or its dependencies are broken, so restart.
- `readinessProbe`: `GET /readyz` — remove the pod from service endpoints
  until the database is reachable **and** migrated to head (e.g. right after
  an upgrade that adds migrations, or while the database is failing over).
  Do not use it as a liveness probe: a slow/unmigrated database should not
  kill the pod, only stop it receiving traffic.
- Because the entrypoint runs `alembic upgrade head` before the server
  starts, a pod that is `Running` but not yet `Ready` is typically still
  migrating; a `startupProbe` (or a generous `initialDelaySeconds`) on
  `/healthz` avoids restarts during slow migrations.

### Renderer image (`docker/renderer.Dockerfile`, context: repo root)

Base `mcr.microsoft.com/playwright:v1.66.0-noble` (Node 26.15, Chromium 160 /
playwright 1.66.0 browsers preinstalled at `/ms-playwright`), plus apt
`bubblewrap util-linux ffmpeg fonts-dejavu-core fonts-liberation`. Notes:

- The sandbox execs `/usr/bin/node` (hardcoded in the renderer's bwrap args);
  the base image keeps Node at `/usr/local/bin/node`, so the image symlinks it.
- Debian/Ubuntu ship some libraries (e.g. `libblas.so.3`, an ffmpeg dep) as
  `/usr/lib` symlinks through `/etc/alternatives`. The render sandbox binds
  `/usr`, `/lib64`, `/lib` and the render dirs but **not `/etc`** (the
  renderer code chooses these mounts), so dangling symlinks break ffmpeg
  inside the sandbox. The image rewrites such symlinks into relative in-`/usr`
  links at build time. (Observed: without this, every render died with
  `render_timeout` after the 300 s wall cap; ffmpeg could not load
  `libblas.so.3`.)
- Runs as `pwuser` (uid 1001), spool at `/spool`
  (`RENDERER_SPOOL`, `RENDERER_BROWSER_DIR=/ms-playwright`).
- The entrypoint runs the bubblewrap preflight (the same `bwrap` invocation
  the renderer code uses) and **exits 1 with instructions if the sandbox does
  not work** — the renderer never runs scene code unprotected (ADR 0013).
- `docker/make-demo-job.mjs` is a verification helper only (creates one demo
  job in the spool); it is not part of the render path.

### Container settings bubblewrap needs (measured, not just documented)

On this host, inside a Docker container, as the non-root `pwuser`:

| setting | why |
| --- | --- |
| host kernel with unprivileged user namespaces (`kernel.unprivileged_userns_clone=1`, `user.max_user_namespaces > 0`; Ubuntu 24.04+ hosts also `apparmor_restrict_unprivileged_userns=0`, and no AppArmor profile for `bwrap` that denies nested user namespaces, such as `bwrap-userns-restrict`) | bwrap `--unshare-all` creates user/PID/net/... namespaces |
| `security_opt: seccomp=unconfined` | Docker's default seccomp profile blocks namespace creation for the unprivileged caller (bwrap fails with "No permissions to create new namespace") and blocks the syscalls Chromium's nested sandbox needs (spike finding, ADR 0013) |
| `security_opt: systempaths=unconfined` | Docker masks paths under `/proc` by default. Masked submounts make the kernel refuse bwrap's fresh procfs mount inside the user namespace: `VFS: Mount too revealing` / EPERM (bubblewrap#738). The masks only guard host-observation paths; with no network, read-only rootfs and no capabilities this adds no meaningful exposure |
| no capabilities required | bwrap works under `cap_drop: ALL` + `no-new-privileges:true` once user namespaces are available (verified) |

Without these the renderer container refuses to start and prints the same
list (entrypoint preflight). A custom seccomp profile allowing exactly the
Chromium/bwrap syscalls would restore the default seccomp filter (the
untested follow-up named in ADR 0013).

## compose stack (`compose.yaml`)

Local development/verification only; ports bind to `127.0.0.1` only.

- `db`: `postgres:18` (data volume at `/var/lib/postgresql` — the 18+ image
  layout, docker-library/postgres#1259), healthchecked, not published.
- `app`: the app image, `STUDIO_ROLES=api`, published at
  `127.0.0.1:${STUDIO_APP_PORT:-8000}`, media + spool volumes; healthchecked
  via `GET /readyz` (so `director` starts only after migrations are applied).
- `director`: the same image, `command: studio worker`,
  `STUDIO_SKIP_MIGRATIONS=1` (app migrates on startup; director waits for app
  healthy), HTTP healthcheck disabled.
- `renderer`: the renderer image, `network_mode: none` (no network at all),
  `read_only: true` + tmpfs `/tmp`, `cap_drop: ALL`, the security options
  above, `user: pwuser`, mem 8g / cpus 4 / pids 512 (two concurrent jobs
  need ~3.2 GiB; the sandbox pins each job to 2 CPUs).
- Shared volumes: `media` (app), `spool` (app+director write, renderer reads/
  writes), `pgdata`.

Secrets only through environment variables. Copy `docker/.env.example` to
`.env` at the repo root (gitignored), or run with
`docker compose --env-file docker/.env.example up -d`.

```sh
docker compose up -d                      # project name: youtube-studio
# verification run used a free port and isolated project name:
STUDIO_APP_PORT=9317 docker compose -p yts-delivery \
  --env-file docker/.env.example up -d --build
```

## CI (`.github/workflows/ci.yml`)

- **backend**: uv (frozen), `ruff check`, `ruff format --check`, offline
  pytest against a `postgres:18` service; `-m "not live"` so live-inference
  tests never run in CI.
- **frontend**: pnpm (frozen), typecheck, biome, vitest, build, Playwright
  e2e (mocked API; no live endpoints).
- **renderer**: typecheck, biome, `node --test` (real Chromium + ffmpeg
  inside bubblewrap; needs the runner to allow unprivileged user namespaces —
  GitHub-hosted ubuntu runners do, but this was not verified from here).
- **images**: both images build on every push after the test jobs pass; push
  to GHCR (`ghcr.io/<repo>/studio-app`, `studio-renderer`) **only from
  `main`**, using `GITHUB_TOKEN` with `contents: read` + `packages: write`
  (write is needed only for the main-branch push).
- All actions are pinned by full commit SHA with the version in a comment;
  versions were checked against the GitHub releases API on 2026-12-17.
  Workflows validated with actionlint 1.7.12.

## Verified locally (2026-12-17)

- Both images build (`yts-app:dev`, `yts-renderer:dev`).
- `yts-delivery` compose stack: `/healthz` → 200 `{"status":"ok"}`; frontend
  `index.html` and `/assets/*.js` served 200; alembic at `0003`; director
  worker started (DBOS); renderer preflight OK.
- Renderer container rendered the `bars-units` demo job end-to-end inside its
  bubblewrap sandbox with Chromium's own sandbox on: `state=done`, 240 frames,
  77.7 ms/frame, 0 layout problems, motion ok; ffprobe: h264 High 1080×1920
  yuv420p 30/1, 240 frames, 8.0 s, AAC 48 kHz.
- Renderer refuses to start without the sandbox settings (both failure modes
  observed: default seccomp → "No permissions to create new namespace";
  seccomp ok but default masked paths → "Can't mount proc ... Operation not
  permitted"), and the renderer code fails jobs with `sandbox_unavailable`
  rather than running unprotected (contract-tested in `renderer/`).
- `actionlint` exit 0 on the workflow.

Not tested here: GitHub Actions run itself (no push from this task), GHCR
login/push, Kubernetes, live inference endpoints, the attack suite inside the
image (`pnpm attack` runs on the host, per the renderer contract).
