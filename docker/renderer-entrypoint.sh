#!/bin/sh
# Renderer entrypoint: refuse to start without a working bubblewrap sandbox
# (ADR 0013), then watch the spool directory. The renderer code preflights
# bwrap again before every job and fails with sandbox_unavailable instead of
# ever running scene code unprotected.
set -eu

BWRAP="${RENDERER_BWRAP_PATH:-bwrap}"

# Same preflight the renderer code runs: minimal namespace sandbox, true.
if ! "$BWRAP" \
  --ro-bind /usr /usr \
  --ro-bind-try /lib64 /lib64 \
  --ro-bind-try /lib /lib \
  --dev /dev \
  --proc /proc \
  --unshare-all \
  --die-with-parent \
  --clearenv \
  --setenv PATH /usr/bin:/bin \
  /usr/bin/true 2> /tmp/bwrap-preflight.err
then
  echo "[renderer] bubblewrap sandbox preflight FAILED:" >&2
  sed 's/^/  /' /tmp/bwrap-preflight.err >&2 || true
  cat >&2 <<'EOF'
[renderer] refusing to run without the sandbox (ADR 0013).
Required container settings (see docs/deployment.md):
  - host kernel with unprivileged user namespaces enabled
    (kernel.unprivileged_userns_clone=1 / user.max_user_namespaces > 0;
     on Ubuntu 24.04+ hosts also apparmor_restrict_unprivileged_userns=0)
  - security_opt: seccomp=unconfined (Docker's default seccomp profile
    blocks the syscalls Chromium's nested sandbox needs)
  - security_opt: systempaths=unconfined (Docker masks paths under /proc;
    masked submounts make the kernel refuse bwrap's fresh procfs mount:
    "VFS: Mount too revealing", bubblewrap#738)
  - security_opt: apparmor=unconfined (on Ubuntu/Debian hosts Docker's own
    AppArmor profile forbids bwrap's mounts: "Failed to make / slave")
  - no capabilities needed; bwrap is fine under cap_drop ALL and
    no-new-privileges when user namespaces are available
EOF
  exit 1
fi

echo "[renderer] bubblewrap sandbox preflight OK; watching ${RENDERER_SPOOL:-/spool}"
exec node build/cli.js --spool "${RENDERER_SPOOL:-/spool}" --watch
