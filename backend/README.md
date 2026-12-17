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