/**
 * Real-server narration test (task verification): record a line with the
 * fake speech clip, the take appears, its word check finishes or says
 * plainly why not, the take can be chosen, and the choice survives a reload.
 *
 * Runs on the REAL server (no route mocking): database studio_narrate_ui_<run>
 * on 127.0.0.1:55440 (a per-run database, see e2e/real-db.ts), migrated and
 * seeded with tests.core.seed, `studio serve`
 * on a free port in 9000–9999, and a vite dev server proxying /api to it.
 * The microphone is the fake speech clip (e2e/capture-audio.ts), given to
 * this file's browser through file-level launchOptions; the desktop and
 * phone projects launch without one, so the phone project skips.
 */

import { type ChildProcess, execFileSync, spawn } from 'node:child_process';
import { mkdirSync } from 'node:fs';
import { createServer } from 'node:net';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, test } from '@playwright/test';
import { ensureCaptureAudio } from './capture-audio';
import { runDbName, runDbUrlSqlAlchemy } from './real-db';

const HERE = fileURLToPath(new URL('.', import.meta.url));
const FRONTEND_DIR = resolve(HERE, '..');
const BACKEND_DIR = resolve(FRONTEND_DIR, '..', 'backend');
const DB_NAME = runDbName('studio_narrate_ui');
const DB_URL_SQLALCHEMY = runDbUrlSqlAlchemy('studio_narrate_ui');
const MEDIA_DIR = resolve(FRONTEND_DIR, 'out', 'narrate-media');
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
  // This worker's range (the review-voice project owns 44000+).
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
        // The api role serves the routes; the narration word-check runner and
        // the finalize runner run in-process (as in e2e/capture-helpers.ts).
        // With no inference endpoint configured the word check says plainly
        // why it could not run, which this test accepts.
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

test('narration: a recorded line becomes a take, is checked or explained, and the choice survives reload', async ({
  page,
}, testInfo) => {
  testInfo.skip(
    testInfo.project.name !== 'desktop',
    'the fake microphone clip runs in the desktop project; phone skips',
  );
  testInfo.skip(speech === null, 'ffmpeg is missing; the fake speech clip cannot be built');

  const { backendUrl, viteUrl } = await ensureRealServers();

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

  await page.goto(`${viteUrl}/projects/${String(kv?.id)}/narrate`);
  await expect(page.getByTestId('narrate')).toBeVisible({ timeout: 30_000 });
  await page.evaluate(() => document.fonts.ready);
  // The teleprompter shows the seeded script line.
  await expect(page.getByTestId('narrate-line').first()).toContainText(
    'Real allocators reserve blocks.',
  );

  /* 1. Record the line with the fake speech clip. */
  const captureRequest = page.waitForRequest(
    (request) =>
      request.method() === 'POST' && /\/api\/captures$/.test(new URL(request.url()).pathname),
  );
  await page.getByTestId('narrate-record').click();
  await captureRequest;
  await expect(page.getByTestId('narrate-stop')).toBeVisible();
  await page.waitForTimeout(3_500);

  /* 2. Stop sends the recording; the screen posts it as the line's take. */
  const takeRequest = page.waitForRequest(
    (request) => request.method() === 'POST' && request.url().includes('/narration/takes'),
  );
  await page.getByTestId('narrate-stop').click();
  await takeRequest;
  await expect(page.getByTestId('narrate-take')).toBeVisible();
  // The server just stored the audio and measured it, so the take carries
  // its length as a timecode (the ~4 s clip reads 0:04), never
  // "length unknown" — that stays only for audio that cannot be measured.
  await expect(page.getByTestId('narrate-take-length').first()).toHaveText(/^\d+:\d\d$/);
  await expect(page.getByTestId('narrate-take').first()).not.toContainText('length unknown');

  /* 3. The word check finishes or says plainly why not (this server has no
        speech recognition configured, so "Could not be checked" is expected;
        a configured server may settle on "Matches the script" or "differ"). */
  const stateText = page.getByTestId('narrate-take-state').first();
  await expect(stateText, 'the check settles or explains itself').not.toContainText(
    'Checking the words…',
    { timeout: 90_000 },
  );
  await expect(stateText).toContainText(/Matches the script|words? differ|Could not be checked/);

  /* 4. Choose the take — even one that could not be checked. */
  const chooseRequest = page.waitForRequest(
    (request) => request.method() === 'POST' && request.url().includes('/narration/choose'),
  );
  await page.getByTestId('narrate-take-use').first().click();
  await chooseRequest;
  await expect(page.getByTestId('narrate-take-chosen').first()).toBeVisible();
  await expect(page.getByTestId('narrate-line').first()).toHaveAttribute('data-chosen', 'true');

  /* 5. Reload: the server is authoritative; the choice is still there. */
  await page.reload();
  await expect(page.getByTestId('narrate')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('narrate-take-chosen').first()).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId('narrate-line').first()).toHaveAttribute('data-chosen', 'true');
  await expect(page.getByTestId('narrate-build')).toBeEnabled();
  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'narrate-real-1440x900.png'),
  });
});
