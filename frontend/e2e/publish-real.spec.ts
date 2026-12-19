/**
 * Publish pages against the REAL server (no route mocking).
 *
 * The real backend (`studio serve`, database studio_publish_ui_<run> on
 * 127.0.0.1:55440 — a per-run database, see e2e/real-db.ts — seeded with
 * tests.core.seed: a ready revision with a
 * real 1080x1920 MP4, SRT/VTT captions and a poster) plus the fake YouTube
 * from backend/tests/publish/fake_youtube.py, started by this file as a
 * loopback subprocess. Absolute rule: nothing here contacts a real Google
 * or YouTube address — STUDIO_YOUTUBE_BASE_URL only ever points at the
 * fake, and the publisher client refuses every other host. The "Watch on
 * YouTube" href is asserted as a string and never clicked.
 *
 * Covered: the server's page fields vs the frontend types; the draft
 * surviving a reload; approve (double-click and two tabs -> one video);
 * the upload running to the end with the fake holding exactly one video
 * with the right fields; an edit after approval saying the approval is
 * gone; an edit during an upload showing the server's warning; the fake's
 * faults giving a plain-words failure with Resume only when can_resume;
 * the mid-run retry shape saying "Trying again at …"; the no-upload-address
 * state (the normal state today) saying so before any click with working
 * MP4/captions downloads; the test-mode label; and the DOM measured
 * against the design at 1440x900 and 390x844. Screenshots into
 * out/screens/, named with the spec and the viewport size.
 */

import { type ChildProcess, execFileSync, spawn } from 'node:child_process';
import { mkdirSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, type Page, test } from '@playwright/test';
import { runDbName, runDbUrl, runDbUrlSqlAlchemy } from './real-db';

const HERE = fileURLToPath(new URL('.', import.meta.url));
const FRONTEND_DIR = resolve(HERE, '..');
const BACKEND_DIR = resolve(FRONTEND_DIR, '..', 'backend');
const FAKE_DIR = resolve(BACKEND_DIR, 'tests', 'publish');
const DB_NAME = runDbName('studio_publish_ui');
const DB_URL = runDbUrl('studio_publish_ui');
const DB_URL_SQLALCHEMY = runDbUrlSqlAlchemy('studio_publish_ui');
const MEDIA_DIR = resolve(FRONTEND_DIR, 'out', 'publish-media');
const SCREENSHOT_DIR = resolve(FRONTEND_DIR, 'out', 'screens');
/** The fake's token shape: fake-<channel>-<scopes>; the channel matches the seed. */
const FAKE_TOKEN = 'fake-UC_SAMPLE-youtube,youtube.upload,youtube.force-ssl';
const FOOTER = '— Sample footer —';

const DESKTOP = { width: 1440, height: 900 };
const PHONE = { width: 390, height: 844 };

test.setTimeout(600_000);
test.describe.configure({ mode: 'serial' });

/* ---------- server-side shapes (what the real server sends) ---------- */

interface ServerFields {
  title: string;
  description: string;
  tags: string[];
  category_id: string;
  language: string;
  channel_id: string;
  privacy: string;
  publish_at: string | null;
  playlist_ids: string[];
  contains_synthetic_media: boolean;
}

interface ServerOperation {
  state: string;
  progress: number | null;
  unfinished_step: string | null;
  error: string | null;
  youtube_url: string | null;
  can_resume: boolean;
  warning: string | null;
  will_retry: boolean;
  retry_at: string | null;
}

interface ServerPage {
  revision: {
    id: string;
    number: number;
    title: string;
    state: string;
    duration_ms: number | null;
    video_url: string | null;
    poster_url: string | null;
    srt_url: string | null;
    render_sha256: string | null;
  };
  fields: ServerFields;
  final_description: string;
  intent_digest: string;
  checks: { code: string; label: string; status: string; detail: string }[];
  problems: { field: string; text: string }[];
  channel: { id: string; title: string; connected: boolean; test_mode: boolean } | null;
  playlists: { id: string; title: string }[];
  approval: { approved_at: string; intent_digest: string; current: boolean } | null;
  earlier_uploads: { title: string; youtube_url: string; at: string }[];
  operation: ServerOperation | null;
  approval_cleared: boolean;
}

interface FakeVideo {
  id: string;
  channel_id: string;
  privacy: string;
  snippet: { title: string; description: string; tags: string[]; categoryId: string };
  publish_at: string | null;
  // The fake stores contains_synthetic but /__test/state never exposes it
  // (the real videos.list never returns it either), so the page-level
  // synthetic-media checkbox is what this spec verifies.
}

interface FakeState {
  clock: number;
  video_count: number;
  videos: Record<string, FakeVideo>;
  sessions: { id: string; total: number; received: number; completed: boolean }[];
  captions: { id: string; video_id: string; language: string; name: string }[];
  playlist_items: { id: string; playlist_id: string; video_id: string }[];
  playlists: string[];
}

/* ---------- process and database helpers ---------- */

/** Ensure the channel is configured; the PUT is idempotent. */
async function ensureChannel(revisionId: string): Promise<void> {
  await putChannel(FAKE_TOKEN, {
    channel_title: 'Sample Channel',
    description_footer: FOOTER,
    default_playlists: ['pl1', 'pl2'],
  });
  // The PUT and the page load are separate requests; wait until the page
  // reads the channel as connected so the approve button is guaranteed.
  await pollUntil(
    async () => (await fetchPage(revisionId)).channel?.connected === true,
    10_000,
    'the channel to read as connected',
  );
}

