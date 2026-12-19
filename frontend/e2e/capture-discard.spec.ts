/**
 * Capture e2e #5 — walk item #1: discard while a chunk upload is in flight.
 *
 * The walk saw: the discard POST returns 200, but an in-flight
 * PUT /chunks/N gets 409; the screen sticks on "capture is not recording" +
 * "Try again" (which silently starts a new recording), and a "Send it"
 * banner for the discarded recording survives on other screens.
 *
 * The fix under test: discard aborts pending uploads (AbortController) and
 * ignores their failures; a late chunk for a discarded capture gets 410
 * capture_discarded, which the client treats as done; the UI returns to the
 * idle "Start recording" state with no error and no recovery banner.
 *
 * Runs against the real backend (fake-audio speech project). The next chunk
 * PUT is held in a route so the discard provably lands mid-upload; when the
 * controller aborts it, the held request dies — exactly the race the walk
 * hit, now ending quietly.
 */
import { expect, test } from '@playwright/test';
import {
  type CaptureServers,
  cleanupCaptures,
  dbQuery,
  shot,
  startCaptureServers,
  waitForSnapshot,
} from './capture-helpers';
import { DESKTOP_VIEWPORT } from './constants';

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

test(`discard while a chunk upload is in flight returns to idle with no error (${DESKTOP_VIEWPORT.width}x${DESKTOP_VIEWPORT.height})`, async ({
  browser,
}) => {
  test.setTimeout(240_000);
  const context = await browser.newContext({ viewport: DESKTOP_VIEWPORT });
  await context.grantPermissions(['microphone'], { origin: servers.origin });
  const page = await context.newPage();
  await page.goto(`${servers.origin}/capture`);
  await page.getByTestId('capture-start').click();

  // Wait for the first chunk to be stored server-side; the next one (3 s
  // timeslice) is what the discard will race.
  await waitForSnapshot(page, (s) => (s.savedThroughMs as number) >= 3_000, 60_000);
  const clientId = await page.evaluate(() => window.__studioCapture?.getClientId() ?? null);
  expect(clientId, 'client id seam').toBeTruthy();
  if (clientId) cleanupClients.push(clientId);

  // Hold the next chunk PUT so the discard provably lands while it is in
  // flight. When the controller aborts it, continue() fails; expected.
  let markIntercepted: (() => void) | null = null;
  const intercepted = new Promise<void>((resolve) => {
    markIntercepted = resolve;
  });
  await page.route('**/api/captures/*/chunks/*', async (route) => {
    markIntercepted?.();
    await new Promise((resolve) => setTimeout(resolve, 2_500));
    try {
      await route.continue();
    } catch {
      // The controller aborted the request when the owner discarded.
    }
  });
  await Promise.race([intercepted, page.waitForTimeout(10_000)]);

  await page.getByTestId('capture-discard').click();
  await page.getByTestId('capture-discard-confirm').getByText('Discard for good').click();

  // The screen returns to idle "Start recording" — no error, no "Try
  // again" that would silently start a new recording.
  await expect(page.locator('.capture')).toHaveAttribute('data-state', 'idle', {
    timeout: 15_000,
  });
  await expect(page.getByTestId('capture-idle')).toBeVisible();
  await expect(page.getByTestId('capture-start')).toBeVisible();
  await expect(page.getByTestId('capture-mic-error')).toHaveCount(0);

  // ...and stays idle: the aborted answer never resurrects an error, and
  // no "Send it" banner survives for the discarded recording (walk #1).
  await page.waitForTimeout(6_000);
  const snapshot = await page.evaluate(
    () => (window.__studioCapture?.getSnapshot() ?? {}) as Record<string, unknown>,
  );
  expect(snapshot.state).toBe('idle');
  expect(snapshot.error).toBeNull();
  const recovery = (snapshot.recovery ?? []) as Array<{ clientId: string }>;
  expect(recovery.map((item) => item.clientId)).not.toContain(clientId);
  await expect(
    page.locator(`[data-testid="capture-recovery"][data-client-id="${clientId}"]`),
  ).toHaveCount(0);
  await shot(page, 'discard-race-idle', DESKTOP_VIEWPORT);

  // The server really discarded it ("Discard for good" also drops files).
  const rows = dbQuery(`SELECT state FROM capture WHERE client_id = '${clientId}'`);
  expect(rows[0]?.state).toBe('discarded');

  await context.close();
});
