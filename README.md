# YouTube Studio

A private, single-owner learning studio: talk about a topic, and a director agent researches it,
drafts narrated Three.js Shorts, and — only with your explicit approval — publishes them to
YouTube. It exists to build a better mental model for its owner, not to farm content.

Status (2026-12-18): backend, frontend and renderer are implemented and tested offline,
with live Docker Compose end-to-end runs producing videos from spoken notes on 2026-12-17/18
(see [docs/overnight-log.md](docs/overnight-log.md)). Decisions are recorded in
[ADRs](docs/adr/README.md) (through ADR 0021: claim quote-checking, script/scene method,
picture-remark rebuilds, and `qwen4-35b-a3b` as the single text/vision model default).
An earlier 2026-12-17 code audit lives in
[docs/research/2026-12-17-adr-code-audit.md](docs/research/2026-12-17-adr-code-audit.md)
and open concerns in [docs/research/README.md](docs/research/README.md) (both predate
2026-12-18 additions such as `backend/src/studio/director/guidance_learning.py`,
`backend/src/studio/director/review/`, `frontend/src/screens/narrate/`, and in-image CI
attack verification).

## Requirements

- Python 3.13 + [uv](https://docs.astral.sh/uv/), Node 26 + pnpm, PostgreSQL 18, ffmpeg.
- Rendering additionally needs `bwrap` (bubblewrap) and Chromium (Playwright's, in
  `~/.cache/ms-playwright`).
- An OpenAI-compatible inference endpoint for live model work
  (`STUDIO_INFERENCE_BASE_URL` and an API key env var; see
  [backend/src/studio/config.py](backend/src/studio/config.py)). Without it, only scripted/test
  flows run.

## Run locally

Commands below were run on 2026-12-17 on other ports; the defaults are shown. For Docker see
[docs/deployment.md](docs/deployment.md).

1. Install backend dependencies:
   `cd backend && uv sync --frozen`
2. Apply database migrations (needs PostgreSQL; default URL in
   [backend/src/studio/config.py](backend/src/studio/config.py), override with
   `STUDIO_DATABASE_URL`):
   `uv run alembic upgrade head`
3. Start the API (and by default the director worker) on 127.0.0.1:8000:
   `uv run studio serve`
4. Check it: `curl -s http://127.0.0.1:8000/healthz` → `{"status":"ok"}`
5. Install frontend dependencies:
   `cd frontend && pnpm install --frozen-lockfile`
6. Start the dev server (proxies `/api` and `/healthz` to the backend; set
   `VITE_BACKEND_URL` if the backend is not on :8000): `pnpm dev`
7. Check the app shell and proxy:
   `curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:5173/` → `200`, and
   `curl -s http://127.0.0.1:5173/healthz` → `{"status":"ok"}`
8. Build the renderer (optional; rendering also needs `bwrap`, ffmpeg and Chromium):
   `cd renderer && pnpm install --frozen-lockfile && pnpm build`

The background work can also run without the web server: `uv run studio worker` (then start the
server with `STUDIO_ROLES=api`).

## Where things are

- [backend/](backend/) — Python package `studio`: FastAPI app, DBOS director
  (`src/studio/director/`), research, capture, voice, publishing (`src/studio/publish/`),
  migrations under `backend/migrations/`.
- [frontend/](frontend/) — React + Vite + TypeScript SPA; screens under `frontend/src/screens/`.
- [renderer/](renderer/) — Node service: Three.js scene kit, frame-driven deterministic
  rendering, one bubblewrap sandbox per job (`src/sandbox.ts`, `src/worker.ts`).
- [spikes/](spikes/) — merged investigation spikes (durable director, render, sandbox).
- [docs/adr/](docs/adr/README.md) — decision records; [docs/contracts/](docs/contracts) —
  versioned contracts (app API, renderer, publishing); [docs/research/](docs/research/README.md)
  — backlog and open concerns; [docs/overnight-log.md](docs/overnight-log.md) — build log.
- [design/](design/) — design handoff briefs.
- [Dockerfile](Dockerfile), [docker/](docker/), [compose.yaml](compose.yaml),
  [.github/workflows/ci.yml](.github/workflows/ci.yml) — image builds and CI (GHCR push on `main` only; GitHub Actions currently does not run due to an account Actions billing block — see [docs/deployment.md](docs/deployment.md)).

## What is NOT tested

- **Real phone capture.** The microphone is simulated in tests; iOS records MP4, not WebM.
- **Real YouTube.** The publisher was tested only against a fake server; the Google API has
  never been called. No publish has ever happened.
- **Kubernetes / Tailnet.** The owner handles deployment; the renderer container needs
  unprivileged user namespaces on the cluster, which is untested there. The app, director,
  renderer, and database containers were run locally with Docker Compose on 2026-12-17/18,
  with spoken notes and real models.
- **GitHub Actions CI.** `.github/workflows/ci.yml` is defined and validated with `actionlint`,
  and the `attack` image stage was verified locally, but GitHub Actions has not executed
  remotely because the account's Actions billing is blocked.
- **Voices.** Nobody has listened to the default voice; pronunciation gaps are listed in
  [docs/research/README.md](docs/research/README.md).

See [AGENTS.md](AGENTS.md) for development rules, [docs/product-spec.md](docs/product-spec.md)
for product requirements and [docs/architecture.md](docs/architecture.md) for the working
architecture spec.