/**
 * Make approvals runnable: the upload address must point at the loopback
 * fake (restart the servers if it does not) and the channel must be
 * configured. Idempotent, so a full serial run only pays for the first call.
 */
async function ensureApprovable(revisionId: string): Promise<void> {
  if (servers === null || servers.youtubeBaseUrl === null) {
    await stopServers();
    await startServers(fake?.baseUrl ?? null);
  }
  await ensureChannel(revisionId);
}

/** Poll a condition until it holds or the deadline passes. */
async function pollUntil(
  check: () => Promise<boolean>,
  timeoutMs: number,
  what: string,
): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await check()) return;
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  throw new Error(`Timed out waiting for ${what}.`);
}

function freePort(): Promise<number> {
  const start = 9_000 + Math.floor(Math.random() * 900);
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
    timeout: 180_000,
    stdio: 'pipe',
  });
}

/** Start the fake YouTube as a subprocess on a chosen loopback port. */
async function startFakeYoutube(): Promise<{ proc: ChildProcess; baseUrl: string }> {
  const port = await freePort();
  const baseUrl = `http://127.0.0.1:${String(port)}`;
  // The helper imports the repo's own fake (loopback only) and binds the
  // port this spec chose; paths are computed at runtime, never hardcoded
  // from this machine. The port is known upfront, so nothing is read back.
  const code = [
    'import sys, threading, time',
    `sys.path.insert(0, ${JSON.stringify(FAKE_DIR)})`,
    'import fake_youtube',
    'from fake_youtube import FakeYouTube',
    'fake = FakeYouTube()',
    'fake._server = fake_youtube._Server(("127.0.0.1", int(sys.argv[1])), fake_youtube._Handler)',
    'fake._server.fake = fake',
    'fake._server.daemon_threads = True',
    'fake._thread = threading.Thread(target=fake._server.serve_forever, daemon=True)',
    'fake._thread.start()',
    'try:',
    '    while True:',
    '        time.sleep(30)',
    'except KeyboardInterrupt:',
    '    pass',
  ].join('\n');
  const proc = spawn('uv', ['run', 'python', '-c', code, String(port)], {
    cwd: BACKEND_DIR,
    detached: true,
    stdio: 'ignore',
  });
  // The fake answers 501 for unknown routes, so readiness uses its state
  // endpoint (200 once the server accepts connections).
  await waitForUrl(`${baseUrl}/__test/state`, 90_000);
  // The fake rejects unknown playlists; the channel defaults target pl1/pl2.
  const seedResponse = await fetch(`${baseUrl}/__test/seed`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ playlists: ['pl1', 'pl2'] }),
  });
  expect(seedResponse.ok).toBe(true);
  return { proc, baseUrl };
}

interface RealServers {
  backend: ChildProcess;
  vite: ChildProcess;
  backendUrl: string;
  viteUrl: string;
  youtubeBaseUrl: string | null;
}

let servers: RealServers | null = null;

/** Start `studio serve` (with or without an upload address) and vite. */
async function startServers(youtubeBaseUrl: string | null): Promise<RealServers> {
  mkdirSync(MEDIA_DIR, { recursive: true });
  mkdirSync(SCREENSHOT_DIR, { recursive: true });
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
        // The api role serves the routes; the publish runner runs in-process.
        STUDIO_ROLES: 'api',
        STUDIO_ALLOWED_ORIGINS: viteUrl,
        // The upload address: the loopback fake, or nothing (the normal
        // state today). Never a real Google/YouTube address.
        ...(youtubeBaseUrl === null ? {} : { STUDIO_YOUTUBE_BASE_URL: youtubeBaseUrl }),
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
  servers = { backend, vite, backendUrl, viteUrl, youtubeBaseUrl };
  return servers;
}

async function stopServers(): Promise<void> {
  if (servers === null) return;
  for (const child of [servers.backend, servers.vite]) {
    try {
      if (child.pid !== undefined) process.kill(-child.pid, 'SIGTERM');
    } catch {
      // Already gone.
    }
  }
  servers = null;
}

let fake: { proc: ChildProcess; baseUrl: string } | null = null;

test.afterAll(async () => {
  await stopServers();
  if (fake !== null) {
    try {
      if (fake.proc.pid !== undefined) process.kill(-fake.proc.pid, 'SIGTERM');
    } catch {
      // Already gone.
    }
    fake = null;
  }
});

/* ---------- fake YouTube control (test-only endpoints) ---------- */

function fakeUrl(path: string): string {
  if (fake === null) throw new Error('the fake YouTube is not running');
  return `${fake.baseUrl}${path}`;
}

async function fakeState(): Promise<FakeState> {
  const response = await fetch(fakeUrl('/__test/state'));
  expect(response.ok).toBe(true);
  return (await response.json()) as FakeState;
}

async function setFaults(set: Record<string, object>, clear: string[] = []): Promise<void> {
  const response = await fetch(fakeUrl('/__test/faults'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ set, clear }),
  });
  expect(response.ok).toBe(true);
}

async function advanceFakeClock(seconds: number): Promise<void> {
  const response = await fetch(fakeUrl('/__test/clock/advance'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ seconds }),
  });
  expect(response.ok).toBe(true);
}

