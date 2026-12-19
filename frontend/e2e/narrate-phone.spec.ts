/**
 * Phone narration test: the narration screen at 390x844 with the fake
 * microphone — record a line, redo it, choose a take, leave the page and
 * come back: the choice is still there because the server is authoritative.
 *
 * Runs on the REAL server (no route mocking): database studio_narrate_phone_ui_<run>
 * on 127.0.0.1:55440 (a per-run database, see e2e/real-db.ts — so it never
 * collides with narrate-real.spec.ts within a run, nor with another run),
 * migrated and seeded with tests.core.seed, `studio serve` on a free port in
 * 9000–9999, and a vite dev server proxying /api to it. The microphone is
 * the fake speech clip (e2e/capture-audio.ts), given to this file's browser
 * through file-level
 * launchOptions; the desktop project skips because its browser launches
 * without the fake-audio flag.
 */

import { type ChildProcess, execFileSync, spawn } from 'node:child_process';
import { mkdirSync } from 'node:fs';
import { createServer } from 'node:net';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, test } from '@playwright/test';
import { ensureCaptureAudio } from './capture-audio';
import { PHONE_VIEWPORT } from './constants';
import { runDbName, runDbUrlSqlAlchemy } from './real-db';

const HERE = fileURLToPath(new URL('.', import.meta.url));
const FRONTEND_DIR = resolve(HERE, '..');
const BACKEND_DIR = resolve(FRONTEND_DIR, '..', 'backend');
const DB_NAME = runDbName('studio_narrate_phone_ui');
const DB_URL_SQLALCHEMY = runDbUrlSqlAlchemy('studio_narrate_phone_ui');
const MEDIA_DIR = resolve(FRONTEND_DIR, 'out', 'narrate-phone-media');
const SCREENSHOT_DIR = resolve(FRONTEND_DIR, 'out', 'screens');

test.setTimeout(300_000);
test.describe.configure({ mode: 'serial' });
// The fake-audio flag auto-accepts the prompt; grant it explicitly too.
test.use({ permissions: ['microphone'] });

let speech: string | null = null;
try {
  speech = ensureCaptureAudio().speech;
} catch {
  speech = null;
}

test.use({
  launchOptions: {
    args:
      speech === null
        ? []
        : [
            '--use-fake-device-for-media-stream',
            '--use-fake-ui-for-media-stream',
            `--use-file-for-fake-audio-capture=${speech}`,
            '--autoplay-policy=no-user-gesture-required',
          ],
  },
});

function freePort(): Promise<number> {
  // The shared e2e range; narrate-real picks from the same range but
  // freePort never hands out a port that is already bound.
  const start = 9_000 + Math.floor(Math.random() * 500);
  return new Promise((resolvePort, reject) => {
    const tryPort = (port: number): void => {
      if (port > 9_999) {
        reject(new Error('No free port found in 9000–9999'));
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
    await new Promise((r) => setTimeout(r, 400));
  }
  throw new Error(`Timed out waiting for ${url} (${lastError})`);
}

/** Create the e2e database, migrate it and seed it (fresh sample data). */
function prepareDatabase(): void {
  const env = {
    ...process.env,
    STUDIO_DATABASE_URL: DB_URL_SQLALCHEMY,
    STUDIO_MEDIA_DIR: MEDIA_DIR,
  };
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
        STUDIO_DATABASE_URL: DB_URL_SQLALCHEMY,
        STUDIO_MEDIA_DIR: MEDIA_DIR,
        // The api role serves the routes; the narration word-check runner
        // runs in-process. With no inference endpoint configured the word
        // check says plainly why it could not run, which this test accepts.
        STUDIO_ROLES: 'api',
        STUDIO_ALLOWED_ORIGINS: viteUrl,
      },
    },
  );
  await waitForUrl(`${backendUrl}/healthz`, 90_000);

  const vite = spawn(
    'pnpm',
    [
      'exec',
      'vite',
      '--host',
      '127.0.0.1',
      '--port',
      String(vitePort),
      '--strictPort',
      '--bypass-lock',
    ],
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
  for (const child of [servers.backend, servers.vite]) {
    try {
      if (child.pid !== undefined) process.kill(-child.pid, 'SIGTERM');
    } catch {
      // Already gone.
    }
  }
  servers = null;
});

const isCaptureCreate = (request: { method(): string; url(): string }): boolean =>
  request.method() === 'POST' && /\/api\/captures$/.test(new URL(request.url()).pathname);
