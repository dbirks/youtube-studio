/**
 * Capture e2e #2 — a 2-minute recording with a 40 s offline cut (runs with
 * the speech fake-audio fixture). Real time, no fake timers.
 *
 * Asserts: one capture (not two), contiguous chunk seqs, joined audio within
 * 1 s of the timer, and "saved on the server" catching up after reconnect.
 * Runs at both 1440x900 and 390x844.
 */
import { existsSync, mkdirSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium, expect, test } from '@playwright/test';
import {
  type CaptureServers,
  cleanupCaptures,
  dbQuery,
  joinedAudioDurationMs,
  shot,
  startCaptureServers,
  waitForSnapshot,
} from './capture-helpers';
import { ensureRealWordClip, realVoiceSkipReason, transcribeRealAudio } from './capture-real-voice';
import { DESKTOP_VIEWPORT, PHONE_VIEWPORT } from './constants';

let servers: CaptureServers;

test.beforeAll(async () => {
  servers = await startCaptureServers();
});

test.afterAll(async () => {
  await servers?.stop();
});

const cleanupClients: string[] = [];
test.afterEach(() => {
  cleanupCaptures(cleanupClients.splice(0));
});

async function waitForElapsed(
  page: import('@playwright/test').Page,
  ms: number,
  timeoutMs: number,
) {
  await waitForSnapshot(page, (s) => (s.elapsedMs as number) >= ms, timeoutMs);
}

for (const viewport of [DESKTOP_VIEWPORT, PHONE_VIEWPORT]) {
  const label = `${viewport.width}x${viewport.height}`;

  test(`2 minutes with a 40 s offline cut (${label})`, async ({ browser }) => {
    test.setTimeout(420_000);
    const context = await browser.newContext({ viewport });
    await context.grantPermissions(['microphone'], { origin: servers.origin });
    const page = await context.newPage();
    await page.goto(`${servers.origin}/capture`);

    await page.getByTestId('capture-start').click();

    // ~55 s in: drop the network for 40 s. Recording continues locally.
    await waitForElapsed(page, 55_000, 120_000);
    await context.setOffline(true);
    await expect(page.getByTestId('capture-offline')).toBeVisible({
      timeout: 15_000,
    });
    await waitForSnapshot(page, (s) => (s.pendingChunks as number) >= 1, 15_000);
    await shot(page, 'offline', viewport);

    // ~95 s in: back online. The uploader wakes on `online` and drains.
    await waitForElapsed(page, 95_000, 120_000);
    await context.setOffline(false);
    await waitForSnapshot(
      page,
      (s) => (s.pendingChunks as number) === 0 && !(s.offline as boolean),
      90_000,
    );

    // Record past 2 minutes, then stop.
    await waitForElapsed(page, 121_000, 120_000);
    const clientId = await page.evaluate(() => window.__studioCapture?.getClientId() ?? null);
    expect(clientId, 'client id seam').toBeTruthy();
    if (clientId) cleanupClients.push(clientId);
    await page.getByTestId('capture-stop').click();
    await expect(page.getByTestId('capture-sent')).toBeVisible({
      timeout: 150_000,
    });
    await shot(page, 'sent', viewport);

    const sent = await page.evaluate(() => window.__studioCapture?.getSnapshot().sent ?? null);
    expect(sent?.durationMs).toBeGreaterThanOrEqual(115_000);

    // One capture, not two.
    const captures = dbQuery(
      `SELECT id, state, saved_through_ms FROM capture WHERE client_id = '${clientId}'`,
    );
    expect(captures).toHaveLength(1);
    const capture = captures[0];
    const captureId = capture?.id as string;
    expect(['finalized', 'processing']).toContain(capture?.state);

    // Contiguous seqs: 0..n, no gaps.
    const chunks = dbQuery(
      `SELECT count(*) AS n, min(seq) AS mn, max(seq) AS mx
         FROM capture_chunk WHERE capture_id = '${captureId}'`,
    );
    const chunkRow = chunks[0];
    expect(chunkRow?.mn).toBe(0);
    expect(chunkRow?.n).toBe(Number(chunkRow?.mx ?? -1) + 1);

    // Saved-through caught up with the timer.
    const savedThrough = capture?.saved_through_ms as number;
    expect(Math.abs(savedThrough - (sent?.durationMs ?? 0))).toBeLessThan(2_000);

    // Joined audio within 1 s of the timer.
    const joined = await joinedAudioDurationMs(servers.origin, captureId);
    expect(Math.abs(joined - (sent?.durationMs ?? 0))).toBeLessThan(1_000);

    await context.close();
  });
}