/* ---------- studio API helpers ---------- */

function backendUrl(): string {
  if (servers === null) throw new Error('the studio server is not running');
  return servers.backendUrl;
}

function viteUrl(): string {
  if (servers === null) throw new Error('the studio server is not running');
  return servers.viteUrl;
}

async function fetchPage(revisionId: string): Promise<ServerPage> {
  const response = await fetch(`${backendUrl()}/api/revisions/${revisionId}/publish`);
  expect(response.ok, `GET publish page: ${response.status}`).toBe(true);
  return (await response.json()) as ServerPage;
}

async function waitForOperation(
  revisionId: string,
  predicate: (operation: ServerOperation) => boolean,
  timeoutMs: number,
  label: string,
): Promise<ServerOperation> {
  const deadline = Date.now() + timeoutMs;
  let last: ServerOperation | null = null;
  while (Date.now() < deadline) {
    const page = await fetchPage(revisionId);
    last = page.operation;
    if (last !== null && predicate(last)) return last;
    await new Promise((r) => setTimeout(r, 400));
  }
  throw new Error(`Timed out waiting for the operation (${label}); last: ${JSON.stringify(last)}`);
}

/** PUT the channel setting (data merge + secret); null token removes it. */
async function putChannel(token: string | null, data: Record<string, unknown>): Promise<void> {
  const response = await fetch(`${backendUrl()}/api/settings/channel`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      data,
      secrets: { youtube_oauth_token: token },
    }),
  });
  expect(response.ok, `PUT channel setting: ${response.status}`).toBe(true);
}

/**
 * Reset the studio store's upload-dedup claims. The store allows one upload
 * per (channel, render) — "one approval is one upload" — so a render that an
 * earlier test already uploaded cannot be sent again. Clearing the claims
 * lets each failure-state test start from a render the store has never
 * seen, the way a fresh render would; it touches no other state.
 */
function clearRenderClaims(): void {
  const code = [
    'import psycopg',
    `with psycopg.connect('${DB_URL}') as conn:`,
    '    conn.execute("DELETE FROM publish_claim")',
    '    conn.commit()',
  ].join('\n');
  execFileSync('uv', ['run', 'python', '-c', code], {
    cwd: BACKEND_DIR,
    timeout: 60_000,
    stdio: 'pipe',
  });
}

/** The seeded project and its suggested (ready, real-media) revision. */
async function seededRevision(): Promise<{ projectId: string; revisionId: string }> {
  const projects = (await (await fetch(`${backendUrl()}/api/projects`)).json()) as {
    id: string;
    slug: string;
  }[];
  const kv = projects.find((project) => project.slug === 'sample-kv-cache-growth');
  expect(kv, 'seeded KV project').toBeDefined();
  const projectData = (await (
    await fetch(`${backendUrl()}/api/projects/${String(kv?.id)}`)
  ).json()) as { project: { suggested_revision_id: string | null } };
  const revisionId = projectData.project.suggested_revision_id;
  expect(revisionId, 'the seed suggests a revision').toBeTruthy();
  return { projectId: String(kv?.id), revisionId: String(revisionId) };
}

async function openPublish(
  page: Page,
  viewport: { width: number; height: number },
  projectId: string,
  revisionId: string,
): Promise<void> {
  await page.setViewportSize(viewport);
  await page.goto(`${viteUrl()}/projects/${projectId}/publish?revision=${revisionId}`);
  await expect(page.getByTestId('publish')).toBeVisible({ timeout: 30_000 });
  await page.evaluate(() => document.fonts.ready);
}

/** Count POSTs to the approve endpoint on one page. */
function countApproves(page: Page): { get: () => number } {
  let count = 0;
  page.on('request', (request) => {
    if (
      request.method() === 'POST' &&
      /\/api\/revisions\/[^/]+\/approve$/.test(new URL(request.url()).pathname)
    ) {
      count += 1;
    }
  });
  return { get: () => count };
}

/* ---------- the flow ---------- */

let setup: { projectId: string; revisionId: string } | null = null;

/** Seed, fake and the first server (no upload address) — once per worker. */
async function ensureBase(): Promise<{ projectId: string; revisionId: string }> {
  if (setup !== null) return setup;
  prepareDatabase();
  fake = await startFakeYoutube();
  // The normal state today: no upload address configured.
  await startServers(null);
  setup = await seededRevision();
  return setup;
}

