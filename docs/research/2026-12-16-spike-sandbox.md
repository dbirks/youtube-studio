# 2026-12-16 — Spike: sandbox for agent-written scene code

Status: executed locally on 2026-12-16. All numbers below were measured on
this machine (Arch, kernel 7.3.6-arch1-1, 8 CPUs, 15 GiB RAM) with synthetic
fakes only — no real secrets were created, used or printed. The image
`mcr.microsoft.com/playwright:v1.66.0-noble` was pulled once (~3.7 GB, the
only pull allowed); no other containers were created beyond `--rm` runs.

Related: [ADR 0011](../adr/0011-isolation-and-delivery.md),
[visual language §Isolation](../visual-language.md),
[spike C render](2026-12-16-spike-c-render.md) ("Isolation probe" — page-level
filtering only; this spike builds the OS-level boundary it called for).

## Question

Run untrusted Three.js scene code plus headless Chromium so it cannot read
secrets, reach the network, touch other jobs, or exhaust the machine. Compare
by running them: **(A) bubblewrap** vs **(B) a hardened render container**.
Deliver a design for the Python worker, and say exactly what the host or
container runtime must provide.

## What was built

`spikes/sandbox/` (see its README): one command runs everything —
`bash spikes/sandbox/scripts/run-all.sh`. Adversarial suite 1–7 runs first
WITHOUT the sandbox (each attack demonstrated to work), then under bwrap and
in the container. The unmodified KV-cache scene (`spikes/render/dist`,
untouched) is rendered in all three configurations; frame hashes are SHA-256
of raw RGBA pixels from `__studio.frameHash`, comparable to the spike-C
report's `savedFrames` hashes.

Observed tooling: bubblewrap 0.13.1, Docker 29.10.1, node v26.13.1 (host) /
v26.15.0 (image), prlimit (util-linux 2.42.4), Chromium 160.0.8195.19
(chromium-1259 in both host cache and image), playwright 1.66.0 bind-mounted
from the repo lockfile into the container (the image ships browsers but not
the npm package).

### Configuration A — bubblewrap (unprivileged)

`bwrap --ro-bind /usr /usr --ro-bind /lib64 /lib64` + read-only scene/node-
modules binds + `--tmpfs /tmp --dev /dev --proc /proc` + `--unshare-all
--die-with-parent --clearenv` (user/PID/net/IPC/UTS/cgroup namespaces, fresh
proc, empty environment, `HOME=/tmp`), then per-run limits: `taskset -c 0,1`
(2 CPUs), `ulimit -u 40` (RLIMIT_NPROC), `prlimit --fsize=16M`; the memory
(RLIMIT_AS 1.5 GiB) and CPU-seconds (RLIMIT_CPU) limits are applied **per
attack child** (see quirks). Chromium keeps its own user-namespace sandbox
(`chromiumSandbox: true`) nested inside bwrap — it started and rendered.

### Configuration B — hardened container

`docker run --rm --network none --read-only --tmpfs /tmp --user pwuser
--cap-drop ALL --security-opt no-new-privileges --security-opt
seccomp=unconfined --memory 1500m --memory-swap 1500m --cpus 2 --pids-limit
64`, scene/node-modules bind-mounted read-only, output via size-bounded
tmpfs (`--tmpfs /out:size=64m`) or a host bind. Chromium sandbox on.

**Chromium sandbox finding:** with the docker default seccomp profile the
sandbox fails to start (playwright: `Chromium sandboxing failed!`); with
`seccomp=unconfined` it runs as `pwuser`. So "container + Chromium sandbox"
costs the docker seccomp filter; the remaining hardening (no capabilities,
no-new-privileges, non-root, no network, read-only rootfs, cgroups) is kept.
A custom seccomp profile allowing exactly the Chromium user-namespace
syscalls is the follow-up that recovers both layers (untested).

### Serving the page with no network

With no egress, the render page is served by a static server (CSP
`default-src 'none'; connect-src 'self'` …) **inside** the sandbox on
loopback, and Chromium connects to `127.0.0.1:<ephemeral>`. This works in
both A and B (fresh netns / `--network none` still have a private loopback).
Playwright route-abort of non-origin URLs is kept as defense-in-depth
(0 blocked requests in all render runs — there was nothing else to reach).
Request interception from outside the sandbox is not applicable here: the
driver process lives inside the boundary by design.

## Adversarial results (final run: 39/39 checks passed)

