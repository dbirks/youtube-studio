/**
 * Capture e2e #4 — context events across two fake revisions and a seek
 * (runs with the speech fake-audio fixture). Real time, no fake timers.
 *
 * Events must arrive in order with `at_ms` anchored to recording time within
 * 300 ms. Runs at both 1440x900 and 390x844.
 */
import { expect, type Page, test } from '@playwright/test';
import {
  type CaptureServers,
  cleanupCaptures,
  dbQuery,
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

async function waitForElapsed(page: Page, ms: number, timeoutMs: number) {
  await waitForSnapshot(page, (s) => (s.elapsedMs as number) >= ms, timeoutMs);
}

for (const viewport of [DESKTOP_VIEWPORT, PHONE_VIEWPORT]) {
  const label = `${viewport.width}x${viewport.height}`;

  test(`context events arrive in order with anchored at_ms (${label})`, async ({ browser }) => {
    test.setTimeout(240_000);
    const context = await browser.newContext({ viewport });
    await context.grantPermissions(['microphone'], { origin: servers.origin });
    const page = await context.newPage();
    await page.goto(`${servers.origin}/capture`);
    await page.getByTestId('capture-start').click();

    const recorded: { type: string; t0: number; t1: number }[] = [];
    async function recordAt(type: string, payload: Record<string, unknown>, targetMs: number) {
      await waitForElapsed(page, Math.max(0, targetMs - 400), 60_000);
      const t0 = await page.evaluate(() => window.__studioCapture?.recordingMs() ?? -1);
      await page.evaluate(([t, p]) => window.__studioCapture?.recordContext(t, p), [
        type,
        payload,
      ] as [string, Record<string, unknown>]);
      const t1 = await page.evaluate(() => window.__studioCapture?.recordingMs() ?? -1);
      recorded.push({ type, t0, t1 });
    }

    // Span two fake revisions, then a seek.
    await recordAt('candidate', { revision_id: 'rev-1' }, 4_000);
    await recordAt('revision', { revision_id: 'rev-1' }, 9_000);
    await recordAt('revision', { revision_id: 'rev-2' }, 14_000);
    await recordAt('seek', { time_ms: 42_000 }, 19_000);

    const clientId = await page.evaluate(() => window.__studioCapture?.getClientId() ?? null);
    expect(clientId, 'client id seam').toBeTruthy();
    if (clientId) cleanupClients.push(clientId);
    await page.getByTestId('capture-stop').click();
    await expect(page.getByTestId('capture-sent')).toBeVisible({
      timeout: 120_000,
    });
    await shot(page, 'sent-context', viewport);

    const rows = dbQuery(
      `SELECT client_seq, type, at_ms FROM capture_event
        WHERE capture_id = (SELECT id FROM capture WHERE client_id = '${clientId}')
        ORDER BY client_seq`,
    );
    expect(rows.map((r) => r.type)).toEqual(['candidate', 'revision', 'revision', 'seek']);
    expect(rows.map((r) => r.client_seq)).toEqual([0, 1, 2, 3]);
    rows.forEach((row, index) => {
      const entry = recorded[index];
      expect(entry, `event ${index} recorded`).toBeDefined();
      const atMs = row.at_ms as number;
      expect(atMs).toBeGreaterThanOrEqual((entry?.t0 ?? 0) - 300);
      expect(atMs).toBeLessThanOrEqual((entry?.t1 ?? 0) + 300);
    });

    await context.close();
  });
}
