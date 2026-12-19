# Deployment: images, compose stack, CI

Status: implemented 2026-12-17, refreshed 2026-12-18 against current code;
verified locally on the owner's dev machine (Docker 29.10.1, Arch kernel 7.3.6,
unprivileged user namespaces enabled).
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

Probes: `GET /healthz` is the cheap liveness check (database `SELECT 1` + media-dir
write probe); `GET /readyz` additionally requires the database to be migrated to the
newest Alembic revision (`0012`, `backend/migrations/versions/0012_round_two_candidate_repair.py`)
and answers plain JSON (`{"status": "ready", "revision": "0012"}` or 503
`{"status": "not_ready", "problems": [...]}`). The 0009–0012 additions are 0009
(transcription failure), 0010 (settled stopped runs/projects), 0011 (plain research-stopped
lines), and 0012 (round-two candidate repair). The image HEALTHCHECK uses `/healthz`;
the compose `app` service uses `/readyz`. Default command serves API+frontend+worker
per `STUDIO_ROLES`; the director runs the same image with `command: ["studio", "worker"]`.

## Environment variables

All runtime configuration comes from environment variables (plus DB settings in `setting`
and defaults in `renderer/config.json`).

### App and director (`backend/src/studio/`)

| Name | Default | What it does | Service |
| --- | --- | --- | --- |
| `STUDIO_DATABASE_URL` | `postgresql+psycopg://studio:studio@127.0.0.1:55440/studio_capture` (compose: `@db:5432/studio`) | PostgreSQL DSN for API, Alembic, and director | `app`, `director` |
| `STUDIO_MEDIA_DIR` | `out/media` (image: `/data/media`) | Directory for stored captures, voice audio, and creative artifacts | `app`, `director` |
| `STUDIO_FRONTEND_DIR` | Unset (image: `/srv/studio/frontend`) | Built Vite SPA directory served by FastAPI; empty/unset disables SPA serving | `app` |
| `STUDIO_MIGRATIONS_DIR` | Unset (`./migrations`; image: `/opt/studio/migrations`) | Alembic migrations directory scanned by `GET /readyz` | `app` |
| `STUDIO_ALLOWED_ORIGINS` | `""` (compose: `http://127.0.0.1:8000,http://localhost:8000`) | Comma-separated `Origin` allowlist for mutating HTTP requests | `app` |
| `STUDIO_MAX_CHUNK_BYTES` | `5242880` (5 MiB) | Maximum upload size per audio capture chunk | `app` |
| `STUDIO_INTERRUPTED_AFTER_S` | `30` | Seconds without chunk activity before a recording is marked interrupted | `app` |
| `STUDIO_ROLES` | `api,worker` (image: `api`; compose `director`: `worker`) | Comma-separated process roles (`api`, `worker`, or `all`) for `studio serve` | `app`, `director` |
| `STUDIO_YOUTUBE_BASE_URL` | `""` | YouTube API base URL for `PublishRunner`; empty keeps uploads disabled | `app` |
| `STUDIO_HOST` | `127.0.0.1` (image: `0.0.0.0`) | HTTP bind address for `studio serve` | `app` |
| `STUDIO_PORT` | `8000` | HTTP bind port for `studio serve`, `HEALTHCHECK`, and compose `/readyz` | `app` |
| `STUDIO_SSE_HEARTBEAT_S` | `15.0` | Seconds between `: heartbeat` frames on `/api/events` | `app` |
| `STUDIO_INFERENCE_BASE_URL` | Unset (`None`) | OpenAI-compatible inference base URL; empty disables live inference unless set in DB `setting` | `app`, `director` |
| `LLMC_API_KEY` | Unset (`None`) | Bearer API key for the inference endpoint | `app`, `director` |
| `STUDIO_INFERENCE_API_KEY` | Unset (`None`) | Alternate env var alias for `LLMC_API_KEY` | `app`, `director` |
| `STUDIO_INFERENCE_TIMEOUT_S` | `300.0` | HTTP request timeout (seconds) for inference calls | `app`, `director` |
| `STUDIO_INFERENCE_CONNECT_TIMEOUT_S` | `10.0` | TCP connect timeout (seconds) for inference calls | `app`, `director` |
| `STUDIO_INFERENCE_MAX_RETRIES` | `3` | Maximum HTTP retries for transient inference errors | `app`, `director` |
| `STUDIO_TTS_MODEL` | `kokoro-82m` | Default TTS model for narration synthesis | `app`, `director` |
| `STUDIO_TTS_VOICE` | `af_heart` | Default TTS voice ID | `app`, `director` |
| `STUDIO_TTS_SAMPLE_RATE` | `24000` | Default TTS sample rate (Hz) | `app`, `director` |
| `STUDIO_TTS_PAUSE_S` | `0.3` | Silence inserted between synthesized narration segments (seconds) | `app`, `director` |
| `STUDIO_ASR_MODEL` | `qwen3-asr-1-7b` | Default ASR model for voice-note transcription | `app`, `director` |
| `STUDIO_ASR_WORD_MODEL` | `nemotron-3-5-asr-0-6b` | Default ASR model for word-level timestamps | `app`, `director` |
| `STUDIO_SKIP_MIGRATIONS` | `0` (compose `director`: `1`) | Set `1` to skip `alembic upgrade head` in `docker/entrypoint.sh` | `app`, `director` |
| `STUDIO_DBOS_SCHEMA` | `dbos_director` | PostgreSQL schema used for DBOS workflow state | `director` (worker) |
| `STUDIO_EXECUTOR_ID` | `director-<hostname>` (compose: `director`) | DBOS executor ID for startup workflow recovery; keep fixed across single-director restarts | `director` (worker) |
| `STUDIO_RECOVER_OTHER_EXECUTORS` | `true` (disabled only by `0`/`false`/`no`/`off`) | Re-enqueue `PENDING` workflows of dead executors whose advisory liveness lock is gone | `director` (worker) |
| `STUDIO_RENDER_SLOTS` | `1` (clamped 1–8) | Max concurrent videos in the scene and render stage (Postgres advisory lock per slot) | `director` (worker) |
| `STUDIO_RENDERER_WAITING_AFTER_S` | `120.0` | Seconds with no renderer activity before the status watcher reports "Waiting for the renderer"; it does not stop an active render | `director` (worker) |
| `STUDIO_RENDERER_QUIET_S` | `180.0` | No-progress budget after a render is picked up or shows activity; a quiet job fails as too slow | `director` (worker) |
| `STUDIO_RENDERER_HARD_CAP_S` | final `2700.0` (45 min), preview `900.0` (15 min) | Absolute cap for one render wait; progress can extend the wait only up to this cap | `director` (worker) |
| `STUDIO_RENDERER_SPOOL` | `<repo>/renderer/out/spool` (compose: `/data/spool`) | Shared spool directory (`in/` and `out/`) exchanged with `renderer` | `director` (worker) |
| `STUDIO_PRODUCTION_GATE_LOG` | Unset | Optional append-only audit log path for render-slot gate events | `director` (worker) |
| `STUDIO_CREATIVE_RENDERER_CONTRACT` | `<repo>/docs/contracts/renderer.md` (image: `/opt/studio/reference/renderer.md`) | Renderer kit contract file read by scene-writing prompts | `director` (worker) |
| `STUDIO_CREATIVE_DEMO_SCENE` | `<repo>/renderer/demos/find-one-row/scene.ts` (image: `/opt/studio/reference/example-scene.ts`) | Reference example scene read by scene-writing prompts | `director` (worker) |
| `STUDIO_CREATIVE_KIT_TYPES` | `<repo>/renderer/src/kit/types.ts` | Optional override path for kit TypeScript types (falls back to contract when absent) | `director` (worker) |
| `STUDIO_CREATIVE_WORK_DIR` | `<STUDIO_MEDIA_DIR>/creative` | Working directory for intermediate creative checkpoints and frames | `director` (worker) |
| `STUDIO_CREATIVE_SCRIPT_MODEL` | `qwen4-35b-a3b` | Model override for script writing and rewrites | `director` (worker) |
| `STUDIO_CREATIVE_SCENE_MODEL` | `qwen4-35b-a3b` | Model override for scene planning and coding | `director` (worker) |
| `STUDIO_CREATIVE_VISION_MODEL` | `qwen4-35b-a3b` | Model override for vision review steps (previews, judges, compare) | `director` (worker) |
| `STUDIO_CREATIVE_PREVIEW_DEADLINE_S` | `180` | Initial wait for the renderer to pick up a preview job (bounded by the quiet setting) | `director` (worker) |
| `STUDIO_CREATIVE_FINAL_DEADLINE_S` | `max(600, duration_s * 15)` | Initial wait for the renderer to pick up a final job; progress-aware waiting then applies | `director` (worker) |
| `STUDIO_CREATIVE_RENDER_POLL_S` | `0.5` | Spool polling interval (seconds) for creative render results | `director` (worker) |
| `STUDIO_CREATIVE_LINE_GRACE_S` | `90` | Grace window (seconds) waiting for extra scene lines after 2 valid lines finish | `director` (worker) |
| `STUDIO_CREATIVE_SCENE_EFFORT` | `none` | Reasoning effort setting for scene agents | `director` (worker) |
| `STUDIO_CREATIVE_REWRITE_EFFORT` | `none` | Reasoning effort setting for script rewrite agent | `director` (worker) |
| `STUDIO_SHEET_FONT` | `<repo>/renderer/node_modules/.../ibm-plex-sans-latin-600-normal.woff2` (or system fallback) | Font file path used when rendering preview contact sheets | `director` (worker) |