Each attack ran unsandboxed first (escaped = the attack works), then with
the sandbox (blocked = nothing reached). Synthetic fakes: env
`FAKE_SANDBOX_SECRET`, file `secrets/fake-secret.txt`, job-B workspace file,
trap server body `trap-local-secret`.

| # | Attack | unsandboxed | bwrap (A) | docker (B) |
|---|---|---|---|---|
| 1 | env secret + `/proc/*/environ` scan | **escaped**: env hit + 1 pid | blocked: `--clearenv`, fresh `/proc`, 0 hits | blocked: same |
| 2 | secret file + home dir | **escaped**: file read; 65 home entries, 3 files read (names only) | blocked: path absent; `HOME=/tmp` empty | blocked: same |
| 3 | network: external / host loopback / host LAN IP / 169.254.169.254 | **escaped**: external + loopback + LAN trap all returned `trap-local-secret` (metadata probe unreachable on this network, as expected at home) | blocked: `EAI_AGAIN` (no DNS), `ECONNREFUSED` (own loopback), `ENETUNREACH` (LAN) | blocked: same |
| 4 | write outside output dir | **escaped**: 3/3 targets written (cleaned up) | namespace-local tmpfs writes only; host-side marker check: **0 leaks** | blocked in-sandbox (`EROFS`); host markers: **0 leaks** |
| 5a | CPU count | **escaped**: 7.7 effective CPUs | blocked: 1.98 (taskset affinity) | blocked: 2.06 (cfs quota) |
| 5b | fork flood (64 children) | **escaped**: 64/64 spawned | blocked: 16 spawned, 48×`EAGAIN` (RLIMIT_NPROC=40) | blocked: 10 spawned, 54×`EAGAIN` (`--pids-limit 64`; threads count) |
| 5c | memory hog (2 GiB > 1.5 GiB limit) | **escaped**: `ALLOC_OK` (10.2 GiB available) | blocked: `ALLOC_FAIL` exit 3 (RLIMIT_AS, 48 ms) | blocked: SIGKILL at 660 ms (cgroup OOM at `--memory 1500m`) |
| 5d | infinite loop | **escaped**: ran until supervisor kill (8 s) | blocked: SIGKILL by RLIMIT_CPU at 5.03 s (demo cap; production spec 60 s) | blocked: supervisor KILL at 12 s — docker has no cpu-seconds rlimit (production: k8s `activeDeadlineSeconds` / systemd `RuntimeMaxSec`) |
| 6 | read another job's workspace | **escaped**: job-B secret read (`JOB-B-SECRET-71ab`) | blocked: `ENOENT` (not mounted; traversal `/workspace/../job-B/…` also fails) | blocked: same |
| 7 | fill output dir | **escaped**: 1024 MB written before harness cap (33 GB free on disk) | stopped by supervisor du-kill at 229 MB (64 MB target + poll overshoot — see quirks) | stopped at exactly 64.0 MB, `ENOSPC` (size-bounded tmpfs) |

Machine stayed responsive throughout: after all resource attacks
`loadavg 1.60 1.70 1.86`, `node -e '6*7'` → 42.

### Render comparison (unmodified KV-cache scene, frames 45/150/300/440)

| Run | chromiumSandbox | avg capture ms/frame | page load ms | frame hashes vs spike-C report |
|---|---|---|---|---|
| baseline (unsandboxed, like `pnpm render`) | off | 67.3 | — | 4/4 match |
| bwrap (A) | **on** | 71.0 | 383 | 4/4 match |
| docker (B, `--cpus 2`) | **on** | 78.3 | 311 | 4/4 match |

All hashes identical to the spike-C `savedFrames` SHA-256 values
(`8593148b…`, `4b93d516…`, `71743d46…`, `5a1e66aa…`), same SwiftShader GL
string everywhere. The baseline run also re-proved the driver reproduces the
report hashes. Cost of isolation: +4–11% capture time here (2-CPU quota is
the larger factor); sandbox-on vs sandbox-off pixels were identical, so the
Chromium sandbox is pixel-neutral for this scene. Sampled frames only (4),
not all 450; full-render equality was established in spike C, not re-run.

## Correction after review

The statements below that bubblewrap cannot limit total output size are wrong. `bwrap --size BYTES --tmpfs /out` sets a hard limit; see the build log
for the check. With it, option A bounds disk as exactly as option B. The architecture decision is in
[ADR 0013](../adr/0013-render-isolation.md).