const isTakePost = (request: { method(): string; url(): string }): boolean =>
  request.method() === 'POST' && request.url().includes('/narration/takes');
const isChoosePost = (request: { method(): string; url(): string }): boolean =>
  request.method() === 'POST' && request.url().includes('/narration/choose');

test('phone narration: record, redo, choose, leave and return at 390x844', async ({
  page,
}, testInfo) => {
  testInfo.skip(
    testInfo.project.name !== 'phone',
    'the fake microphone clip runs in the phone project; desktop skips',
  );
  testInfo.skip(speech === null, 'ffmpeg is missing; the fake speech clip cannot be built');

  const { backendUrl, viteUrl } = await ensureRealServers();
  await page.setViewportSize(PHONE_VIEWPORT);

  /* The seeded project's suggested revision: one script line. */
  const projects = (await (await fetch(`${backendUrl}/api/projects`)).json()) as {
    id: string;
    slug: string;
  }[];
  const kv = projects.find((project) => project.slug === 'sample-kv-cache-growth');
  expect(kv, 'seeded KV project').toBeDefined();
  const projectData = (await (
    await fetch(`${backendUrl}/api/projects/${String(kv?.id)}`)
  ).json()) as { project: { suggested_revision_id: string | null } };
  const revisionId = projectData.project.suggested_revision_id;
  expect(revisionId, 'the seed suggests a revision').toBeTruthy();
  const narrateUrl = `${viteUrl}/projects/${String(kv?.id)}/narrate`;

  await page.goto(narrateUrl);
  await expect(page.getByTestId('narrate')).toBeVisible({ timeout: 30_000 });
  await page.evaluate(() => document.fonts.ready);
  await expect(page.getByTestId('narrate-line').first()).toContainText(
    'Real allocators reserve blocks.',
  );

  /* 1. Record the line with the fake speech clip. */
  const captureRequest = page.waitForRequest(isCaptureCreate);
  await page.getByTestId('narrate-record').click();
  await captureRequest;
  await expect(page.getByTestId('narrate-stop')).toBeVisible();
  await page.waitForTimeout(2_500);
  const takeRequest = page.waitForRequest(isTakePost);
  await page.getByTestId('narrate-stop').click();
  await takeRequest;
  await expect(page.getByTestId('narrate-take')).toHaveCount(1);
  await expect(page.getByTestId('narrate-take').first()).toContainText('Take 1');
  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'narrate-phone-record-390x844.png'),
    fullPage: true,
  });

  /* 2. Redo: a second recording; the first take is kept below it. */
  const redo = page.getByTestId('narrate-redo');
  await expect(redo, 'redo is enabled once the line has a take').toBeEnabled();
  const captureRequest2 = page.waitForRequest(isCaptureCreate);
  await redo.click();
  await captureRequest2;
  await expect(page.getByTestId('narrate-stop')).toBeVisible();
  await page.waitForTimeout(2_500);
  const takeRequest2 = page.waitForRequest(isTakePost);
  await page.getByTestId('narrate-stop').click();
  await takeRequest2;
  await expect(page.getByTestId('narrate-take')).toHaveCount(2);
  await expect(page.getByTestId('narrate-take').first()).toContainText('Take 2');
  await expect(page.getByTestId('narrate-take').nth(1)).toContainText('Take 1');

  /* 3. Choose the newest take. */
  const chooseRequest = page.waitForRequest(isChoosePost);
  await page.getByTestId('narrate-take-use').first().click();
  await chooseRequest;
  await expect(page.getByTestId('narrate-take-chosen').first()).toBeVisible();
  await expect(page.getByTestId('narrate-line').first()).toHaveAttribute('data-chosen', 'true');

  /* 4. Leave the page and come back: the server is authoritative. */
  await page.goto(`${viteUrl}/`);
  await expect(page.getByTestId('phone-home')).toBeVisible({ timeout: 30_000 });
  await page.goto(narrateUrl);
  await expect(page.getByTestId('narrate')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('narrate-take-chosen').first()).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId('narrate-line').first()).toHaveAttribute('data-chosen', 'true');

  /* The phone layout never scrolls sideways. */
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, 'no horizontal scroll on the phone').toBeLessThanOrEqual(1);
  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'narrate-phone-chosen-390x844.png'),
    fullPage: true,
  });
});
