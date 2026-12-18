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
`LLMC_API_KEY` (inference; empty disables),
`STUDIO_RENDERER_SPOOL` (the folder shared with the renderer service, which
watches `in/` and writes `out/`; compose sets `/data/spool`. Unset, it falls back to
`renderer/out/spool` of a source checkout, which a separate renderer container never sees). The app, the director and the renderer must be able to write
the spool: run them with the same uid (compose runs the renderer as `10001:10001`,
the app image's `studio` user) or give them a shared group (Kubernetes `fsGroup`)
with group-writable folders. Seen 2026-12-17: with the renderer as `pwuser` (1001)
the director could not write a cancel marker and no scene ever rendered. Wherever the worker role runs
(`STUDIO_ROLES` including `worker`, i.e. the `director` service), two production
settings apply (see `backend/src/studio/director/production_intake.py`):
`STUDIO_RENDER_SLOTS` (default `1`) caps how many videos may be in the scene
and render stage at a time - scripts and narration still run in parallel, and
waiting revisions say they wait for a render slot; `STUDIO_RENDERER_WAITING_AFTER_S`
(default `120`) is how long a submitted render job may sit unanswered before the
revision detail says "Waiting for the renderer" instead of staying silent. The
scene/render slot is a Postgres advisory lock held on the worker's connection,
so a killed worker releases it; DBOS recovery continues unfinished videos of
both kinds after a restart. Two more worker settings keep durable work alive
across restarts (see `backend/src/studio/director/intake.py`):
`STUDIO_EXECUTOR_ID` (default `director-<hostname>` when unset; compose sets
`director`) is the DBOS executor id. DBOS startup recovery continues pending
workflows only under the *same* executor id, so a single director must keep a
stable id across restarts - a container or Kubernetes pod whose name changes
every restart would otherwise strand its pending work with the old id. As a
backstop, `STUDIO_RECOVER_OTHER_EXECUTORS` (default `true`) makes a starting
director re-enqueue the PENDING workflows of executor ids that are no longer
alive: every worker holds a session-level advisory lock for its executor id
(the liveness signal; DBOS 3.8 has no heartbeat), and a lock a newcomer can
take means the executor died with its connection, so its pending work is
recovered (ENQUEUED work needs no recovery - any live worker dispatches it).
Set it to `0` only when several directors share one database and must never
take over each other's work; the price is that a restarted director with a new
executor id then strands its old pending work forever. Probes: `GET /healthz` is the
cheap liveness check (database `SELECT 1` + media-dir write probe); `GET
/readyz` additionally requires the database to be migrated to the newest
alembic revision and answers plain JSON (`{"status": "ready", "revision":
"0006"}` or 503 `{"status": "not_ready", "problems": [...]}`). The image
HEALTHCHECK uses `/healthz`; the compose `app` service uses `/readyz`. Default
command serves API+frontend+worker per `STUDIO_ROLES`; the director runs the
same image with `command: ["studio", "worker"]`.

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
- Runs as `pwuser` (uid 1001), spool at `/spool`
  (`RENDERER_SPOOL`, `RENDERER_BROWSER_DIR=/ms-playwright`).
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
    runAsUser: 1001                   # pwuser in the image
    runAsGroup: 1001
    fsGroup: 1001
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
  GitHub-hosted ubuntu runners do, but this was not verified from here), then
  `pnpm attack` — the 41-check hostile-scene suite against the production
  renderer on the runner itself.
- **images**: both images build on every push after the test jobs pass; push
  to GHCR (`ghcr.io/<repo>/studio-app`, `studio-renderer`) **only from
  `main`**, using `GITHUB_TOKEN` with `contents: read` + `packages: write`
  (write is needed only for the main-branch push). Before any push step, the
  job builds the renderer **attack stage** (`--target attack`, `push: false`,
  never tagged for GHCR) and runs it with the compose security options: the
  attack suite plus one real demo render (ffprobe + three non-blank frames)
  inside the built image. A failed check stops the job before the push steps
  run (ADR 0013).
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