// biome-ignore lint/correctness/noEmptyPattern: Playwright requires the fixtures parameter to be destructured.
test('the server page carries exactly the fields the frontend types describe', async ({}, testInfo) => {
  testInfo.skip(testInfo.project.name !== 'desktop', 'this spec drives the desktop project');
  const { revisionId } = await ensureBase();
  const page = await fetchPage(revisionId);
  // Top-level shape (contract app.md + the local approval_cleared extension).
  for (const key of [
    'revision',
    'fields',
    'final_description',
    'intent_digest',
    'checks',
    'problems',
    'channel',
    'playlists',
    'approval',
    'earlier_uploads',
    'operation',
    'approval_cleared',
  ]) {
    expect(page, `page has ${key}`).toHaveProperty(key);
  }
  // PublishFields: exactly the ten contract keys, typed.
  expect(Object.keys(page.fields).sort()).toEqual(
    [
      'category_id',
      'channel_id',
      'contains_synthetic_media',
      'description',
      'language',
      'privacy',
      'publish_at',
      'playlist_ids',
      'tags',
      'title',
    ].sort(),
  );
  expect(typeof page.fields.title).toBe('string');
  expect(Array.isArray(page.fields.tags)).toBe(true);
  expect(typeof page.fields.contains_synthetic_media).toBe('boolean');
  // Channel, approval, operation, problems shapes.
  expect(page.channel).toMatchObject({ id: 'UC_SAMPLE', connected: false, test_mode: true });
  expect(typeof page.channel?.title).toBe('string');
  expect(page.approval).toBeNull();
  expect(page.operation).toBeNull();
  expect(Array.isArray(page.problems)).toBe(true);
  expect(Array.isArray(page.earlier_uploads)).toBe(true);
  expect(page.revision.video_url).toContain('/api/media/');
  expect(page.revision.render_sha256).toMatch(/^[0-9a-f]{64}$/);
  // The seeded revision really has a real render and captions.
  expect(page.revision.state).toBe('ready');
  expect(page.fields.contains_synthetic_media).toBe(true);
});

test('no upload address: the page says so before any click and the downloads work', async ({
  page,
}, testInfo) => {
  testInfo.skip(testInfo.project.name !== 'desktop', 'this spec drives the desktop project');
  const { projectId, revisionId } = await ensureBase();
  await openPublish(page, DESKTOP, projectId, revisionId);

  // Before any click: test mode is labelled and nothing can be uploaded.
  await expect(page.getByTestId('publish-test-mode')).toHaveText(
    'Test mode: nothing is sent to YouTube.',
  );
  await expect(page.getByTestId('publish-not-connected')).toContainText(
    'No YouTube channel is connected, so nothing can be uploaded',
  );
  await expect(page.getByTestId('publish-approve')).toHaveCount(0);
  const download = page.getByRole('link', { name: 'Download MP4 + SRT' });
  await expect(download).toHaveAttribute('href', `/api/revisions/${revisionId}/export`);
  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'publish-real-no-address-1440x900.png'),
    fullPage: true,
  });

  // The offered download works: the zip carries the real MP4 (bytes match
  // the revision's render hash), the captions and the details file.
  const response = await fetch(`${backendUrl()}/api/revisions/${revisionId}/export`);
  expect(response.ok).toBe(true);
  const zipPath = resolve(MEDIA_DIR, 'export-check.zip');
  writeFileSync(zipPath, new Uint8Array(await response.arrayBuffer()));
  const inspect = [
    'import zipfile, hashlib, json, sys',
    `with zipfile.ZipFile(sys.argv[1]) as z:`,
    '    names = z.namelist()',
    '    def one(suffix):',
    '        hits = [n for n in names if n.endswith(suffix)]',
    '        assert len(hits) == 1, (suffix, names)',
    '        return z.read(hits[0])',
    "    mp4 = one('.mp4')",
    "    srt = one('.srt')",
    "    vtt = one('.vtt')",
    "    details = one('.txt').decode('utf-8')",
    '    print(json.dumps({',
    "        'names': names,",
    "        'mp4_ftyp': mp4[4:8] == b'ftyp',",
    "        'mp4_sha': hashlib.sha256(mp4).hexdigest(),",
    "        'srt_has_cue': b'Sample cue' in srt,",
    "        'vtt_has_cue': b'Sample cue' in vtt,",
    "        'details_has_title': 'Title:' in details,",
    '    }))',
  ].join('\n');
  const result = JSON.parse(
    execFileSync('uv', ['run', 'python', '-c', inspect, zipPath], {
      cwd: BACKEND_DIR,
      timeout: 60_000,
      stdio: 'pipe',
    }).toString(),
  ) as {
    names: string[];
    mp4_ftyp: boolean;
    mp4_sha: string;
    srt_has_cue: boolean;
    vtt_has_cue: boolean;
    details_has_title: boolean;
  };
  expect(result.names.some((name) => name.endsWith('-video.mp4') || name === 'video.mp4')).toBe(
    true,
  );
  expect(result.names.some((name) => name.endsWith('-captions.srt'))).toBe(true);
  expect(result.names.some((name) => name.endsWith('-captions.vtt'))).toBe(true);
  expect(result.mp4_ftyp, 'the MP4 is a real MP4').toBe(true);
  const page_ = await fetchPage(revisionId);
  expect(result.mp4_sha, 'the MP4 bytes are the approved render').toBe(
    page_.revision.render_sha256,
  );
  expect(result.srt_has_cue).toBe(true);
  expect(result.vtt_has_cue).toBe(true);
  expect(result.details_has_title).toBe(true);
});

test('with a channel but no upload address, Approve is refused in plain words', async ({
  page,
}, testInfo) => {
  testInfo.skip(testInfo.project.name !== 'desktop', 'this spec drives the desktop project');
  const { projectId, revisionId } = await ensureBase();
  await ensureChannel(revisionId);
  await openPublish(page, DESKTOP, projectId, revisionId);
  await expect(page.getByTestId('publish-test-mode')).toBeVisible();
  const approve = page.getByTestId('publish-approve');
  await expect(approve).toBeEnabled();
  const approves = countApproves(page);
  await approve.click();
  await expect(page.getByTestId('publish-approve-error')).toContainText('switched off', {
    timeout: 15_000,
  });
  await expect(page.getByTestId('publish-approve-error')).toContainText(
    'Uploads to the real YouTube are switched off in this version of the studio',
  );
  expect(approves.get()).toBe(1);
  // Nothing was sent anywhere: the fake holds no video.
  expect((await fakeState()).video_count).toBe(0);
  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'publish-real-uploads-disabled-1440x900.png'),
    fullPage: true,
  });
});

