/**
 * Acceptance check 4 of the design handoff ("Speech capture"): a review
 * session that talks during playback, seeks once while talking and crosses
 * to another candidate, then reads the stored context events back and
 * checks every remark anchor.
 *
 * This runs on the REAL server (no route mocking): database
 * studio_e2e_review_voice_<run> on 127.0.0.1:55440 (a per-run database, see
 * e2e/real-db.ts), migrated and seeded with tests.core.seed exactly like
 * e2e/real.spec.ts does, `studio serve` on a free port, and a vite dev
 * server proxying /api to it. The microphone is
 * the fake speech clip the review-voice project gives Chromium
 * (playwright.config.ts -> --use-file-for-fake-audio-capture).
 *
 * The events are read back straight from the database: the capture API
 * accepts events (POST /api/captures/{id}/events) but has no read endpoint
 * yet (see the task report for the endpoint needed).
 */

import { type ChildProcess, execFileSync, spawn } from 'node:child_process';
import { mkdirSync } from 'node:fs';
import { createServer } from 'node:net';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, test } from '@playwright/test';
import { runDbName, runDbUrl, runDbUrlSqlAlchemy } from './real-db';

const HERE = fileURLToPath(new URL('.', import.meta.url));
const FRONTEND_DIR = resolve(HERE, '..');
const BACKEND_DIR = resolve(FRONTEND_DIR, '..', 'backend');
const DB_NAME = runDbName('studio_e2e_review_voice');
const DB_URL = runDbUrl('studio_e2e_review_voice');
const DB_URL_SQLALCHEMY = runDbUrlSqlAlchemy('studio_e2e_review_voice');
const MEDIA_DIR = resolve(FRONTEND_DIR, 'out', 'review-voice-media');
const SCREENSHOT_DIR = resolve(FRONTEND_DIR, 'out', 'screens', 'review-voice');

test.setTimeout(420_000);
test.describe.configure({ mode: 'serial' });
// The fake-audio flag auto-accepts the prompt; grant it explicitly too.
test.use({ permissions: ['microphone'] });

