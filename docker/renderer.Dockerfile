# syntax=docker/dockerfile:1
# Renderer image (ADR 0013): Node + pinned Chromium (playwright 1.66.0 base)
# + ffmpeg + bubblewrap + fonts. Takes jobs from a spool directory and runs
# each one in its own bubblewrap sandbox. It refuses to start without a
# working sandbox (entrypoint preflight; the renderer code also fails every
# job with sandbox_unavailable rather than running scene code unprotected).
#
# Container settings bubblewrap needs (docs/deployment.md, measured):
#   - host kernel with unprivileged user namespaces enabled
#   - security_opt: seccomp=unconfined (Docker's default seccomp profile
#     blocks the syscalls Chromium's nested sandbox requires)
#   - security_opt: systempaths=unconfined (Docker masks paths under /proc;
#     the masks make the kernel refuse bwrap's fresh procfs mount inside the
#     user namespace: "VFS: Mount too revealing", bubblewrap#738)
#   - no capabilities are required; cap_drop ALL + no-new-privileges work
#
# Build context: repo root (BuildKit uses docker/renderer.Dockerfile.dockerignore).
FROM mcr.microsoft.com/playwright:v1.66.0-noble AS runtime

# bubblewrap: the sandbox boundary. util-linux: prlimit/taskset used by the
# sandbox. ffmpeg: final encode (the base image ships a playwright-internal
# ffmpeg but nothing on PATH). fonts: rasterization fallback for scene text.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      bubblewrap util-linux ffmpeg fonts-dejavu-core fonts-liberation \
 && rm -rf /var/lib/apt/lists/* \
 # The sandbox binds /usr, /lib64, /lib and the render dirs but NOT /etc
 # (the renderer code chooses these mounts). Debian/Ubuntu ship some
 # libraries under /usr/lib as symlinks through /etc/alternatives, which
 # would dangle inside the sandbox (ffmpeg died on libblas.so.3). Rewrite
 # any /etc-pointing symlink that resolves inside /usr into a relative
 # in-/usr link.
 && for l in $(find /usr/lib -type l); do \
      t=$(readlink "$l"); \
      case "$t" in /etc/*) real=$(readlink -f "$l") || continue; \
        ln -sfn "$(realpath --relative-to="$(dirname "$l")" "$real")" "$l" ;; \
      esac; \
    done \
 # The sandbox execs /usr/bin/node (hardcoded in the bwrap args); the base
 # image keeps Node at /usr/local/bin/node.
 && ln -s /usr/local/bin/node /usr/bin/node

WORKDIR /opt/renderer

# pnpm 12.23.0 standalone binary (same pnpm as the frontend lockfile).
RUN node -e "fetch('https://github.com/pnpm/pnpm/releases/download/v12.23.0/pnpm-linux-x64.tar.gz').then(async (r) => { if (!r.ok) throw new Error('pnpm download failed: HTTP ' + r.status); const fs = await import('node:fs'); fs.writeFileSync('/tmp/pnpm.tar.gz', Buffer.from(await r.arrayBuffer())); })" \
 && tar xzf /tmp/pnpm.tar.gz -C /usr/local/bin pnpm \
 && chmod +x /usr/local/bin/pnpm \
 && rm -f /tmp/pnpm.tar.gz

COPY renderer/package.json renderer/pnpm-lock.yaml ./
# Browsers come from the base image, not the installer.
ENV PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
RUN pnpm install --frozen-lockfile

COPY renderer/config.json renderer/tsconfig.json renderer/tsconfig.build.json renderer/biome.json ./
COPY renderer/scripts ./scripts
COPY renderer/src ./src
COPY renderer/demos ./demos
RUN pnpm build

COPY docker/renderer-entrypoint.sh docker/make-demo-job.mjs ./
RUN mkdir -p /spool/in /spool/out \
 && chown -R pwuser:pwuser /opt/renderer /spool

# Unprivileged user; bwrap works without capabilities given user namespaces.
USER pwuser
ENV RENDERER_SPOOL=/spool \
    RENDERER_BROWSER_DIR=/ms-playwright
ENTRYPOINT ["/opt/renderer/renderer-entrypoint.sh"]

# Attack/verification stage (ADR 0013): the delivered image is the runtime
# stage above, unchanged; this extra stage only adds the in-image attack
# entry point. Build and run it with exactly the compose.yaml renderer
# security options (docs/deployment.md):
#   docker build --target attack -t yts-attack:dev .
#   docker run --rm --network none --read-only --tmpfs /tmp:size=768m \
#     --cap-drop ALL --security-opt seccomp=unconfined \
#     --security-opt systempaths=unconfined \
#     --security-opt no-new-privileges:true --user pwuser \
#     --memory 8g --cpus 4 --pids-limit 512 \
#     -e RENDERER_BROWSER_DIR=/ms-playwright yts-attack:dev
# It runs the attack suite and one real demo render, and exits non-zero if
# any check fails. Never pushed from CI (push: false); the image job runs it
# before anything goes to GHCR.
FROM runtime AS attack
COPY renderer/scripts/attack-in-image.mjs scripts/
ENTRYPOINT ["node", "scripts/attack-in-image.mjs"]

# The delivered image. It is the last stage, so a build without --target (compose, CI)
# can never deliver the attack stage by mistake.
FROM runtime AS delivered