test('edit, survive a reload, approve twice and from two tabs: one video with the right fields', async ({
  page,
  context,
}, testInfo) => {
  testInfo.skip(testInfo.project.name !== 'desktop', 'this spec drives the desktop project');
  const { projectId, revisionId } = await ensureBase();
  // Restart the server with the loopback fake as the upload address and
  // make sure the channel is configured (idempotent in a full run).
  await ensureApprovable(revisionId);
  await openPublish(page, DESKTOP, projectId, revisionId);

  /* The approval card shows exactly what is approved: the playable video,
     its length, the channel, the title and the visibility. */
  await expect(page.getByTestId('publish-approval-target')).toBeVisible();
  await page.waitForFunction(() => {
    const video = document.querySelector<HTMLVideoElement>(
      '[data-testid="publish-approval-video"]',
    );
    return video !== null && video.videoWidth > 0;
  });
  const target = page.getByTestId('publish-approval-target');
  await expect(target).toContainText('Sample: Growing shelf · rev 4');
  await expect(target).toContainText('0:52');
  await expect(target).toContainText('Sample Channel');
  await expect(target).toContainText('Private');
  await expect(page.getByTestId('publish-approval')).toContainText(
    "You're approving this exact render and these fields, for Sample Channel, as Private.",
  );

  /* Edit every field the task names: title, description, playlists,
     visibility and schedule. */
  const NEW_TITLE = 'Sample: Growing shelf — real server run';
  const NEW_DESCRIPTION =
    'A real end-to-end publish run against the fake YouTube. Every token adds one row to the KV cache.';
  await page.getByTestId('publish-title').fill(NEW_TITLE);
  await page.getByTestId('publish-description').fill(NEW_DESCRIPTION);
  // Playlists: both seeded playlists start selected; take pl2 off.
  await expect(page.getByTestId('publish-playlist-pl1')).toHaveAttribute('aria-pressed', 'true');
  await page.getByTestId('publish-playlist-pl2').click();
  await expect(page.getByTestId('publish-playlist-pl2')).toHaveAttribute('aria-pressed', 'false');
  // Scheduled visibility with a future date.
  await page.getByTestId('publish-privacy-scheduled').check();
  await expect(page.getByTestId('publish-schedule')).toBeVisible();
  await page.getByTestId('publish-schedule').fill('2030-01-01T09:00');
  await expect(page.getByTestId('publish-approval')).toContainText('Scheduled for');
  // The save lands (600 ms debounce) and Approve re-enables on the new digest.
  await expect(page.getByTestId('publish-approve')).toBeEnabled({ timeout: 10_000 });
  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'publish-real-draft-1440x900.png'),
    fullPage: true,
  });

  /* The draft survives a reload: the server is authoritative. */
  await page.reload();
  await expect(page.getByTestId('publish')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('publish-title')).toHaveValue(NEW_TITLE);
  await expect(page.getByTestId('publish-description')).toHaveValue(NEW_DESCRIPTION);
  await expect(page.getByTestId('publish-playlist-pl2')).toHaveAttribute('aria-pressed', 'false');
  await expect(page.getByTestId('publish-schedule')).toHaveValue(/2030/);
  await expect(page.getByTestId('publish-synthetic')).toBeChecked();
  await expect(page.getByTestId('publish-final-description')).toContainText(FOOTER);

  /* The second tab keeps a stale view (its event stream is blocked, like a
     tab left open overnight), so its Approve button stays while tab 1's
     approval propagates. Tab 1 approves twice fast: the guard sends one
     request. */
  const tab2 = await context.newPage();
  // Block only the SSE endpoint (the `?` keeps the events.ts module from
  // matching, which would blank the page): a stale tab that never refetches.
  await tab2.route('**/api/events?**', (route) => route.abort());
  await tab2.setViewportSize(DESKTOP);
  await tab2.goto(`${viteUrl()}/projects/${projectId}/publish?revision=${revisionId}`);
  await expect(tab2.getByTestId('publish-approve')).toBeVisible({ timeout: 30_000 });

  const approves = countApproves(page);
  await page.getByTestId('publish-approve').dblclick();
  await page.waitForTimeout(700);
  expect(approves.get(), 'one tab, one request').toBe(1);
  await expect(page.getByTestId('publish-operation')).toBeVisible();

  /* Wait until the fake adopts the video: the runner is then inside the
     upload with a non-final state document, so the second tab's approval
     takes the "continue" path — it re-points the approval, never starts a
     second upload (the operation id is deterministic from the digest). */
  await pollUntil(async () => (await fakeState()).video_count >= 1, 90_000, 'the upload to start');

  /* Approve from the second tab while the first upload runs: still one video. */
  const approves2 = countApproves(tab2);
  const approved2 = tab2.waitForResponse(
    (response) => response.url().includes('/approve') && response.request().method() === 'POST',
  );
  await tab2.getByTestId('publish-approve').click();
  expect((await approved2).status()).toBe(200);
  expect(approves2.get()).toBe(1);
  await tab2.close();

  /* Let the fake's processing finish and watch the upload to the end. */
  await advanceFakeClock(8);
  const operation = await waitForOperation(
    revisionId,
    (op) => op.state === 'complete' && op.youtube_url !== null,
    120_000,
    'the upload to finish',
  );
  await expect(page.getByTestId('publish-youtube-link')).toBeVisible({ timeout: 30_000 });
  const state = await fakeState();
  const videos = Object.values(state.videos);
  expect(videos, 'exactly one video').toHaveLength(1);
  const video = videos[0];
  if (video === undefined) throw new Error('the fake holds no video');
  expect(operation.youtube_url).toBe(`https://www.youtube.com/watch?v=${video.id}`);
  await expect(page.getByTestId('publish-youtube-link')).toHaveAttribute(
    'href',
    `https://www.youtube.com/watch?v=${video.id}`,
  );
  await expect(page.getByTestId('publish-approved-note')).toContainText('The upload is complete');

  /* The fake holds exactly one video, with the fields the owner approved. */
  expect(state.video_count, 'exactly one video').toBe(1);
  expect(video.snippet.title).toBe(NEW_TITLE);
  expect(video.snippet.description).toContain('end-to-end publish run');
  // The page shows the description with the channel footer as "exactly what
  // is sent": the upload must contain it.
  expect(video.snippet.description.endsWith(FOOTER)).toBe(true);
  expect(video.privacy).toBe('private');
  expect(video.publish_at).not.toBeNull();
  expect(state.captions).toHaveLength(1);
  expect(state.captions[0]).toMatchObject({
    video_id: video.id,
    language: 'en',
    name: 'studio-captions',
  });
  expect(state.playlist_items).toHaveLength(1);
  expect(state.playlist_items[0]).toMatchObject({ playlist_id: 'pl1', video_id: video.id });
  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'publish-real-complete-1440x900.png'),
    fullPage: true,
  });

  /* The publishing list shows the finished upload with its link. */
  await page.goto(`${viteUrl()}/publishing`);
  await expect(page.getByTestId('publishing')).toBeVisible({ timeout: 30_000 });
  const rows = page.getByTestId('publishing-row');
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText('Published');
  await expect(page.getByTestId('publishing-youtube-link')).toHaveAttribute(
    'href',
    `https://www.youtube.com/watch?v=${video.id}`,
  );
  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'publish-real-publishing-1440x900.png'),
    fullPage: true,
  });
});

