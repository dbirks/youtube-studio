/**
 * Capture e2e #3 — abrupt close at ~1:30, reopen in the same browser context
 * (runs with the speech fake-audio fixture). Real time, no fake timers.
 *
 * The offer must report the right saved length; Send finalizes and the audio
 * is complete. Runs at both 1440x900 and 390x844.
 */
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { chromium, expect, test } from '@playwright/test';
import { ensureCaptureAudio } from './capture-audio';
import {
  type CaptureServers,
  cleanupCaptures,
  dbQuery,
  joinedAudioDurationMs,
  shot,
  startCaptureServers,
  waitForSnapshot,
} from './capture-helpers';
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

for (const viewport of [DESKTOP_VIEWPORT, PHONE_VIEWPORT]) {
  const label = `${viewport.width}x${viewport.height}`;

  test(`crash at ~1:30 offers recovery; Send finalizes (${label})`, async ({ browser }) => {
    test.setTimeout(360_000);
    const context = await browser.newContext({ viewport });
    await context.grantPermissions(['microphone'], { origin: servers.origin });
    const page = await context.newPage();
    await page.goto(`${servers.origin}/capture`);
    await page.getByTestId('capture-start').click();

    // Record to ~1:30, then close the tab the way a crash would: abruptly,
    // with no stop, no beforeunload handling.
    await waitForSnapshot(page, (s) => (s.elapsedMs as number) >= 90_000, 150_000);
    const clientId = await page.evaluate(() => window.__studioCapture?.getClientId() ?? null);
    expect(clientId, 'client id seam').toBeTruthy();
    if (clientId) cleanupClients.push(clientId);
    await page.close();

    // Reopen in the same context: same IndexedDB, same origin.
    const page2 = await context.newPage();
    await page2.goto(`${servers.origin}/capture`);
    // Scope to this capture: the server may also list older interrupted
    // recordings from earlier runs.
    const offer = page2.locator(`[data-testid="capture-recovery"][data-client-id="${clientId}"]`);
    // The recording lock is gone with the crashed tab, so the offer appears.
    // Poll across reloads in case the first mount raced the lock release.
    // Older offers sit behind the "N more interrupted recordings" summary.
    const revealOffer = async () => {
      if ((await offer.count()) === 0) {
        await offer.waitFor({ state: 'attached', timeout: 10_000 }).catch(() => undefined);
      }
      const details = page2.getByTestId('capture-more-offers');
      if ((await details.count()) === 0) return;
      const summary = details.locator('summary');
      if (await summary.isVisible().catch(() => false)) {
        const open = await details.evaluate((element) => (element as HTMLDetailsElement).open);
        if (!open) {
          await summary.click();
          await expect(details)
            .toHaveJSProperty('open', true, { timeout: 2_000 })
            .catch(() => undefined);
        }
      }
    };
    let offerVisible = false;
    for (let attempt = 0; attempt < 3 && !offerVisible; attempt += 1) {
      if (attempt > 0) await page2.reload();
      await revealOffer();
      offerVisible = await offer.isVisible().catch(() => false);
      if (!offerVisible) await page2.waitForTimeout(3_000);
    }
    await expect(offer).toBeVisible({ timeout: 15_000 });
    await shot(page2, 'recovery', viewport);

    // "A recording from <time> was interrupted · <length> saved"
    const text = await offer.innerText();
    expect(text).toContain('was interrupted');
    const match = text.match(/·\s*(\d+):(\d+)\s*saved/);
    expect(match, `offer text: ${text}`).not.toBeNull();
    const savedMs = (Number(match?.[1]) * 60 + Number(match?.[2])) * 1000;
    // A crash at ~1:30 must offer roughly what was actually saved.
    expect(savedMs).toBeGreaterThanOrEqual(80_000);
    expect(savedMs).toBeLessThanOrEqual(93_000);

    await offer.getByRole('button', { name: 'Send' }).click();
    await expect(offer).toBeHidden({ timeout: 150_000 });

    const captures = dbQuery(
      `SELECT id, state, saved_through_ms FROM capture WHERE client_id = '${clientId}'`,
    );
    expect(captures).toHaveLength(1);
    const capture = captures[0];
    const captureId = capture?.id as string;
    expect(['finalized', 'processing']).toContain(capture?.state);

    const chunks = dbQuery(
      `SELECT count(*) AS n, min(seq) AS mn, max(seq) AS mx
         FROM capture_chunk WHERE capture_id = '${captureId}'`,
    );
    const chunkRow = chunks[0];
    expect(chunkRow?.mn).toBe(0);
    expect(chunkRow?.n).toBe(Number(chunkRow?.mx ?? -1) + 1);

    // Audio is complete: it covers everything the offer said was saved.
    const joined = await joinedAudioDurationMs(servers.origin, captureId);
    expect(Math.abs(joined - savedMs)).toBeLessThanOrEqual(2_500);

    await context.close();
  });
}

