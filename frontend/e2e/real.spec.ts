/**
 * Real-server e2e (task: "make the finished screens right on real server
 * data"). No route mocking anywhere in this file.
 *
 * Starts the real stack once: database studio_e2e_real_<run> on
 * 127.0.0.1:55440 (a per-run database — created and migrated in the global
 * setup, re-checked here, seeded with tests.core.seed), `uv run studio serve`
 * on a free port, and a vite dev server proxying /api to it. Then walks
 * Home, Review, Compare, Versions
 * and Library at 1440x900 and 390x844 checking no console errors, no
 * failed requests and no horizontal scroll; plays the video; answers a
 * question card; opens a script hit at its time; restores a revision and
 * sees it listed; asks for a combined revision; and observes a live SSE
 * update after a change made from a second client.
 *
 * The spec runs once (desktop project); the phone viewport is switched
 * inside the test so the backend and vite are started exactly once.
 * Screenshots land in out/screens/real/. Mock data is never involved.
 */

import { type ChildProcess, execFileSync, spawn } from 'node:child_process';
import { mkdirSync } from 'node:fs';
import { createServer } from 'node:net';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, type Page, test } from '@playwright/test';
import { runContractCheck } from './contractCheck';
import { runDbName, runDbUrlSqlAlchemy } from './real-db';

/* No @types/node in this tsconfig: the ambient declarations in
 * e2e/capture-node.d.ts and e2e/fixtures/node-globals.d.ts describe the
 * node subset used here (the same subset the capture e2e helpers use). */
const HERE = fileURLToPath(new URL('.', import.meta.url));
const FRONTEND_DIR = resolve(HERE, '..');
const BACKEND_DIR = resolve(FRONTEND_DIR, '..', 'backend');
const DB_NAME = runDbName('studio_e2e_real');
const DATABASE_URL = runDbUrlSqlAlchemy('studio_e2e_real');
const MEDIA_DIR = resolve(FRONTEND_DIR, 'out', 'real-media');
const SCREENSHOT_DIR = resolve(FRONTEND_DIR, 'out', 'screens', 'real');
const DESKTOP = { width: 1440, height: 900 };
const PHONE = { width: 390, height: 844 };

test.setTimeout(420_000);
test.describe.configure({ mode: 'serial' });

function freePort(): Promise<number> {
  // Scan a range for a free port (the net Server type here exposes only
  // once/listen/close, as in e2e/capture-helpers.ts).
  const start = 42_000 + Math.floor(Math.random() * 800);
  return new Promise((resolvePort, reject) => {
    const tryPort = (port: number): void => {
      if (port > start + 800) {
        reject(new Error('No free port found'));
        return;
      }
      const server = createServer();
      server.once('error', () => tryPort(port + 1));
      server.once('listening', () => server.close(() => resolvePort(port)));
      server.listen(port, '127.0.0.1');
    };
    tryPort(start);
  });
}

async function waitForUrl(url: string, timeoutMs: number): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  let lastError = 'no response';
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url);
      if (response.status < 500) return;
      lastError = `status ${String(response.status)}`;
    } catch (error) {
      lastError = String(error);
    }
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
  throw new Error(`Timed out waiting for ${url} (${lastError})`);
}

/** Create the e2e database, migrate it and seed it (fresh sample data). */
function prepareDatabase(): void {
  const env = { ...process.env, STUDIO_DATABASE_URL: DATABASE_URL, STUDIO_MEDIA_DIR: MEDIA_DIR };
  const createDb = [
    'import psycopg',
    'try:',
    "    conn = psycopg.connect('postgresql://studio:studio@127.0.0.1:55440/postgres', autocommit=True)",
    `    conn.execute('CREATE DATABASE ${DB_NAME}')`,
    'except psycopg.errors.DuplicateDatabase:',
    '    pass',
  ].join('\n');
  execFileSync('uv', ['run', 'python', '-c', createDb], {
    cwd: BACKEND_DIR,
    env,
    timeout: 60_000,
    stdio: 'pipe',
  });
  execFileSync('uv', ['run', 'alembic', 'upgrade', 'head'], {
    cwd: BACKEND_DIR,
    env,
    timeout: 120_000,
    stdio: 'pipe',
  });
  // The seeder generates the sample clip and poster with ffmpeg (cached in
  // the media dir) and stops with a clear error when ffmpeg is missing.
  execFileSync('uv', ['run', 'python', '-m', 'tests.core.seed', '--reset'], {
    cwd: BACKEND_DIR,
    env,
    timeout: 120_000,
    stdio: 'pipe',
  });
}