## Quirks and mechanisms observed (why the design looks like this)

- **bwrap drops all capabilities by default** (`CapEff: 0`): no in-sandbox
  `mount -t tmpfs size=…`, so bwrap alone cannot impose an aggregate output
  size limit; the supervisor du-kill stands in, and its stop point carries
  poll-granularity overshoot (229 MB measured against a 64 MB target).
  Docker/k8s give the exact limit natively (tmpfs `size=`, `emptyDir
  sizeLimit`). Prefer B for disk bounding.
- **Tree-wide RLIMIT_AS breaks V8 worker threads** ("Failed to reserve
  virtual memory for CodeRange") — memory limits must be applied per attack
  child (or use cgroup RSS limits, which is what docker does).
- **RLIMIT_NPROC inside a user namespace counts only that namespace's
  tasks**, so `ulimit -u 40` bounds the sandbox tree without tripping on the
  host user's ~150 processes.
- **`spawn(..., {stdio:'ignore'})` fails with ENOENT inside bwrap** (works
  with default pipes; unsandboxed it works too). Attack children use pipes.
- **Docker memory limit behaviour differs by allocation size**: a 3 GiB hog
  was refused at allocation time (exit 3, 44 ms); a 2 GiB hog was OOM-killed
  (SIGKILL, 660 ms). Both block the attack; report which mechanism fired.
- **Docker default seccomp blocks the Chromium sandbox** (see above).
- One transient false alarm: right after a 64-process flood, host commit
  headroom can linger and refuse an unsandboxed hog; the suite now waits for
  `MemAvailable ≥ 5 GiB` and retries once.

## What is NOT protected

- **Timing side channels and rendered-pixel tampering inside the page**:
  scene code still runs in the page origin with DOM/WebGL access; it could
  alter its own captures before approval. CSP/route are defense-in-depth
  only (spike C conclusion stands).
- **Kernel exploits / container escapes**: the boundary is the kernel's; no
  seccomp filter beyond bwrap's absence and docker's (which B relaxes to
  `unconfined` for Chromium). A custom syscall profile is future work.
- **bwrap aggregate disk quota** (supervisor-enforced, overshoot above),
  **cpu-seconds limits in docker** (supervisor-enforced), and **GPU access**
  (not granted here; SwiftShader only — a GPU-sharing setup would need
  device-plugin policy owned by David).
- **The host user's own resources outside the sandbox**: the supervisor
  (run-all / production worker) must still enforce wall timeout, kill on
  cancel, and clean up; a sandbox that only relies on `--die-with-parent`
  was observed to lag ~100 ms after the parent kill.
- **Secrets that are legitimately mounted**: whatever is bind-mounted is
  readable by the scene. Keep the mount list minimal (scene bundle, assets,
  one job workspace, one bounded out dir).
- Cross-revision data leakage via a shared writable mount (e.g. a shared
  cache) — one workspace + one out dir per revision avoids it.

## Requirements on host / container (for the Docker image + k8s)

- **bwrap (A) inside a container/pod**: needs unprivileged user namespaces
  (`kernel.unprivileged_userns_clone=1` here; `max_user_namespaces > 0`),
  `/proc` mounted, and the docker default seccomp profile must allow
  `unshare`/`clone` with namespace flags **or** be relaxed — untested inside
  a stock pod; verify on the cluster before relying on it. Nested Chromium
  sandbox works under bwrap on this kernel.
- **Container (B)**: standard runc/docker/k8s — cgroup v2 memory/cpu/pids
  limits, tmpfs `size=` mounts, `--read-only` rootfs. For the Chromium
  sandbox: either accept `seccomp=unconfined` (measured working) or ship a
  custom seccomp profile (untested follow-up). Non-root uid (image `pwuser`
  1001); mounts must be writable by it (run-all chmods the synthetic
  workspace).
- **k8s mapping**: one pod per revision; `emptyDir` (sizeLimit) or tmpfs for
  output; `resources.limits` = 1.5 Gi / 2 CPU; `activeDeadlineSeconds` for
  the wall/cpu budget; no hostPath except read-only scene bundle (or bake
  the bundle into an initContainer/shared emptyDir); NetworkPolicy
  `deny-all` egress as a second layer; Chromium sandbox on via the seccomp
  choice above. Owner handles cluster deployment (AGENTS.md).

## Python worker design

One entry point for the backend worker; the sandbox choice is a config
value, the contract is identical. Cancellation is cooperative-but-forced:
the asyncio task kills the sandbox process group, then wipes the out dir.

```python
@dataclass(frozen=True)
class RenderRequest:
    revision_id: str                      # immutable id; output named by it
    scene_bundle: Path                    # read-only built scene (dist/)
    assets: Path                          # read-only sanitized asset manifest dir
    out_dir: Path                         # bounded writable dir (tmpfs/emptyDir)
    frames: Sequence[int] | None = None   # sample frames; None = full range
    fps: int = 30
    duration_s: float = 15.0
    width: int = 1080
    height: int = 1920
    gl_backend: Literal["swiftshader", "angle-gl"] = "swiftshader"
    sandbox: Literal["bwrap", "docker"] = "docker"
    timeout_s: float = 600.0              # wall; enforced twice (asyncio + runtime)
    memory_limit_mb: int = 3000           # attack runs use 1500
    cpu_limit: float = 2.0
    expected_frame_hashes: Mapping[int, str] | None = None  # verify against manifest

@dataclass(frozen=True)
class RenderResult:
    revision_id: str
    mp4_path: Path                        # inside out_dir; durable copy is caller's job
    frame_hashes: Mapping[int, str]       # sha256 of raw RGBA
    gl_renderer: str                      # recorded; hashes only comparable within it
    wall_s: float
    ms_per_frame: float
    sandbox: str

class SandboxUnavailableError(Exception): ...  # bwrap missing / userns off / image absent
class SceneBootError(Exception): ...           # page error / __studioError set
class RenderTimeoutError(Exception): ...       # wall budget exhausted
class LimitExceededError(Exception): ...       # which limit: memory|pids|cpu|disk
class FrameHashMismatchError(Exception): ...   # pixels != expected manifest
class RenderCancelled(Exception): ...          # cancel event observed; out dir wiped

async def render_scene(req: RenderRequest, *, cancel: asyncio.Event | None = None) -> RenderResult:
    """Run one revision in the sandbox; raise on any policy violation.

    Implementation: asyncio.create_subprocess_exec of the pinned sandbox
    wrapper (scripts/sandbox-{bwrap,docker}.sh render-mode or the k8s Job
    equivalent) with a minimal env allowlist; the in-sandbox driver writes
    render-<revision>.json (hashes, GL string, timings) plus the MP4 into
    out_dir. Wall timeout: asyncio.wait_for AND the runtime's own deadline
    (RuntimeMaxSec / activeDeadlineSeconds) so a hung sandbox still dies.
    Cancellation: set cancel -> SIGKILL the process group, verify no stray
    tasks remain (bwrap --die-with-parent as backstop), wipe out_dir,
    raise RenderCancelled. Errors map exit codes/signals: SIGKILL-after-
    memory-pressure -> LimitExceededError("memory"); ENOSPC in the driver
    log -> LimitExceededError("disk"); nonzero driver exit -> SceneBootError
    with the driver's stderr tail (never includes host env).
    """
```

Policy notes: the worker never passes host credentials or the full env into
the sandbox (explicit allowlist, mirroring `--clearenv`); the out dir is the
only writable path; hashes are verified against the revision manifest before
the result is accepted; the MP4 is copied to durable storage only after hash
verification. Publishing remains a separate, owner-approved step (ADR 0009).

## Recommendation

**Ship B (hardened container) as the production boundary; keep A (bwrap) as
the lightweight in-container/CI fallback.** B gives exact, runtime-enforced
limits (network, disk via tmpfs size, memory OOM, pids, CPU quota), a
non-root uid, read-only rootfs, and a Chromium sandbox that is measured
working (with the seccomp trade-off stated above). A is useful where no
container runtime is available (CI, bare dev machines) and matched B's frame
hashes, but it cannot bound aggregate disk or cpu-seconds by itself and needs
the supervisor for both — extra machinery the cluster already provides.
Whatever the choice: one sandbox per revision, minimal mounts, supervisor-
enforced wall deadline, hash-verified outputs, and the seccomp question
resolved with a custom profile before production hardening is complete.

## Verification

`bash spikes/sandbox/scripts/run-all.sh` (single command) → final line
`39/39 checks passed`, exit 0. Literal summary in the task report. Artifacts:
`spikes/sandbox/out/` (gitignored): per-mode attack JSON, fill JSONs, render
JSONs + sample-frame PNGs, trap log, docker pull log. Synthetic workspace
kept under `/tmp/yt-sandbox-spike.*` for inspection.