test('changing a field after approval says clearly the approval is gone', async ({
  page,
}, testInfo) => {
  testInfo.skip(testInfo.project.name !== 'desktop', 'this spec drives the desktop project');
  const { projectId, revisionId } = await ensureBase();
  await ensureApprovable(revisionId);
  await openPublish(page, DESKTOP, projectId, revisionId);
  // An active approval on load: create one if this test runs without the
  // upload test before it.
  const approve = page.getByTestId('publish-approve');
  if ((await approve.count()) > 0) {
    await expect(approve).toBeEnabled();
    const approved = page.waitForResponse(
      (response) => response.url().includes('/approve') && response.request().method() === 'POST',
    );
    await approve.click();
    expect((await approved).status()).toBe(200);
  }
  // …the approval is active on load…
  await expect(page.getByTestId('publish-approve')).toHaveCount(0); // already approved
  await expect(page.getByTestId('publish-approved-note')).toContainText('Approved');
  // …and one edit clears it, in words.
  await page.getByTestId('publish-title').fill('Sample: Growing shelf — edited after approval');
  await expect(page.getByTestId('publish-approval-cleared')).toContainText(
    'You changed the fields, so the approval was cleared',
    { timeout: 15_000 },
  );
  // When this render is already on YouTube, the warning banner appears too.
  const apiPage = await fetchPage(revisionId);
  if (apiPage.earlier_uploads.length > 0) {
    await expect(
      page.getByRole('status').filter({ hasText: 'This render is already on YouTube' }),
    ).toBeVisible();
  }
  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'publish-real-approval-cleared-1440x900.png'),
    fullPage: true,
  });
});