/** Read the un-acked local chunks still in IndexedDB on the page. */
async function localChunks(
  page: import('@playwright/test').Page,
): Promise<Array<{ seq: number; startMs: number; durationMs: number }>> {
  return page.evaluate(async () => {
    const database = await new Promise<IDBDatabase>((resolve, reject) => {
      const request = indexedDB.open('studio-capture');
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    const chunks = await new Promise<Array<{ seq: number; startMs: number; durationMs: number }>>(
      (resolve, reject) => {
        const tx = database.transaction('chunks', 'readonly');
        const request = tx.objectStore('chunks').getAll();
        request.onsuccess = () => resolve(request.result ?? []);
        request.onerror = () => reject(request.error);
      },
    );
    return chunks
      .map((chunk) => ({
        seq: chunk.seq as number,
        startMs: chunk.startMs as number,
        durationMs: chunk.durationMs as number,
      }))
      .sort((a, b) => a.seq - b.seq);
  });
}

test('SIGKILL the browser after 20 s (last 10 s offline); same profile sends all audio', async () => {
  test.setTimeout(180_000);
  const { speech } = ensureCaptureAudio();
  const userDataDir = mkdtempSync(join(tmpdir(), 'studio-crash-'));
  const launchArgs = [
    '--use-fake-device-for-media-stream',
    '--use-fake-ui-for-media-stream',
    `--use-file-for-fake-audio-capture=${speech}`,
    '--autoplay-policy=no-user-gesture-required',
  ];
  let context = await chromium.launchPersistentContext(userDataDir, {
    viewport: PHONE_VIEWPORT,
    args: launchArgs,
  });
  let clientId: string | null = null;
  try {
    await context.grantPermissions(['microphone'], { origin: servers.origin });
    const page = await context.newPage();
    await page.goto(`${servers.origin}/capture`);
    await page.getByTestId('capture-start').click();
    await waitForSnapshot(page, (snapshot) => (snapshot.elapsedMs as number) >= 10_000, 45_000);
    await context.setOffline(true);
    await waitForSnapshot(page, (snapshot) => (snapshot.elapsedMs as number) >= 20_000, 45_000);
    clientId = await page.evaluate(() => window.__studioCapture?.getClientId() ?? null);
    expect(clientId, 'client id seam').toBeTruthy();
    await page.waitForTimeout(1_500); // let the last chunk write settle
    const cached = await localChunks(page);
    expect(cached.length, 'local chunks after offline cut').toBeGreaterThan(0);
    const last = cached[cached.length - 1];
    expect(last, 'last local chunk').toBeDefined();
    const lastEndMs = (last?.startMs ?? 0) + (last?.durationMs ?? 0);

    // Find the browser process by PID: context.browser() first, then ps for
    // the main process carrying this unique profile directory.
    let pid = (
      context.browser() as unknown as { process?: () => { pid?: number } } | null
    )?.process?.()?.pid;
    if (!pid) {
      const lines = execFileSync('ps', ['-eo', 'pid=,args='], { encoding: 'utf8' }).split('\n');
      const match = lines.find((line) => line.includes(userDataDir) && !line.includes('--type='));
      if (match) pid = Number.parseInt(match.trim().split(/\s+/)[0] ?? '', 10);
    }
    expect(pid, 'browser PID').toBeTruthy();
    if (pid) process.kill(pid, 'SIGKILL');
    const deadline = Date.now() + 10_000;
    const alive = () => {
      if (!pid) return false;
      try {
        process.kill(pid, 0);
        return true;
      } catch {
        return false;
      }
    };
    while (Date.now() < deadline && alive()) await new Promise((r) => setTimeout(r, 200));
    expect(alive(), 'browser process killed').toBe(false);
    await context.close().catch(() => undefined);
    rmSync(join(userDataDir, 'SingletonLock'), { force: true });

    // Start again with the same profile: IndexedDB still has the chunks.
    context = await chromium.launchPersistentContext(userDataDir, {
      viewport: PHONE_VIEWPORT,
      args: launchArgs,
    });
    await context.grantPermissions(['microphone'], { origin: servers.origin });
    const reopened = await context.newPage();
    await reopened.goto(`${servers.origin}/capture`);
    const offer = reopened.locator(
      `[data-testid="capture-recovery"][data-client-id="${clientId}"]`,
    );
    await expect(offer).toBeVisible({ timeout: 20_000 });
    await offer.getByRole('button', { name: 'Send' }).click();
    await expect(offer).toBeHidden({ timeout: 60_000 });

    const rows = dbQuery(
      `SELECT id, state, saved_through_ms FROM capture WHERE client_id = '${clientId}'`,
    );
    expect(rows).toHaveLength(1);
    const captureId = rows[0]?.id as string;
    expect(['finalized', 'processing']).toContain(rows[0]?.state);
    const chunks = dbQuery(
      `SELECT count(*) AS n, min(seq) AS mn, max(seq) AS mx, sum(duration_ms) AS total
         FROM capture_chunk WHERE capture_id = '${captureId}'`,
    );
    expect(chunks[0]?.mn).toBe(0);
    expect(Number(chunks[0]?.n)).toBe(Number(chunks[0]?.mx ?? -1) + 1);
    expect(Number(chunks[0]?.mx)).toBe(last?.seq ?? -1);
    expect(Number(chunks[0]?.total)).toBeGreaterThanOrEqual(lastEndMs - 1_000);
    const joined = await joinedAudioDurationMs(servers.origin, captureId);
    expect(joined, 'stored audio covers up to the last chunk').toBeGreaterThanOrEqual(
      lastEndMs - 2_000,
    );
  } finally {
    cleanupCaptures([clientId]);
    await context.close().catch(() => undefined);
    rmSync(userDataDir, { recursive: true, force: true });
  }
});
