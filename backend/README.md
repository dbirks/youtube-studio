# Studio backend — durable voice capture

Server half of [docs/contracts/capture-api.md](../docs/contracts/capture-api.md): chunked,
idempotent, crash-safe voice uploads. An acknowledgement means the chunk file was written,
fsynced, atomically renamed, the directory fsynced, and the database row committed, in that
order. Losing audio is the worst failure this app can have; the tests prove recovery from a
`SIGKILL` mid-capture.

## Stack

Python 3.13 (uv), FastAPI, SQLAlchemy 2 async + psycopg 3, Alembic, Postgres.
ffmpeg on PATH for decoding/joining (never via a shell; always an argument list with a timeout).

## Setup

```sh
cd backend
uv sync --all-groups            # creates .venv, installs pinned deps from uv.lock
cp .env.example .env            # then edit; or just export STUDIO_* variables
```

Point `STUDIO_DATABASE_URL` at your database (development default:
`postgresql://studio:studio@127.0.0.1:55440/studio_capture`) and `STUDIO_MEDIA_DIR` at a
writable directory outside the source tree.

## Migrations

```sh
STUDIO_DATABASE_URL=postgresql+psycopg://studio:studio@127.0.0.1:55440/studio_capture \
  uv run alembic upgrade head
```

## Run

```sh
STUDIO_DATABASE_URL=... STUDIO_MEDIA_DIR=out/media uv run uvicorn --factory studio.app:create_app --port 8000
```

`GET /healthz` reports 200 `{"status":"ok"}` when the database and media dir are usable,
else 503.

## Test

The test suite needs the development database and ffmpeg; it generates its own webm/opus
fixtures at test time. Tables are truncated between tests; media goes to `tmp_path`.

```sh
cd backend
uv run ruff check . && uv run ruff format --check .
STUDIO_DATABASE_URL=postgresql+psycopg://studio:studio@127.0.0.1:55440/studio_capture uv run alembic upgrade head
STUDIO_DATABASE_URL=postgresql+psycopg://studio:studio@127.0.0.1:55440/studio_capture uv run pytest -q
```

One test (`tests/test_crash_recovery.py`) starts a real uvicorn process, uploads chunks,
`SIGKILL`s it by PID, restarts it, and verifies every acknowledged chunk byte-for-byte.

### Running several suites at once

Every pytest session creates and drops its own database (`studio_creative_t…`,
`studio_director_t…`, `studio_capture_t…`), so sessions never meet on data. They do
share one Postgres, though, so the offline suites keep their connection use small and
their waits patient:

- Each creative worker subprocess caps its DBOS system-database pool at 8
  (`sys_db_pool_size` in `tests/production_creative/worker_script.py`; DBOS otherwise
  defaults to 20 per process) and claims outbox rows through one pooled sync engine.
- The pytest side reuses one cached sync engine per database (8 + 8 overflow) and
  disposes per-test async engines after every test.
- Every spawned subprocess (workers, fake renderers) is tracked and reaped by an
  autouse fixture, so a failed test cannot leave pollers and pooled connections
  running into the next one.
- Durable-workflow waits (`wait_state`, `wait_outbox_state`,
  `wait_detail_contains`, pause markers) extend their deadline while the revision or
  outbox row keeps making progress and hard-cap at 4x, so a loaded host slows tests
  instead of failing them on a fixed 45–60 s budget.

The test Postgres must therefore run with `max_connections` well above the default
100: the development container (yts-pg, 127.0.0.1:55440) was raised to 300 on
2026-12-19 after two gates and several workers hit "sorry, too many clients
already", and CI starts `postgres:18 -c max_connections=300`. With the caps above,
three concurrent full-suite runs fit inside 300 connections with headroom (each suite
peaks well under 100: pools are lazy, and sequential test code holds one to a few
connections at a time). If a session is killed before its fixture teardown, its
per-session database survives; drop leftovers with
`DROP DATABASE studio_<suite>_t… WITH (FORCE)`.

## Layout

- `src/studio/config.py` — `STUDIO_*` settings.
- `src/studio/db.py`, `src/studio/models.py` — engine/session; `capture`, `capture_chunk`,
  `capture_event`, `transcription_job` tables.
- `src/studio/capture/storage.py` — durable chunk write (temp file, fsync, rename, fsync dir),
  per-segment assembly, ffmpeg join.
- `src/studio/capture/speech.py` — speech-level check on decoded PCM (`SPEECH_RMS_THRESHOLD`).
- `src/studio/capture/service.py` — all state logic; `routes.py` — HTTP only.
- `src/studio/app.py` — `create_app(settings)` factory, error envelope, origin check, `/healthz`.
- `migrations/` — Alembic (async env), `0001` initial schema.

## Durability notes

- Paths are built from server UUIDs and integer seq only, never client strings.
- Concurrent PUTs of the same seq serialize on a capture-row lock: one stored chunk, two 200s
  (same hash) or one 200 and one 409 (different hash). A committed file is never overwritten.
- A crash after rename but before commit leaves an orphan file; a retry replaces it and succeeds.
- Finalize locks the capture row, so a late chunk and finalize cannot interleave badly; a chunk
  arriving after finalize is rejected (`not_recording`) unless it is an identical duplicate.
- ffmpeg assembly runs without the row lock held (it can take seconds); the finalize decision
  transaction re-verifies state afterwards, so a chunk landing mid-assembly is still accounted for.
- If joining or analysis fails at finalize, raw chunks are kept, the capture finalizes as
  speech, and transcription is queued. A capture becomes `no_speech` only when the client
  reports zero speech *and* server analysis finds none.