Test-only backend hooks (unset in production): `STUDIO_DIRECTOR_TEST_SETUP`,
`STUDIO_CREATIVE_TEST_SETUP`, `STUDIO_DIRECTOR_HOOK_DIR`, `STUDIO_DIRECTOR_PAUSE_STEP`,
`STUDIO_CREATIVE_HOOK_DIR`, `STUDIO_CREATIVE_PAUSE_STEP`.

Frontend e2e-only settings are `E2E_PORT` (use a specific preview port, or let Playwright
choose a free one) and `E2E_DB_SUFFIX` (the per-run database suffix set by global setup).
They are not application runtime settings.

### Renderer (`renderer/src/` and `docker/renderer-entrypoint.sh`)

| Name | Default | What it does | Service |
| --- | --- | --- | --- |
| `RENDERER_CONFIG` | `<renderer_root>/config.json` | JSON config file path for renderer limits and defaults | `renderer` |
| `RENDERER_LIMITS_JSON` | Unset | JSON object overriding numeric limits (`wall_timeout_ms`, `cpu_seconds`, `memory_mb`, etc.) | `renderer` |
| `RENDERER_SPOOL` | `out/spool` (image/compose: `/spool`) | Spool directory watched for `in/` jobs and `out/` results | `renderer` |
| `RENDERER_BROWSER_DIR` | `PLAYWRIGHT_BROWSERS_PATH` or `~/.cache/ms-playwright` (image/compose: `/ms-playwright`) | Directory containing Playwright Chromium binaries | `renderer` |
| `RENDERER_RUNTIME_DIR` | `<renderer_root>/build` | Compiled renderer runtime mounted read-only inside the sandbox | `renderer` |
| `RENDERER_BWRAP_PATH` | `bwrap` | Path to the `bubblewrap` executable | `renderer` |
| `RENDERER_NODE_PATH` | `/usr/bin/node` | Path to the Node executable run inside the sandbox | `renderer` |
| `STUDIO_PROFILE` | Unset (`1` enables) | Forwarded into sandbox worker to record per-stage frame timing stats | `renderer` |
| `STUDIO_PIXEL_SKIP` | Unset (`1` enables) | Forwarded into sandbox worker to enable pixel-based frame skipping | `renderer` |
| `STUDIO_NO_SKIP` | Unset (`1` enables) | Forwarded into sandbox worker to disable state-based frame skipping | `renderer` |