interface RealServers {
  backend: ChildProcess;
  vite: ChildProcess;
  backendUrl: string;
  viteUrl: string;
}

let servers: RealServers | null = null;

async function ensureRealServers(): Promise<RealServers> {
  if (servers !== null) return servers;
  mkdirSync(MEDIA_DIR, { recursive: true });
  mkdirSync(SCREENSHOT_DIR, { recursive: true });
  prepareDatabase();

  const backendPort = await freePort();
  const vitePort = await freePort();
  const backendUrl = `http://127.0.0.1:${String(backendPort)}`;
  const viteUrl = `http://127.0.0.1:${String(vitePort)}`;

  const backend = spawn(
    'uv',
    ['run', 'studio', 'serve', '--host', '127.0.0.1', '--port', String(backendPort)],
    {
      cwd: BACKEND_DIR,
      detached: true,
      stdio: 'ignore',
      env: {
        ...process.env,
        STUDIO_DATABASE_URL: DATABASE_URL,
        STUDIO_MEDIA_DIR: MEDIA_DIR,
        // The browser sends the vite origin on mutating requests.
        STUDIO_ALLOWED_ORIGINS: viteUrl,
      },
    },
  );
  await waitForUrl(`${backendUrl}/healthz`, 90_000);

  const vite = spawn(
    'pnpm',
    ['exec', 'vite', '--host', '127.0.0.1', '--port', String(vitePort), '--strictPort'],
    {
      cwd: FRONTEND_DIR,
      detached: true,
      stdio: 'ignore',
      env: { ...process.env, VITE_BACKEND_URL: backendUrl },
    },
  );
  await waitForUrl(viteUrl, 90_000);

  servers = { backend, vite, backendUrl, viteUrl };
  return servers;
}

test.afterAll(() => {
  if (servers === null) return;
  // Detached spawns lead their own process groups (uv/pnpm wrappers included).
  for (const child of [servers.backend, servers.vite]) {
    try {
      if (child.pid !== undefined) process.kill(-child.pid, 'SIGTERM');
    } catch {
      // Already gone.
    }
  }
  servers = null;
});

/** Console errors and failed requests collected across the whole walk. */
interface WalkState {
  consoleErrors: string[];
  failedRequests: string[];
}

function watchPage(page: Page, state: WalkState): void {
  page.on('console', (message) => {
    // The location names the resource: a bare "Failed to load resource: 404" says nothing (seen once in a gate).
    if (message.type() === 'error') {
      state.consoleErrors.push(`${message.text()} (${message.location().url})`);
    }
  });
  page.on('pageerror', (error) => state.consoleErrors.push(String(error)));
  page.on('response', (response) => {
    const url = response.url();
    // The SSE stream is long-lived by design; a 4xx/5xx is not.
    if (response.status() >= 400 && !url.includes('/api/events')) {
      state.failedRequests.push(`${String(response.status())} ${url}`);
    }
  });
  page.on('requestfailed', (request) => {
    const url = request.url();
    // Aborts are normal here: navigation cancels in-flight queries and the
    // EventSource closes on unload. Everything else is a real failure.
    if (url.includes('/api/events')) return;
    const failure = request.failure();
    const text = typeof failure === 'string' ? failure : (failure?.errorText ?? '');
    if (text.includes('ERR_ABORTED')) return;
    state.failedRequests.push(`failed: ${url}`);
  });
}

async function expectClean(state: WalkState, where: string): Promise<void> {
  // One assertion, so a console 404 is reported with the failed request that caused it.
  expect(
    { console: state.consoleErrors, requests: state.failedRequests },
    `errors ${where}`,
  ).toEqual({
    console: [],
    requests: [],
  });
}