test('the DOM matches the design at 1440x900 and 390x844', async ({ page }, testInfo) => {
  testInfo.skip(testInfo.project.name !== 'desktop', 'this spec drives the desktop project');
  const { projectId, revisionId } = await ensureBase();
  await openPublish(page, DESKTOP, projectId, revisionId);

  const preview = await page.getByTestId('publish-preview').boundingBox();
  const fields = await page.getByTestId('publish-fields').boundingBox();
  const approval = await page.getByTestId('publish-approval').boundingBox();
  if (preview === null || fields === null || approval === null) {
    throw new Error('the three columns have no layout box');
  }
  // Order: preview, fields, approval — left to right, top-aligned (canvas).
  expect(preview.x).toBeLessThan(fields.x);
  expect(fields.x).toBeLessThan(approval.x);
  expect(Math.abs(preview.y - fields.y)).toBeLessThanOrEqual(8);
  expect(Math.abs(fields.y - approval.y)).toBeLessThanOrEqual(8);
  // Sizes and spacing from R2-publish.dc.html: 270px preview, 28px gaps,
  // 300px approval card, 48px approve button, 22px heading, 44px inputs.
  expect(preview.width).toBeCloseTo(270, 0);
  const frame = await page.locator('.publish__frame').boundingBox();
  expect(frame).not.toBeNull();
  expect(frame?.height).toBeCloseTo(480, 0);
  expect(approval.width).toBeCloseTo(300, 0);
  expect(fields.x - (preview.x + preview.width)).toBeGreaterThanOrEqual(24);
  expect(approval.x - (fields.x + fields.width)).toBeGreaterThanOrEqual(24);
  const approveBox = await page.getByTestId('publish-approve').boundingBox();
  expect(approveBox).not.toBeNull();
  expect(approveBox?.height).toBeCloseTo(48, 0);
  const headingSize = await page
    .locator('.publish__heading')
    .evaluate((element) => getComputedStyle(element).fontSize);
  expect(headingSize).toBe('22px');
  const titleHeight = await page
    .getByTestId('publish-title')
    .evaluate((element) => getComputedStyle(element).height);
  expect(titleHeight).toBe('44px');
  const overflowDesktop = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflowDesktop).toBeLessThanOrEqual(1);
  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'publish-real-desktop-1440x900.png'),
    fullPage: true,
  });

  /* Phone: one column, no horizontal scroll, 44px touch targets. */
  await page.setViewportSize(PHONE);
  await page.waitForTimeout(300);
  const previewPhone = await page.getByTestId('publish-preview').boundingBox();
  const fieldsPhone = await page.getByTestId('publish-fields').boundingBox();
  const approvalPhone = await page.getByTestId('publish-approval').boundingBox();
  if (previewPhone === null || fieldsPhone === null || approvalPhone === null) {
    throw new Error('the phone columns have no layout box');
  }
  expect(Math.abs(previewPhone.x - fieldsPhone.x)).toBeLessThanOrEqual(2);
  expect(Math.abs(fieldsPhone.x - approvalPhone.x)).toBeLessThanOrEqual(2);
  expect(previewPhone.y).toBeLessThan(fieldsPhone.y);
  expect(fieldsPhone.y).toBeLessThan(approvalPhone.y);
  const overflowPhone = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflowPhone, 'no horizontal scroll on the phone').toBeLessThanOrEqual(1);
  const approveHeight = await page
    .getByTestId('publish-approve')
    .evaluate((element) => getComputedStyle(element).minHeight);
  expect(parseFloat(approveHeight)).toBeGreaterThanOrEqual(44);
  const visibilityHeight = await page
    .getByTestId('publish-privacy-private')
    .locator('..')
    .evaluate((element) => getComputedStyle(element).height);
  expect(parseFloat(visibilityHeight)).toBeGreaterThanOrEqual(44);
  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'publish-real-phone-390x844.png'),
    fullPage: true,
  });
});

test('an edit during an upload shows the server warning that the approval is gone', async ({
  page,
}, testInfo) => {
  testInfo.skip(testInfo.project.name !== 'desktop', 'this spec drives the desktop project');
  const { projectId, revisionId } = await ensureBase();
  await ensureApprovable(revisionId);
  clearRenderClaims();
  await setFaults({}, ['hold_captions', 'http_500']);
  // Hold the caption step in real time so there is a window to edit in.
  await setFaults({ hold_captions: { seconds: 15 } });
  await openPublish(page, DESKTOP, projectId, revisionId);
  const EARLIER_TITLE = 'Sample: Growing shelf — uploaded with earlier text';
  await page.getByTestId('publish-title').fill(EARLIER_TITLE);
  await expect(page.getByTestId('publish-approve')).toBeEnabled({ timeout: 10_000 });
  const videosBefore = (await fakeState()).video_count;
  await page.getByTestId('publish-approve').click();
  // Wait until the video is adopted and the run sits in a non-final state.
  await waitForOperation(
    revisionId,
    (op) => op.state === 'processing',
    90_000,
    'the upload to run',
  );
  // Edit a field while the upload runs: the approval is cleared, the run
  // keeps the earlier text, and the server says so.
  await page.getByTestId('publish-description').fill('Edited while the upload was running.');
  await expect(page.getByTestId('publish-operation-warning')).toContainText(
    'the upload had already started with the earlier text',
    { timeout: 20_000 },
  );
  await expect(page.getByTestId('publish-approval-cleared')).toContainText(
    'the approval was cleared',
  );
  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'publish-real-edit-during-upload-1440x900.png'),
    fullPage: true,
  });
  // The upload finishes with the earlier text; the later edit never lands.
  await advanceFakeClock(8);
  await waitForOperation(
    revisionId,
    (op) => op.state === 'complete',
    120_000,
    'the held upload to finish',
  );
  await setFaults({}, ['hold_captions']);
  const state = await fakeState();
  expect(state.video_count).toBe(videosBefore + 1);
  const uploaded = Object.values(state.videos).find(
    (video) => video.snippet.title === EARLIER_TITLE,
  );
  expect(uploaded, 'the video exists').toBeDefined();
  expect(uploaded?.snippet.description).toContain('end-to-end publish run');
  expect(uploaded?.snippet.description).not.toContain('Edited while the upload was running');
});

