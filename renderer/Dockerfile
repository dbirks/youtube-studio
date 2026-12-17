# Deployment starting point for the renderer role (NOT built or tested in this task).
# The owner handles Kubernetes; see docs/adr/0013-render-isolation.md and docs/contracts/renderer.md.
FROM mcr.microsoft.com/playwright:v1.66.0-noble
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN apt-get update \
 && apt-get install -y --no-install-recommends bubblewrap util-linux \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/renderer
COPY package.json pnpm-lock.yaml ./
RUN corepack enable \
 && PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 pnpm install --frozen-lockfile
COPY config.json tsconfig.json tsconfig.build.json biome.json ./
COPY scripts ./scripts
COPY src ./src
COPY demos ./demos
COPY tests ./tests
RUN pnpm build
ENV RENDERER_SPOOL=/spool \
    RENDERER_BROWSER_DIR=/ms-playwright
ENTRYPOINT ["node", "build/cli.js", "--spool", "/spool", "--watch"]