/** Navigate, wait for the screen, check no horizontal scroll, screenshot. */
async function walk(
  page: Page,
  url: string,
  viewport: { width: number; height: number },
  name: string,
  readySelector: string,
): Promise<void> {
  await page.setViewportSize(viewport);
  await page.goto(url);
  await page.locator(readySelector).first().waitFor({ state: 'visible', timeout: 30_000 });
  await page.evaluate(() => document.fonts.ready);
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, `horizontal overflow on ${name}`).toBeLessThanOrEqual(1);
  await page.screenshot({
    path: resolve(
      SCREENSHOT_DIR,
      `${name}-${String(viewport.width)}x${String(viewport.height)}.png`,
    ),
  });
}
test('real server: the finished screens on real server data', async ({ page }, testInfo) => {
  // The real stack starts once. The phone project skips this file; the
  // phone walk below covers 390x844 inside the desktop run.
  testInfo.skip(
    testInfo.project.name !== 'desktop',
    'the real backend and vite start once, in the desktop project',
  );

  const { backendUrl, viteUrl } = await ensureRealServers();
  const state: WalkState = { consoleErrors: [], failedRequests: [] };
  watchPage(page, state);

  const projects = (await (await fetch(`${backendUrl}/api/projects`)).json()) as {
    id: string;
    slug: string;
  }[];
  const kv = projects.find((project) => project.slug === 'sample-kv-cache-growth');
  expect(kv, 'seeded KV project').toBeDefined();
  const kvId = kv?.id ?? '';

  /* ---- Desktop walk: every finished screen on real data. ---- */
  await walk(page, `${viteUrl}/`, DESKTOP, 'home', '[data-testid="ready-card"]');
  // The sample-projects note shows once, above the content.
  await expect(page.getByText('Sample projects are shown for preview.')).toHaveCount(1);
  // The status line and the suggestion are separated by a full stop.
  await expect(page.locator('.ready-card__line')).toContainText(
    '3 videos ready, 1 in progress. Start with',
  );
  await walk(
    page,
    `${viteUrl}/projects/${kvId}/review`,
    DESKTOP,
    'review',
    '[data-testid="video-stage"]',
  );
  await walk(
    page,
    `${viteUrl}/projects/${kvId}/compare`,
    DESKTOP,
    'compare',
    '[data-testid="compare-video-a"]',
  );
  await walk(
    page,
    `${viteUrl}/projects/${kvId}/versions`,
    DESKTOP,
    'versions',
    '[data-testid="versions"]',
  );
  await walk(page, `${viteUrl}/library`, DESKTOP, 'library', '[data-testid="library"]');
  await expectClean(state, 'after the desktop walk');

  /* ---- A ready version whose video file is missing (usage review
     2026-12): Review, Compare and Versions say so and offer the
     remediation — never a black player. The seed gives the older ready
     revisions no video file; only the newest ready revision has one. ---- */
  const kvDetail = (await (await fetch(`${backendUrl}/api/projects/${kvId}`)).json()) as {
    candidates: { revisions: { id: string; state: string; ready_at: string | null }[] }[];
  };
  const readyRevisions = kvDetail.candidates
    .flatMap((candidate) => candidate.revisions)
    .filter((revision) => revision.state === 'ready');
  const oldestReady = [...readyRevisions].sort((a, b) =>
    (a.ready_at ?? '').localeCompare(b.ready_at ?? ''),
  )[0];
  expect(oldestReady, 'seeded ready revisions').toBeDefined();
  const oldestFull = (await (
    await fetch(`${backendUrl}/api/revisions/${oldestReady?.id ?? ''}`)
  ).json()) as { video_url: string | null };
  expect(oldestFull.video_url, 'the oldest ready revision has no video file').toBeNull();

  // Review: the notice replaces the black stage and offers "Make it again".
  await page.goto(`${viteUrl}/projects/${kvId}/review?revision=${oldestReady?.id ?? ''}`);
  const missingVideo = page.getByTestId('missing-video');
  await expect(missingVideo).toBeVisible({ timeout: 15_000 });
  await expect(missingVideo).toContainText('The video file of this version is missing.');
  await page.screenshot({ path: resolve(SCREENSHOT_DIR, 'review-missing-video-1440x900.png') });
  await page.getByTestId('missing-video-make-again').click();
  await expect(page.getByTestId('missing-video-asked')).toBeVisible({ timeout: 15_000 });

  // Compare: the other candidate's newest ready revision has no file either.
  await page.goto(`${viteUrl}/projects/${kvId}/compare`);
  await page.locator('[data-testid="compare-video-a"]').waitFor({ timeout: 30_000 });
  await expect(page.getByTestId('missing-video').first()).toBeVisible({ timeout: 15_000 });
  await page.screenshot({ path: resolve(SCREENSHOT_DIR, 'compare-missing-video-1440x900.png') });

  // Versions: selecting the file-less revision says so in the preview.
  await page.goto(`${viteUrl}/projects/${kvId}/versions`);
  await page.locator('[data-testid="versions"]').waitFor();
  await page.locator(`[data-revision-id="${oldestReady?.id ?? ''}"]`).click();
  await expect(page.getByTestId('versions-preview-no-video')).toContainText(
    'The video file of this version is missing.',
    { timeout: 15_000 },
  );
  await page.screenshot({ path: resolve(SCREENSHOT_DIR, 'versions-missing-video-1440x900.png') });

  /* ---- The video plays. ---- */
  await page.goto(`${viteUrl}/projects/${kvId}/review`);
  await page.getByTestId('video-stage').waitFor();
  await page.getByTestId('play-button').click();
  await page.waitForFunction(
    () => {
      const video = document.querySelector<HTMLVideoElement>('[data-testid="video"]');
      return video !== null && !video.paused && video.currentTime > 0.1;
    },
    undefined,
    { timeout: 20_000 },
  );
  await page.getByTestId('play-button').click(); // pause again
  await page.screenshot({ path: resolve(SCREENSHOT_DIR, 'review-playing-1440x900.png') });

  /* ---- Answer a question card. ---- */
  await page.goto(`${viteUrl}/`);
  await page.locator('[data-testid="ready-card"]').waitFor();
  const choice = page.getByRole('button', { name: 'INT4 weight-only' });
  await expect(choice).toBeVisible();
  await choice.click();
  // card.updated arrives over SSE; Home refetches and the answered card
  // (now in the conversation) is no longer interactive.
  await expect(choice).toBeDisabled({ timeout: 20_000 });
  await page.screenshot({ path: resolve(SCREENSHOT_DIR, 'home-card-answered-1440x900.png') });

  /* ---- Search a script hit and open Review at its time. ---- */
  await page.goto(`${viteUrl}/library`);
  await page.getByTestId('library-search').fill('allocators');
  const scriptHit = page.locator('[data-testid="library-hit"]', { hasText: 'Script' }).first();
  await expect(scriptHit).toBeVisible({ timeout: 15_000 });
  await scriptHit.click();
  await page.waitForURL(/\/projects\/[^/]+\/review\?/, { timeout: 15_000 });
  // The deep link lands on the cue time (12 s): picture and playhead agree.
  await expect(page.getByTestId('timecode')).toContainText('0:12', { timeout: 20_000 });
  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'review-at-script-hit-time-1440x900.png'),
  });

  /* ---- Restore an older revision and see it listed. ---- */
  await page.goto(`${viteUrl}/projects/${kvId}/versions`);
  await page.locator('[data-testid="versions"]').waitFor();
  const rowsBefore = await page.getByTestId('versions-row').count();
  // Rows are newest first; the second row is an older revision, so restore
  // is offered there (the newest revision has no restore).
  await page.locator('[data-testid="versions-row"]').nth(1).click();
  await expect(page.getByTestId('versions-restore')).toBeVisible();
  await page.getByTestId('versions-restore').click();
  await expect(page.getByTestId('versions-action-note')).toContainText('Restored as rev', {
    timeout: 20_000,
  });
  await expect(page.getByTestId('versions-row')).toHaveCount(rowsBefore + 1, { timeout: 20_000 });
  await page.screenshot({ path: resolve(SCREENSHOT_DIR, 'versions-restored-1440x900.png') });

  /* ---- Ask for a combined revision (two different candidates). ---- */
  await page.goto(`${viteUrl}/projects/${kvId}/compare`);
  /* Side A is the revision restored above. The seed's older revisions have
     no video file, so that column shows the missing-video notice instead of
     a player (usage review 2026-12); the candidate picker is the
     readiness signal for this section, not the player. */
  await page.getByTestId('compare-picker-a').waitFor({ timeout: 30_000 });
  const selectedCandidate = async (testId: string): Promise<string> =>
    page.locator(`[data-testid="${testId}"]`).evaluate((select) => {
      const option = (select as HTMLSelectElement).selectedOptions[0];
      return option === undefined ? '' : ((option.textContent ?? '').split(' · ')[0] ?? '');
    });
  const candidateA = await selectedCandidate('compare-picker-a');
  const candidateB = await selectedCandidate('compare-picker-b');
  expect(candidateA, 'Compare opens two different candidates').not.toBe(candidateB);
  await page.getByTestId('compare-combine-submit').click();
  await expect(page.getByTestId('compare-combine-working')).toBeVisible({ timeout: 20_000 });
  await expect(page.getByTestId('compare-combine-working')).toContainText('Combined revision');
  await page.screenshot({ path: resolve(SCREENSHOT_DIR, 'compare-combined-1440x900.png') });

  /* ---- A live SSE update after a change from a second client. ---- */
  await page.goto(`${viteUrl}/`);
  await page.locator('[data-testid="ready-card"]').waitFor();
  const workingRow = page
    .locator('[data-testid="working-row"]')
    .filter({ hasText: 'Sample: Render Where memory goes' });
  await expect(workingRow).toBeVisible();
  const clientB = await page.context().newPage();
  const stateB: WalkState = { consoleErrors: [], failedRequests: [] };
  watchPage(clientB, stateB);
  await clientB.goto(`${viteUrl}/`);
  const stopButton = clientB
    .locator('[data-testid="working-row"]')
    .filter({ hasText: 'Sample: Render Where memory goes' })
    .getByRole('button', { name: 'Stop' });
  await expect(stopButton).toBeVisible({ timeout: 20_000 });
  await stopButton.click();
  // Client A never acted: the task.updated event over SSE refetches Home and
  // the stopped task (no longer queued/running/failed) leaves Working now.
  await expect(workingRow).toHaveCount(0, { timeout: 30_000 });
  await page.screenshot({ path: resolve(SCREENSHOT_DIR, 'home-live-update-1440x900.png') });
  await clientB.close();
  await expectClean(state, 'after the interactions');
  await expectClean(stateB, 'second client');

  /* ---- Phone walk: the same five screens at 390x844. ---- */
  await walk(page, `${viteUrl}/`, PHONE, 'home-phone', '[data-testid="phone-ready"]');
  await walk(
    page,
    `${viteUrl}/projects/${kvId}/review`,
    PHONE,
    'review-phone',
    '[data-testid="phone-review"]',
  );
  /* ---- Phone review geometry (round 5, screens 20–23): the sheet opens
     small (about 240 px, content-driven) instead of the old expanded sheet
     that started at y≈486; it still reaches the bottom edge (the safe-area
     inset lives inside it) and the video still starts at the very top.
     The caption row says nothing before the first scene: the seeded scene
     starts at 12 s, so at t=0 there is no active scene. ---- */
  const sheetBox = await page.locator('.phone-sheet').boundingBox();
  const videoBox = await page.locator('.phone-review__video-box').boundingBox();
  expect(sheetBox, 'phone sheet').not.toBeNull();
  expect(videoBox, 'phone video box').not.toBeNull();
  expect((sheetBox?.y ?? 0) + (sheetBox?.height ?? 0)).toBeGreaterThanOrEqual(843);
  expect(videoBox?.y ?? 99).toBeLessThanOrEqual(1);
  expect(sheetBox?.y ?? 999).toBeGreaterThan(450);
  expect(sheetBox?.y ?? 999).toBeLessThan(700);
  await expect(page.getByTestId('phone-scene-label')).toHaveText('');
  await page.screenshot({ path: resolve(SCREENSHOT_DIR, 'review-phone-sheet-390x844.png') });
  await walk(
    page,
    `${viteUrl}/projects/${kvId}/compare`,
    PHONE,
    'compare-phone',
    /* Side A is the restored revision, which has no video file, so the
       column shows the missing-video notice; the picker is the readiness
       signal here (same reason as the desktop compare section above). */
    '[data-testid="compare-picker-a"]',
  );
  await walk(
    page,
    `${viteUrl}/projects/${kvId}/versions`,
    PHONE,
    'versions-phone',
    '[data-testid="versions"]',
  );
  await walk(page, `${viteUrl}/library`, PHONE, 'library-phone', '[data-testid="library"]');
  await expectClean(state, 'after the phone walk');
});

// biome-ignore lint/correctness/noEmptyPattern: playwright requires the first argument to destructure the fixtures object
test('real server: every typed GET endpoint matches frontend/src/api/types.ts', async ({}, testInfo) => {
  /* Task point 8: the real JSON of every typed GET endpoint, checked at
   * runtime against the client types (parsed from src/api/types.ts and the
   * guidance types in src/screens/settings/types.ts). Catches fields the
   * server omits or names differently, and nulls where the type demands a
   * value — the bugs behind "undefined · 0:31" and the black players. */
  testInfo.skip(
    testInfo.project.name !== 'desktop',
    'the real backend starts once, in the desktop project',
  );
  const { backendUrl } = await ensureRealServers();
  const problems = await runContractCheck(backendUrl);
  expect(problems, 'the real JSON must match the client types').toEqual([]);
});