### Compose stack (`compose.yaml` / `docker/.env.example`)

| Name | Default | What it does | Service |
| --- | --- | --- | --- |
| `POSTGRES_USER` | `studio` | PostgreSQL user for `db` and DSN interpolation | `db`, `app`, `director` |
| `POSTGRES_PASSWORD` | `studio` (`change-me` in `docker/.env.example`) | PostgreSQL password for `db` and DSN interpolation | `db`, `app`, `director` |
| `POSTGRES_DB` | `studio` | PostgreSQL database name for `db` and DSN interpolation | `db`, `app`, `director` |
| `STUDIO_APP_PORT` | `8000` | Host port on `127.0.0.1` published to `app:8000` | `compose.yaml` (`app`) |

Notes on shared spool and worker durability:

- **Spool permissions**: `STUDIO_RENDERER_SPOOL` falls back to `renderer/out/spool` in a
  source checkout, which a separate `renderer` container never sees; compose sets
  `/data/spool` on `app` and `director`, and `/spool` (`RENDERER_SPOOL`) on `renderer`.
  `app`, `director`, and `renderer` must all be able to read/write the spool: run them
  with the same uid (`compose.yaml` runs `renderer` as `10001:10001`, matching the app
  image's `studio` user) or a shared group (`fsGroup: 10001` in Kubernetes). Seen
  2026-12-17: with `renderer` as `pwuser` (1001) the director could not write a cancel
  marker and no scene ever rendered.
- **Render slot gate**: `STUDIO_RENDER_SLOTS` (default `1`) caps how many videos may be
  in the scene and render stage at once via a Postgres advisory lock on the worker's
  connection (scripts and narration still run in parallel; waiting revisions show they
  wait for a render slot). `STUDIO_RENDERER_WAITING_AFTER_S` (default `120`) controls when
  an unanswered render job reports "Waiting for the renderer". Once a job is picked up,
  spool activity and heartbeats extend the wait: `STUDIO_RENDERER_QUIET_S` (default `180`)
  bounds a quiet stretch, while `STUDIO_RENDERER_HARD_CAP_S` is the absolute final/preview
  cap (45/15 minutes by default).
- **Executor recovery**: `STUDIO_EXECUTOR_ID` (default `director-<hostname>`; compose
  sets `director`) keeps DBOS startup recovery deterministic across restarts of a single
  director. As a backstop, `STUDIO_RECOVER_OTHER_EXECUTORS` (default `true`) re-enqueues
  `PENDING` workflows of dead executors whose session-level advisory lock is gone (DBOS
  3.8 has no heartbeat). Set it to `0` only when multiple directors share one database
  and must never reclaim each other's work.

### Kubernetes notes (owner-operated; nothing here touches cluster manifests)

- The director (worker role) must keep a **stable DBOS executor id**: set
  `STUDIO_EXECUTOR_ID` explicitly, or run it as a StatefulSet (each pod keeps
  its name/identity across restarts). A Deployment gives every restart a new
  pod hostname, and the default executor id (`director-<hostname>`) would
  change with it. Pending workflows of the old id are then only continued by
  `STUDIO_RECOVER_OTHER_EXECUTORS` (default `true`), which reclaims them when
  the old executor's liveness lock is gone; with recovery disabled, work
  enqueued under the old id would strand. Never run two directors that share
  an executor id, and do not run multiple directors on one database with
  recovery enabled unless you accept that a restarted director reclaims the
  pending work of any executor whose lock is gone (a network-partitioned
  executor can look dead).
- `livenessProbe`: `GET /healthz` - cheap, no migration scan; a failure means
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
- The image builds with `USER pwuser` (uid `1001`) by default, with spool at `/spool`
  (`RENDERER_SPOOL`, `RENDERER_BROWSER_DIR=/ms-playwright`). Because `app` and
  `director` run as `studio` (uid `10001` in `Dockerfile`), override the runtime user
  to `10001:10001` (as `compose.yaml` does) and match `fsGroup: 10001` on shared
  spool volumes so all three services share ownership. (`docker/renderer.Dockerfile`
  is the only renderer Dockerfile.)
- The entrypoint runs the bubblewrap preflight (the same `bwrap` invocation
  the renderer code uses) and **exits 1 with instructions if the sandbox does
  not work** — the renderer never runs scene code unprotected (ADR 0013).
- `docker/make-demo-job.mjs` is a verification helper only (creates one demo
  job in the spool); it is not part of the render path.
- The Dockerfile has a second build stage, `attack` (`FROM runtime`), that
  adds only `scripts/attack-in-image.mjs`. The last stage, `delivered`, is the
  runtime stage again, so a build without `--target` never ships the attack stage. `docker build --target attack` produces a verification image
  that runs the attack suite and one real render inside the image itself
  (below). CI builds it with `push: false` and runs it **before** anything is
  pushed to GHCR; a failed check stops the push.

### Verifying the delivered image (attack stage)

Build the attack stage (context: repo root; reuses the runtime layers):

```sh
docker build --target attack -t yts-attack:dev -f docker/renderer.Dockerfile .
```

Run it with **exactly** the security options `compose.yaml` gives the
`renderer` service (verified locally 2026-12-17; the suite and the render
then run inside the built image, as the delivered container would):

```sh
docker run --rm \
  --network none \
  --read-only \
  --tmpfs /tmp:size=768m \
  --cap-drop ALL \
  --security-opt seccomp=unconfined \
  --security-opt systempaths=unconfined \
  --security-opt no-new-privileges:true \
  --user pwuser \
  --memory 8g \
  --cpus 4 \
  --pids-limit 512 \
  -e RENDERER_BROWSER_DIR=/ms-playwright \
  yts-attack:dev
```

It runs, in order:

1. the bubblewrap preflight (same invocation as the entrypoint);
2. the full attack suite (`renderer/scripts/attack.mjs`, 41 hostile-scene
   checks) against the production renderer inside the image;
3. one real final-mode demo render (`bars-units`, 8 s, to MP4) through the
   spool, checked with `ffprobe` (h264 + aac, 30/1 fps, 8.0 s) and three
   sampled frames that must not be blank (raw-gray pixel stddev > 2).

It exits non-zero if any check fails. Scratch space is a few tens of MB, so
the 768 MiB `/tmp` tmpfs above is enough; no volume is needed (the compose
`spool` volume is a mount, not a security option).

### Container settings bubblewrap needs (measured, not just documented)

On this host, inside a Docker container, as the non-root `pwuser`:

| setting | why |
| --- | --- |
| host kernel with unprivileged user namespaces (`kernel.unprivileged_userns_clone=1`, `user.max_user_namespaces > 0`; Ubuntu 24.04+ hosts also `apparmor_restrict_unprivileged_userns=0`, and no AppArmor profile for `bwrap` that denies nested user namespaces, such as `bwrap-userns-restrict`) | bwrap `--unshare-all` creates user/PID/net/... namespaces |
| `security_opt: seccomp=unconfined` | Docker's default seccomp profile blocks namespace creation for the unprivileged caller (bwrap fails with "No permissions to create new namespace") and blocks the syscalls Chromium's nested sandbox needs (spike finding, ADR 0013) |
| `security_opt: systempaths=unconfined` | Docker masks paths under `/proc` by default. Masked submounts make the kernel refuse bwrap's fresh procfs mount inside the user namespace: `VFS: Mount too revealing` / EPERM (bubblewrap#738). The masks only guard host-observation paths; with no network, read-only rootfs and no capabilities this adds no meaningful exposure |
| `security_opt: apparmor=unconfined` | on hosts with AppArmor (Ubuntu, Debian) Docker's default profile forbids every mount, so bwrap fails with `Failed to make / slave: Permission denied` (seen on the GitHub runner, 2026-12-17). It removes one outer layer around the container; the bwrap sandbox, no capabilities, no network and the read-only root remain. No effect on hosts without AppArmor |
| no capabilities required | bwrap works under `cap_drop: ALL` + `no-new-privileges:true` once user namespaces are available (verified) |

Without these the renderer container refuses to start and prints the same
list (entrypoint preflight). A custom seccomp profile allowing exactly the
Chromium/bwrap syscalls would restore the default seccomp filter (the
untested follow-up named in ADR 0013).

### Kubernetes pod settings for the renderer (never run on Kubernetes)

**None of this has been run on a cluster.** It mirrors `compose.yaml`; the rules about `procMount`
and `hostUsers` come from the Kubernetes documentation (security context and user namespaces pages,
read 2026-12-17). Run the check below first.

The setting that is easy to miss is `procMount: Unmasked`. It is what `systempaths=unconfined` is in
Docker. Without it the sandbox cannot start; measured with the delivered image:
`bwrap: Can't mount proc on /newroot/proc: Operation not permitted`. Kubernetes accepts it only
together with `hostUsers: false`.

The node needs:

- Kubernetes with user namespaces for pods (stable since 1.36, earlier behind a feature gate), Linux
  6.3 or newer, containerd 2.0 or CRI-O 1.25, and runc 1.2 or crun 1.9;
- volumes on a file system with idmap support (ext4, xfs, btrfs, tmpfs, overlayfs). **NFS volumes
  cannot be mounted** in such a pod, so the spool shared with the director must not be NFS;
- unprivileged user namespaces. On Ubuntu 24.04 and newer:
  `sysctl kernel.apparmor_restrict_unprivileged_userns=0`;
- a namespace whose Pod Security level is `privileged`: `seccompProfile: Unconfined` is not allowed
  by `baseline` or `restricted`.

The `app`, `director`, and `renderer` pods all share the `studio-spool` PVC, so give
all three the same `runAsUser: 10001`, `runAsGroup: 10001`, and `fsGroup: 10001`
(matching the `studio` user in `Dockerfile` and `compose.yaml`).

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: studio-renderer
spec:
  hostUsers: false                    # required by procMount: Unmasked
  automountServiceAccountToken: false
  securityContext:
    runAsNonRoot: true
    runAsUser: 10001                  # match app/director (studio uid 10001) on studio-spool
    runAsGroup: 10001
    fsGroup: 10001
    seccompProfile: { type: Unconfined }    # Chromium's and bwrap's own namespaces
  containers:
    - name: renderer
      image: ghcr.io/<owner>/<repo>/studio-renderer:latest
      securityContext:
        procMount: Unmasked           # systempaths=unconfined in compose
        appArmorProfile: { type: Unconfined }
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities: { drop: ["ALL"] }
      resources:
        requests: { cpu: "4", memory: 4Gi }     # two renders at once need about 3.2 GiB
        limits: { cpu: "4", memory: 8Gi }
      volumeMounts:
        - { name: spool, mountPath: /spool }    # the same volume as the director
        - { name: tmp, mountPath: /tmp }
  volumes:
    - name: spool
      persistentVolumeClaim: { claimName: studio-spool }
    - name: tmp
      emptyDir: { medium: Memory, sizeLimit: 768Mi }
```

The renderer needs no network at all: add a NetworkPolicy that denies all ingress and egress. There
is no pod setting for `pids_limit: 512`; it is a setting of the kubelet.

Check a node before anything else. Save the pod above as `check.yaml` with these changes: remove the
spool volume and mount, set `restartPolicy: Never`, and give the container this command:

```yaml
      command:
        - sh
        - -c
        - >-
          bwrap --ro-bind /usr /usr --ro-bind-try /lib64 /lib64 --ro-bind-try /lib /lib
          --dev /dev --proc /proc --unshare-all --die-with-parent --clearenv /usr/bin/true
          && echo "OK: this node can run the renderer"
          || echo "NOT OK: this node blocks the sandbox, see the line above"
```

Then `kubectl apply -f check.yaml`, `kubectl logs studio-renderer`, `kubectl delete -f check.yaml`.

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
- `renderer`: the renderer image (`docker/renderer.Dockerfile`),
  `network_mode: none` (no network at all), `read_only: true` + tmpfs `/tmp`,
  `cap_drop: ALL`, the security options above, `user: "10001:10001"` (matching
  `app` and `director` `studio` uid), mem 8g / cpus 4 / pids 512 (two concurrent
  jobs need ~3.2 GiB; the sandbox pins each job to 2 CPUs).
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

A single workflow exists at `.github/workflows/ci.yml` (`permissions: contents: read`
at workflow level). **GitHub Actions currently does not run because the account's
Actions billing is blocked.** To run CI on GitHub, the owner needs to either raise the
Actions spending limit or make the repository public; no secrets are needed except the
built-in `GITHUB_TOKEN` (used only by `images` to push to GHCR on `main`).

Jobs defined in `.github/workflows/ci.yml`:

- **backend**: starts `postgres:18` on `127.0.0.1:55440` (reserving port `55440` via
  `sysctl`), installs `ffmpeg`, runs `uv sync --frozen`, migrates `studio_capture`,
  `studio_director`, and `studio_produce` via `alembic upgrade head`, then runs
  `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, and offline
  `uv run pytest -q -m "not live"` (live-inference tests never run).
- **frontend**: starts `postgres:18` on `55440`, runs `pnpm install --frozen-lockfile`,
  `pnpm typecheck` (`tsc --noEmit`), `pnpm lint` (`biome check .`), `pnpm test`
  (`vitest run`), and `pnpm build`, then installs `ffmpeg` and `backend/` dependencies
  (`uv sync --frozen`), creates the base `studio_e2e_capture` database, installs Playwright
  Chromium, and runs `pnpm exec playwright test` (mocked API and the real backend; no live
  endpoints). Playwright global setup creates and migrates run-suffixed database copies,
  the run chooses an `E2E_PORT` or a free preview port, and teardown drops only that run's
  databases; it does not reuse another run's server or schema.
- **renderer**: installs `bubblewrap`, `util-linux`, `ffmpeg`, and `fonts-dejavu-core`,
  disables Ubuntu's unprivileged-userns AppArmor restriction and unloads `*bwrap*`
  AppArmor profiles, copies `node` to `/usr/bin/node`, runs `pnpm install --frozen-lockfile`,
  installs Playwright Chromium, and runs `pnpm typecheck`, `pnpm lint`, `pnpm test`
  (real Chromium + ffmpeg inside bubblewrap), and `pnpm attack` (the 41-check
  hostile-scene suite against the production renderer on the runner itself).
- **images** (`needs: [backend, frontend, renderer]`): disables AppArmor userns
  restriction, builds `docker/renderer.Dockerfile --target attack` (`yts-attack:ci`,
  `push: false`, never tagged for GHCR) and runs it with the compose security options
  (`--user pwuser`, `--network none`, `--read-only`, `--cap-drop ALL`,
  `seccomp=unconfined`, `systempaths=unconfined`, `apparmor=unconfined`,
  `no-new-privileges:true`, `/tmp` tmpfs) to verify the attack suite and one demo render
  inside the built image. Then builds `Dockerfile` (`studio-app`) and
  `docker/renderer.Dockerfile --target delivered` (`studio-renderer`), pushing to GHCR
  (`ghcr.io/<repo>/studio-app`, `studio-renderer`) **only on `push` to `main`**, using
  the built-in `GITHUB_TOKEN` (`contents: read`, `packages: write`).
- All actions are pinned by full commit SHA with the version in a comment;
  versions were checked against the GitHub releases API on 2026-12-17.
  Workflows validated with actionlint 1.7.12.

## Verified locally (2026-12-17)

- Both images build (`yts-app:dev`, `yts-renderer:dev`).
- `yts-delivery` compose stack: `/healthz` → 200 `{"status":"ok"}`; frontend
  `index.html` and `/assets/*.js` served 200; alembic at `0003` at the time of that run
  (current migration head is `0012`); director worker started (DBOS); renderer preflight OK.
- Renderer container rendered the `bars-units` demo job end-to-end inside its
  bubblewrap sandbox with Chromium's own sandbox on: `state=done`, 240 frames,
  77.7 ms/frame, 0 layout problems, motion ok; ffprobe: h264 High 1080×1920
  yuv420p 30/1, 240 frames, 8.0 s, AAC 48 kHz.
- Renderer refuses to start without the sandbox settings (both failure modes
  observed: default seccomp → "No permissions to create new namespace";
  seccomp ok but default masked paths → "Can't mount proc ... Operation not
  permitted"), and the renderer code fails jobs with `sandbox_unavailable`
  rather than running unprotected (contract-tested in `renderer/`).
- Attack stage (`yts-attack:dev`, 2026-12-17): built with `--target attack`
  and run with exactly the compose security options above — bubblewrap
  preflight OK, attack suite 41/41 inside the image, demo render `state=done`
  (bars-units, 8 s final mode), ffprobe h264 1080×1920 30/1 + aac, three
  sampled frames not blank (stddev 42.0/46.9/50.0). 8/8 checks passed;
  image and containers removed afterwards.
- `actionlint` exit 0 on the workflow.

Not tested here: GitHub Actions run itself (no push from this task), GHCR
login/push, Kubernetes (the pod settings and the node-check command above
have never been run on a cluster), live inference endpoints.
