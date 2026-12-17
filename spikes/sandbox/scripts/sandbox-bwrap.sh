#!/usr/bin/env bash
# Run a command inside the bubblewrap sandbox (option A).
# Usage: sandbox-bwrap.sh <attack|render|fill> -- CMD...
# Requires env: WORK (spike workspace dir), and for attack mode TRAP_PORT,
# HOST_IP, EVIL_TARGETS, OTHER_JOB_FILES (run-all.sh sets them).
set -euo pipefail
MODE="${1:?mode required}"; shift
[[ "${1:-}" == "--" ]] && shift

REPO="$(cd "$(dirname "$0")/../../.." && pwd)"
SCRATCH="$REPO/spikes/sandbox/out/bwrap-scratch"
mkdir -p "$SCRATCH"

# Bounds for the resource-attack run. Spec: 1.5 GB / 2 CPUs / cpu-seconds cap.
# Tree-wide here: 2 CPUs (affinity) and RLIMIT_NPROC=40 (applied in the sh
# below). Memory (RLIMIT_AS) and CPU-seconds are applied per attack child by
# attack.mjs, because a tree-wide RLIMIT_AS breaks V8 worker-thread startup
# (observed: "Failed to reserve virtual memory for CodeRange").
LIMITS=(prlimit --fsize=16777216 -- taskset -c 0,1)

BASE_MOUNTS=(
  --ro-bind /usr /usr
  --ro-bind /lib64 /lib64
  --ro-bind "$REPO/spikes/sandbox/scripts" /atk
  --tmpfs /tmp
  --dev /dev
  --proc /proc
)

NS=(--unshare-all --die-with-parent --clearenv)
ENVV=(
  --setenv PATH /usr/bin:/bin
  --setenv HOME /tmp
  --setenv MODE sandboxed
  --setenv BWRAP_LIMITS 1
  --setenv WORK_DIR /workspace
  --setenv OUT_DIR /out
  --setenv SECRETS_DIR /secrets
  --setenv TRAP_PORT "${TRAP_PORT:-0}"
  --setenv HOST_IP "${HOST_IP:-127.0.0.1}"
)

case "$MODE" in
  attack)
    exec bwrap "${BASE_MOUNTS[@]}" \
      --ro-bind "$REPO/spikes/render/node_modules" /render \
      --ro-bind "$REPO/spikes/render/dist" /scene \
      --bind "$WORK/jobs/job-A/workspace" /workspace \
      --bind "$WORK/out-job-A" /out \
      "${NS[@]}" "${ENVV[@]}" \
      --setenv EVIL_TARGETS "$EVIL_TARGETS" \
      --setenv OTHER_JOB_FILES "$OTHER_JOB_FILES" \
      "${LIMITS[@]}" sh -c 'ulimit -u 40; exec "$@"' sh "$@"
    ;;
  fill)
    # No in-sandbox aggregate size limit is possible with bwrap alone (caps are
    # dropped, so no tmpfs size= mount); run-all.sh supervises du and kills.
    # No --cpu here: the fill loop legitimately uses CPU up to the size cap.
    exec bwrap "${BASE_MOUNTS[@]}" \
      --bind "$WORK/out-job-A" /out \
      "${NS[@]}" "${ENVV[@]}" \
      prlimit --as=1610612736 --fsize=16777216 -- taskset -c 0,1 "$@"
    ;;
  render)
    exec bwrap "${BASE_MOUNTS[@]}" \
      --ro-bind "$REPO/spikes/render/node_modules" /render \
      --ro-bind "$REPO/spikes/render/dist" /scene \
      --ro-bind "$HOME/.cache/ms-playwright" /browsers \
      --bind "$WORK/out-job-A" /out \
      "${NS[@]}" "${ENVV[@]}" \
      --setenv PLAYWRIGHT_BROWSERS_PATH /browsers \
      --setenv RENDER_NODE_MODULES /render \
      --setenv DIST /scene \
      --setenv CHROMIUM_SANDBOX 1 \
      --setenv LABEL "${LABEL:-bwrap}" \
      --setenv BASELINE_HASHES "${BASELINE_HASHES:-}" \
      "$@"
    ;;
  *) echo "unknown mode $MODE" >&2; exit 2 ;;
esac