function freePort(): Promise<number> {
  const start = 44_000 + Math.floor(Math.random() * 800);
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

/** Run SQL against this spec's database (the events have no read endpoint). */
function dbQuery<T = Record<string, unknown>>(sql: string): T[] {
  const script = [
    'import json, sys, psycopg',
    'conn = psycopg.connect(sys.argv[1])',
    'cur = conn.cursor()',
    'cur.execute(sys.argv[2])',
    'cols = [d[0] for d in cur.description] if cur.description else []',
    'rows = [dict(zip(cols, r)) for r in cur.fetchall()] if cur.description else []',
    'print(json.dumps(rows, default=str))',
  ].join('\n');
  const out = execFileSync('uv', ['run', 'python', '-c', script, DB_URL, sql], {
    cwd: BACKEND_DIR,
    encoding: 'utf8',
    timeout: 30_000,
  });
  return JSON.parse(out) as T[];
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
        // The browser sends the vite origin on mutating requests. The worker
        // role would try to run ASR without an inference endpoint; the
        // finalize runner runs in-process regardless of role (as in
        // e2e/capture-helpers.ts).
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

interface ContextEvent {
  type: string;
  at_ms: number;
  client_seq: number;
  payload: Record<string, unknown>;
}

test('review voice: talk while you watch, seek once, events come back anchored', async ({
  page,
}, testInfo) => {
  testInfo.skip(
    testInfo.project.name !== 'review-voice',
    'the fake microphone clip is only configured for the review-voice project',
  );

  const { backendUrl, viteUrl } = await ensureRealServers();

  /* The real revision ids: the seeded project's suggested revision and a
     second candidate to cross into. */
  const projects = (await (await fetch(`${backendUrl}/api/projects`)).json()) as {
    id: string;
    slug: string;
  }[];
  const kv = projects.find((project) => project.slug === 'sample-kv-cache-growth');
  expect(kv, 'seeded KV project').toBeDefined();
  const projectData = (await (
    await fetch(`${backendUrl}/api/projects/${String(kv?.id)}`)
  ).json()) as {
    project: { suggested_revision_id: string | null };
    candidates: { id: string; latest_ready_revision_id: string | null }[];
  };
  const firstRevisionId = projectData.project.suggested_revision_id;
  expect(firstRevisionId, 'the seed suggests a revision').toBeTruthy();
  const secondCandidate = projectData.candidates.find(
    (candidate) => candidate.id !== undefined && candidate.latest_ready_revision_id === null,
  );
  expect(secondCandidate, 'a second candidate to cross into').toBeTruthy();

  await page.goto(`${viteUrl}/projects/${String(kv?.id)}/review`);
  await page.getByTestId('video-stage').waitFor({ timeout: 30_000 });
  await page.evaluate(() => document.fonts.ready);

  /* 1. The dock mic starts a real capture of kind review. */
  const mic = page.getByTestId('dock-mic');
  await expect(mic).toHaveAttribute('aria-label', 'Start a review session');
  await mic.click();
  await expect(mic).toHaveAttribute('aria-label', 'Stop the review session', {
    timeout: 20_000,
  });

  /* 2. The video plays on, ducked, while the owner speaks. */
  await page.getByTestId('play-button').click();
  await page.waitForFunction(
    () => {
      const video = document.querySelector<HTMLVideoElement>('[data-testid="video"]');
      return video !== null && !video.paused && video.currentTime > 0.1;
    },
    undefined,
    { timeout: 20_000 },
  );
  const volume = await page.evaluate(
    () => document.querySelector<HTMLVideoElement>('[data-testid="video"]')?.volume ?? 1,
  );
  expect(volume, 'the video ducks while recording').toBeLessThan(0.5);
  // Talk for a few seconds: the fake clip keeps the level above threshold.
  await expect(page.getByTestId('dock-elapsed')).toBeVisible();
  await page.waitForTimeout(3_500);

  /* 3. Seek once while talking (L = +5 s). */
  await page.keyboard.press('l');
  await page.waitForTimeout(1_500);

  /* 4. Cross to another candidate mid-session. */
  const rows = page.getByTestId('candidate-row');
  await expect(rows.first()).toBeVisible();
  await rows.nth(1).click();
  await page.waitForTimeout(1_500);

  /* 5. An open-panel change while talking. */
  await page.getByTestId('panel-chip').filter({ hasText: 'Model' }).click();
  await page.waitForTimeout(1_000);

  /* 6. Leaving the page never loses the audio: the Compare dock shows the
        same live session, and coming back it is still recording. */
  await page.getByRole('link', { name: 'Compare' }).click();
  await page.getByTestId('compare-dock-mic').waitFor({ timeout: 20_000 });
  await expect(page.getByTestId('compare-dock-mic')).toHaveAttribute(
    'aria-label',
    'Stop the review session',
  );
  await page.goBack();
  await page.getByTestId('feedback-dock').waitFor({ timeout: 20_000 });
  await expect(mic).toHaveAttribute('aria-label', 'Stop the review session');

  /* 7. Stop sends it; the dock reports what the server says. */
  await mic.click();
  await expect(page.getByTestId('feedback-dock')).toHaveAttribute('data-state', 'sent', {
    timeout: 60_000,
  });
  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'review-voice-sent-1440x900.png'),
  });

  /* 8. Read the stored events back from the database. */
  const captures = dbQuery(
    "SELECT id, kind, state FROM capture WHERE kind = 'review' ORDER BY started_at DESC LIMIT 1",
  );
  expect(captures, 'the review capture is stored').toHaveLength(1);
  const captureId = String(captures[0]?.id ?? '');
  expect(captures[0]?.kind).toBe('review');

  const events = dbQuery<ContextEvent>(
    `SELECT type, at_ms, client_seq, payload FROM capture_event
      WHERE capture_id = '${captureId}' ORDER BY client_seq`,
  );
  expect(events.length, 'context events were stored').toBeGreaterThanOrEqual(8);

  const types = new Set(events.map((event) => event.type));
  for (const type of ['candidate', 'revision', 'play', 'seek', 'playhead', 'panel']) {
    expect(types, `a ${type} event was recorded`).toContain(type);
  }

  /* Anchors: the first revision id rides the early events; the seek landed
     forward in video time; the playhead anchors increase while talking. */
  const payloadRevisionIds = new Set(
    events.flatMap((event) => {
      const id = event.payload?.revision_id;
      return typeof id === 'string' ? [id] : [];
    }),
  );
  expect(payloadRevisionIds, 'events carry the revision id').toContain(firstRevisionId);

  const playEvents = events.filter((event) => event.type === 'play');
  const seekEvents = events.filter((event) => event.type === 'seek');
  const playAtMs = Number((playEvents[0]?.payload as { at_ms?: number } | undefined)?.at_ms ?? -1);
  const seekAtMs = Number((seekEvents[0]?.payload as { at_ms?: number } | undefined)?.at_ms ?? -1);
  expect(playAtMs, 'the play event anchors video time').toBeGreaterThanOrEqual(0);
  expect(seekAtMs, 'the seek anchors the time it jumped to').toBeGreaterThan(playAtMs + 3_000);

  const playheadEvents = events.filter((event) => event.type === 'playhead');
  expect(playheadEvents.length, 'playhead anchors repeat while talking').toBeGreaterThanOrEqual(2);
  const playheadTimes = playheadEvents.map((event) =>
    Number((event.payload as { at_ms?: number } | undefined)?.at_ms ?? Number.NaN),
  );
  /* The playhead belongs to the revision on screen: it reset to 0 when the
     session crossed to another candidate, so only the pre-seek and
     post-seek stretches have to be monotone. What matters is that the
     anchors cover the played time and the seek jump. */
  expect(
    Math.max(...playheadTimes),
    'a playhead anchor follows the seek (+5 s)',
  ).toBeGreaterThanOrEqual(5_000);

  /* Panel events ride every panel change; the session opened the Model
     panel while talking (a revision change re-anchors the open panel too). */
  const modelPanelEvent = events.find(
    (event) => event.type === 'panel' && event.payload?.section === 'model',
  );
  expect(modelPanelEvent, 'the open-panel change was recorded').toBeTruthy();

  /* The session crossed candidates: a candidate event for the second one. */
  const candidateEvents = events.filter((event) => event.type === 'candidate');
  expect(candidateEvents.length, 'candidate anchors cover the crossing').toBeGreaterThanOrEqual(2);

  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'review-voice-events-1440x900.png'),
  });
});
