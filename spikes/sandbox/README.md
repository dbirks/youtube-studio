# Spike: sandbox for agent-written scene code

Compares two isolation mechanisms for running untrusted Three.js scene code
plus headless Chromium, with adversarial tests run first WITHOUT the sandbox
(to show each attack works) and then WITH it:

- **A — bubblewrap** (`sandbox-bwrap.sh`): user/PID/net/IPC/UTS namespaces,
  read-only binds, tmpfs `/tmp`, cleared environment, 2-CPU affinity,
  RLIMIT_NPROC / RLIMIT_AS / RLIMIT_CPU / RLIMIT_FSIZE on the attack children.
- **B — hardened container** (`sandbox-docker.sh`):
  `mcr.microsoft.com/playwright:v1.66.0-noble`, `--network none`, read-only
  rootfs, non-root `pwuser`, `--cap-drop ALL`, `no-new-privileges`,
  `--memory 1500m --cpus 2 --pids-limit 64`, Chromium sandbox on
  (requires `seccomp=unconfined`; the default profile blocks it — measured).

With no network, the render page is served from a static server **inside**
the sandbox (loopback only); Playwright route + CSP remain as defense in
depth. Both paths were exercised end-to-end (see the research note).

## Run everything

```sh
bash spikes/sandbox/scripts/run-all.sh
```

One command: sets up a synthetic workspace under `/tmp` (fake env var, fake
secret file, two fake job workspaces — no real secrets anywhere), starts a
fake trap HTTP server, runs attacks 1–7 in all three configurations, renders
the unmodified KV-cache scene (frames 45/150/300/440) in each and compares
SHA-256 of raw RGBA pixels against the spike-C report, then prints a
PASS/FAIL summary. Results land in `out/` (gitignored). Exit code 0 = every
expectation held.

## Files

| File | Role |
|---|---|
| `scripts/run-all.sh` | the single verification command |
| `scripts/sandbox-bwrap.sh` | bubblewrap wrapper (attack / render / fill modes) |
| `scripts/sandbox-docker.sh` | container wrapper (attack / render / fill modes) |
| `scripts/attacks/attack.mjs` | adversarial suite 1–6, mode-driven |
| `scripts/attacks/{flood,memhog,loop,fill,cpus-probe}.mjs` | attack children |
| `scripts/render-driver.mjs` | serves a scene bundle and hashes rendered frames |
| `scripts/lib/trap.mjs` | fake trap server (`trap-local-secret` body) |
| `scripts/lib/summarize.mjs` | PASS/FAIL summary from `out/*.json` |

Findings, what is NOT protected, host requirements and the Python worker
design: `docs/research/2026-12-16-spike-sandbox.md`.
