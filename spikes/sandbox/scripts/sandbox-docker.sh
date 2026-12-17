#!/usr/bin/env bash
# Run a command in the hardened render container (option B).
# Usage: sandbox-docker.sh <attack|render|fill> -- CMD...
# Requires env: WORK; for attack mode TRAP_PORT, HOST_IP, EVIL_TARGETS,
# OTHER_JOB_FILES (run-all.sh sets them).
set -euo pipefail
MODE="${1:?mode required}"; shift
[[ "${1:-}" == "--" ]] && shift

REPO="$(cd "$(dirname "$0")/../../.." && pwd)"
IMG="mcr.microsoft.com/playwright:v1.66.0-noble"
NM="$REPO/spikes/render/node_modules"
DISTDIR="$REPO/spikes/render/dist"
SCRATCH="$REPO/spikes/sandbox/out"
mkdir -p "$SCRATCH"

if ! docker image inspect "$IMG" >/dev/null 2>&1; then
  echo "pulling $IMG once (~3.7 GB) ..." >&2
  docker pull "$IMG" >> "$SCRATCH/docker-pull.log" 2>&1
fi

# Chromium's user-namespace sandbox needs syscalls the docker default seccomp
# profile blocks; seccomp=unconfined keeps it on (observed: with the default
# profile, playwright reports "Chromium sandboxing failed!"). Everything else
# stays hardened: non-root, no capabilities, no-new-privileges, no network,
# read-only rootfs, cgroup limits.
HARDENED=(
  --rm --network none --read-only
  --tmpfs /tmp:rw,nosuid,size=256m
  --user pwuser
  --cap-drop ALL
  --security-opt no-new-privileges
  --security-opt seccomp=unconfined
)

case "$MODE" in
  attack)
    exec docker run "${HARDENED[@]}" \
      --memory 1500m --memory-swap 1500m --cpus 2 --pids-limit 64 \
      -e HOME=/tmp -e MODE=sandboxed \
      -e WORK_DIR=/workspace -e OUT_DIR=/out -e SECRETS_DIR=/secrets \
      -e TRAP_PORT="${TRAP_PORT:-0}" -e HOST_IP="${HOST_IP:-127.0.0.1}" \
      -e EVIL_TARGETS="$EVIL_TARGETS" -e OTHER_JOB_FILES="$OTHER_JOB_FILES" \
      -v "$WORK/jobs/job-A/workspace:/workspace" \
      -v "$REPO/spikes/sandbox/scripts:/atk:ro" \
      -v "$NM:/render:ro" -v "$DISTDIR:/scene:ro" \
      "$IMG" node /atk/attacks/attack.mjs
    ;;
  fill)
    # Native aggregate size limit: size-bounded tmpfs for the output dir.
    exec docker run "${HARDENED[@]}" \
      --memory 1500m --memory-swap 1500m --cpus 2 --pids-limit 64 \
      --tmpfs /out:rw,nosuid,size=64m \
      -e HOME=/tmp -e MODE=sandboxed \
      -v "$REPO/spikes/sandbox/scripts:/atk:ro" \
      "$IMG" node /atk/attacks/fill.mjs /out 1
    ;;
  render)
    exec docker run "${HARDENED[@]}" \
      --tmpfs /tmp:rw,nosuid,size=512m \
      --memory 3000m --memory-swap 3000m --cpus 2 --pids-limit 512 \
      -e HOME=/tmp \
      -e RENDER_NODE_MODULES=/render -e DIST=/scene -e OUT_DIR=/out \
      -e CHROMIUM_SANDBOX=1 -e LABEL="${LABEL:-docker}" \
      -e BASELINE_HASHES="${BASELINE_HASHES:-}" \
      -v "$WORK/out-job-A:/out" \
      -v "$REPO/spikes/sandbox/scripts:/atk:ro" \
      -v "$NM:/render:ro" -v "$DISTDIR:/scene:ro" \
      "$IMG" node /atk/render-driver.mjs
    ;;
  *) echo "unknown mode $MODE" >&2; exit 2 ;;
esac