test('a failed upload says why in plain words and offers Resume while the server allows it', async ({
  page,
}, testInfo) => {
  testInfo.skip(testInfo.project.name !== 'desktop', 'this spec drives the desktop project');
  const { projectId, revisionId } = await ensureBase();
  await ensureApprovable(revisionId);
  clearRenderClaims();
  await setFaults({ http_500: {} });
  await openPublish(page, DESKTOP, projectId, revisionId);
  // Public needs the second confirmation on the real server too.
  await page.getByTestId('publish-privacy-public').check();
  await expect(page.getByTestId('publish-approve')).toBeEnabled({ timeout: 10_000 });
  const videosBefore = (await fakeState()).video_count;
  await page.getByTestId('publish-approve').click();
  await expect(page.getByTestId('publish-public-confirm')).toContainText(
    'Anyone will be able to find and watch it',
  );
  await page.getByRole('button', { name: 'Yes, make it public' }).click();
  // The fake answers 500: the run stops with a final state and a reason.
  const failed = await waitForOperation(
    revisionId,
    (op) => op.state === 'failed',
    90_000,
    'the failure',
  );
  expect(failed.error, 'a plain-words reason is stored').toBeTruthy();
  await expect(page.getByTestId('publish-operation-headline')).toHaveText('Failed');
  await expect(page.getByTestId('publish-operation-attention')).toContainText('The upload failed');
  await expect(page.getByTestId('publish-operation-attention')).toContainText(failed.error ?? '');
  // Resume appears because the server says can_resume.
  const resume = page.getByRole('button', { name: 'Resume' });
  await expect(resume).toBeVisible();
  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'publish-real-failed-1440x900.png'),
    fullPage: true,
  });
  // Clear the fault and resume: the run continues from the saved work.
  await setFaults({}, ['http_500']);
  const resumed = page.waitForResponse(
    (response) =>
      response.url().includes('/publish/resume') && response.request().method() === 'POST',
  );
  await resume.click();
  expect((await resumed).status()).toBe(200);
  // The resumed run reaches the fake's processing step (video adopted) —
  // only then does advancing the virtual clock let it finish; advancing
  // earlier would start the processing delay after the advance.
  await waitForOperation(
    revisionId,
    (op) => op.state === 'processing',
    90_000,
    'the resumed upload to run',
  );
  await advanceFakeClock(8);
  await waitForOperation(
    revisionId,
    (op) => op.state === 'complete',
    120_000,
    'the resumed upload to finish',
  );
  const state = await fakeState();
  expect(state.video_count).toBe(videosBefore + 1);
  expect(
    Object.values(state.videos).some((video) => video.privacy === 'public'),
    'the public approval reached the fake',
  ).toBe(true);
});

test('a mid-run failure says Trying again at the server retry time, with no Resume', async ({
  page,
}, testInfo) => {
  testInfo.skip(testInfo.project.name !== 'desktop', 'this spec drives the desktop project');
  const { projectId, revisionId } = await ensureBase();
  // A real crash leaves exactly this shape (a non-final state document, a
  // pause before the next try, no lease); the fake's faults all resolve
  // inside the operation to final states, so the shape is written directly,
  // the same way the backend's own retry test simulates it.
  const crash = [
    'import json, sys, psycopg',
    `with psycopg.connect('${DB_URL}') as conn:`,
    '    conn.execute(',
    '        """UPDATE publish_operation SET state_doc = CAST(%s AS jsonb), attempts = 1,',
    "           not_before = now() + interval '300 seconds', lease_holder = NULL,",
    '           lease_expires_at = NULL, error = %s, updated_at = now()',
    '          WHERE id = (SELECT id FROM publish_operation WHERE revision_id = %s',
    '                      AND intent_digest IS NOT NULL ORDER BY created_at DESC LIMIT 1)""",',
    "        (json.dumps({'state': 'uploading', 'pending_step': 'upload'}),",
    "         'the upload stopped unexpectedly (the studio server died mid-upload)',",
    '         sys.argv[1]))',
    '    conn.commit()',
  ].join('\n');
  execFileSync('uv', ['run', 'python', '-c', crash, revisionId], {
    cwd: BACKEND_DIR,
    timeout: 60_000,
    stdio: 'pipe',
  });
  await openPublish(page, DESKTOP, projectId, revisionId);
  const apiPage = await fetchPage(revisionId);
  const retryAt = apiPage.operation?.retry_at;
  expect(retryAt, 'the server sends the retry time').toBeTruthy();
  expect(apiPage.operation?.will_retry).toBe(true);
  const expectedHeadline = `Trying again at ${new Intl.DateTimeFormat('en-US', {
    hour: 'numeric',
    minute: '2-digit',
  }).format(new Date(String(retryAt)))}`;
  await expect(page.getByTestId('publish-operation-headline')).toHaveText(expectedHeadline);
  // The reason stays visible in plain words; Resume stays away (can_resume
  // is false while the runner simply retries on its own).
  await expect(page.getByTestId('publish-operation-reason')).toContainText('stopped unexpectedly');
  await expect(page.getByRole('button', { name: 'Resume' })).toHaveCount(0);
  await expect(page.getByTestId('publish-approved-note')).toContainText('trying again on its own');
  // The runner leaves the row alone until the pause passes.
  await page.waitForTimeout(3_000);
  await expect(page.getByTestId('publish-operation-headline')).toHaveText(expectedHeadline);
  await page.screenshot({
    path: resolve(SCREENSHOT_DIR, 'publish-real-trying-again-1440x900.png'),
    fullPage: true,
  });
});