test('real Kokoro words survive a 10 s cut in the middle (390x844)', async () => {
  const skipReason = realVoiceSkipReason();
  test.skip(skipReason !== null, skipReason ?? 'LLMC_API_KEY missing');
  test.setTimeout(240_000);
  const clip = ensureRealWordClip();
  expect(clip.durationMs, 'clip is about 40 s').toBeGreaterThan(36_000);
  expect(clip.durationMs, 'clip is about 40 s').toBeLessThan(45_000);

  const launched = await chromium.launch({
    args: [
      '--use-fake-device-for-media-stream',
      '--use-fake-ui-for-media-stream',
      `--use-file-for-fake-audio-capture=${clip.path}`,
      '--autoplay-policy=no-user-gesture-required',
    ],
  });
  const context = await launched.newContext({ viewport: PHONE_VIEWPORT });
  await context.grantPermissions(['microphone'], { origin: servers.origin });
  const page = await context.newPage();
  let clientId: string | null = null;
  let serverId: string | null = null;
  try {
    await page.goto(`${servers.origin}/capture`);
    await page.getByTestId('capture-start').click();

    // A 10 s network cut in the middle of the 40 s clip (15 s to 25 s).
    await waitForSnapshot(page, (snapshot) => (snapshot.elapsedMs as number) >= 15_000, 40_000);
    await context.setOffline(true);
    await expect(page.getByTestId('capture-offline')).toBeVisible({ timeout: 5_000 });
    await waitForSnapshot(page, (snapshot) => (snapshot.elapsedMs as number) >= 25_000, 40_000);
    await context.setOffline(false);
    // Record through the whole clip (plus a small margin for the last sample).
    await waitForSnapshot(
      page,
      (snapshot) => (snapshot.elapsedMs as number) >= clip.durationMs + 1_200,
      45_000,
    );
    clientId = await page.evaluate(() => window.__studioCapture?.getClientId() ?? null);
    await page.getByTestId('capture-stop').click();
    await expect(page.getByTestId('capture-sent')).toBeVisible({ timeout: 90_000 });
    serverId = await page.evaluate(() => window.__studioCapture?.getServerId() ?? null);
    expect(serverId, 'server capture id').toBeTruthy();

    // Wait for step two (or its processing fallback) before fetching audio.
    let state = 'processing';
    const deadline = Date.now() + 60_000;
    while (Date.now() < deadline) {
      const response = await fetch(`${servers.origin}/api/captures/${serverId}`);
      const capture = (await response.json()) as {
        state: string;
        audio_problem: { code: string; message: string } | null;
      };
      state = capture.state;
      expect(capture.audio_problem, 'no audio problem').toBeNull();
      if (state !== 'processing') break;
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
    expect(state, 'capture finalized').toBe('finalized');

    const audioResponse = await fetch(`${servers.origin}/api/captures/${serverId}/audio`);
    expect(audioResponse.ok, 'joined audio available').toBe(true);
    const frontendDir = resolve(fileURLToPath(new URL('.', import.meta.url)), '..');
    const audioDir = join(frontendDir, 'out', 'capture-e2e');
    mkdirSync(audioDir, { recursive: true });
    const audioPath = join(audioDir, `real-words-${serverId}.ogg`);
    if (!existsSync(audioPath)) {
      writeFileSync(audioPath, new Uint8Array(await audioResponse.arrayBuffer()));
    }
    const heard = transcribeRealAudio(audioPath, clip.sentences);
    expect(heard.sentences, 'sentence checks returned').toHaveLength(clip.sentences.length);
    for (const sentence of heard.sentences) {
      expect(heard.canonical, `sentence in stored audio: ${sentence.text}`).toContain(
        sentence.canonical,
      );
    }
    await shot(page, 'real-words-sent', PHONE_VIEWPORT);
  } finally {
    cleanupCaptures([clientId]);
    await context.close();
    await launched.close();
  }
});
