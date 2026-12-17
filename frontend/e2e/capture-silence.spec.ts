/**
 * Capture e2e #1 — silent input (runs with the silence fake-audio fixture).
 *
 * Real time, no fake timers: warning at ~8 s, auto-pause at ~30 s, and
 * stopping sends nothing to the director — no transcription job exists.
 * Runs at both 1440x900 and 390x844.
 */
import { expect, test } from '@playwright/test';
import {
  type CaptureServers,
  cleanupCaptures,
  dbQuery,
  seedInterruptedCaptures,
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

  test(`silence warns, auto-pauses, sends nothing (${label})`, async ({ browser }) => {
    test.setTimeout(180_000);
    const context = await browser.newContext({ viewport });
    await context.grantPermissions(['microphone'], { origin: servers.origin });
    const page = await context.newPage();
    await page.goto(`${servers.origin}/capture`);
    await shot(page, 'idle', viewport);

    await page.getByTestId('capture-start').click();

    // ~8 s of silence: "I'm not hearing anything" warning.
    await expect(page.getByTestId('capture-silence')).toBeVisible({
      timeout: 16_000,
    });
    await shot(page, 'silence-warning', viewport);

    // ~30 s of silence: auto-pause; only an explicit tap resumes.
    await expect(page.getByTestId('capture-auto-paused')).toBeVisible({
      timeout: 45_000,
    });
    await shot(page, 'auto-paused', viewport);

    // Stopping a recording where nothing was heard sends nothing.
    await page.getByTestId('capture-stop').click();
    await expect(page.getByTestId('capture-nothing-heard')).toBeVisible({
      timeout: 30_000,
    });
    await shot(page, 'nothing-heard', viewport);
    await expect(page.getByTestId('capture-sent')).toHaveCount(0);

    const clientId = await page.evaluate(() => window.__studioCapture?.getClientId() ?? null);
    expect(clientId, 'client id seam').toBeTruthy();
    if (clientId) cleanupClients.push(clientId);

    const captures = dbQuery(`SELECT state FROM capture WHERE client_id = '${clientId}'`);
    expect(captures).toHaveLength(1);
    expect(captures[0]?.state).toBe('discarded');

    const jobs = dbQuery(
      `SELECT count(*) AS n FROM transcription_job
        WHERE capture_id = (SELECT id FROM capture WHERE client_id = '${clientId}')`,
    );
    expect(jobs[0]?.n).toBe(0);

    await context.close();
  });
}

test(`with five interrupted recordings every control stays inside 390x844 (390x844)`, async ({
  browser,
}) => {
  test.setTimeout(180_000);
  const seeded = await seedInterruptedCaptures(servers.origin, 5);
  const seededIds = seeded.map((item) => item.clientId);
  const cleanupIds = [...seededIds];
  const context = await browser.newContext({ viewport: PHONE_VIEWPORT });
  await context.grantPermissions(['microphone'], { origin: servers.origin });
  const page = await context.newPage();
  let createdClientId: string | null = null;

  const assertInside = async (testId: string, label: string) => {
    const box = await page.getByTestId(testId).boundingBox();
    expect(box, `${label} has a box`).not.toBeNull();
    expect(box?.x ?? -1, `${label} left`).toBeGreaterThanOrEqual(0);
    expect(box?.y ?? -1, `${label} top`).toBeGreaterThanOrEqual(0);
    expect((box?.x ?? 0) + (box?.width ?? 0), `${label} right`).toBeLessThanOrEqual(
      PHONE_VIEWPORT.width + 0.5,
    );
    expect((box?.y ?? 0) + (box?.height ?? 0), `${label} bottom`).toBeLessThanOrEqual(
      PHONE_VIEWPORT.height + 0.5,
    );
    return box;
  };

  const assertLiveLayout = async (label: string) => {
    expect(
      await page.locator('[data-testid="capture-recovery"]').count(),
      `${label}: no offers while recording`,
    ).toBe(0);
    const timer = await assertInside('capture-timer', `${label} timer`);
    expect(timer?.y ?? 999, `${label}: timer near the top`).toBeLessThan(230);
    const stop = await assertInside('capture-stop', `${label} stop`);
    const pause = await assertInside('capture-pause', `${label} pause`);
    expect(
      (stop?.y ?? 0) + (stop?.height ?? 0),
      `${label}: stop fixed at the bottom`,
    ).toBeGreaterThan(PHONE_VIEWPORT.height - 110);
    expect(
      (pause?.y ?? 0) + (pause?.height ?? 0),
      `${label}: pause fixed at the bottom`,
    ).toBeGreaterThan(PHONE_VIEWPORT.height - 130);
  };

  try {
    await page.goto(`${servers.origin}/capture`);
    await waitForSnapshot(
      page,
      (snapshot) => {
        const offers = (snapshot.recovery ?? []) as Array<{ clientId: string }>;
        return seededIds.every((id) => offers.some((offer) => offer.clientId === id));
      },
      20_000,
    );

    // Idle: newest offer is one compact row; the other four are behind the
    // "4 more interrupted recordings" summary and stay collapsed.
    await expect(page.getByTestId('capture-idle')).toBeVisible();
    await expect(page.getByTestId('capture-offers')).toBeVisible();
    const details = page.getByTestId('capture-more-offers');
    await expect(details.locator('summary')).toContainText(/\d+ more interrupted recordings/);
    const rows = page.locator('[data-testid="capture-recovery"]');
    const visibleRows = await rows.evaluateAll(
      (elements) =>
        elements.filter((element) => (element as HTMLElement).offsetParent !== null).length,
    );
    expect(visibleRows, 'one compact offer row while idle').toBe(1);
    await assertInside('capture-offers', 'idle offers');
    await shot(page, 'recovery-many', PHONE_VIEWPORT);
    await details.locator('summary').click();
    await expect(details).toHaveJSProperty('open', true);
    const expandedRows = await rows.evaluateAll(
      (elements) =>
        elements.filter((element) => (element as HTMLElement).offsetParent !== null).length,
    );
    expect(expandedRows, 'the summary reveals the older offers').toBeGreaterThanOrEqual(5);
    await shot(page, 'recovery-many-open', PHONE_VIEWPORT);
    await details.locator('summary').click();
    await expect(details).toHaveJSProperty('open', false);

    await page.getByTestId('capture-start').click();
    await waitForSnapshot(page, (snapshot) => (snapshot.elapsedMs as number) >= 2_500, 30_000);
    createdClientId = await page.evaluate(() => window.__studioCapture?.getClientId() ?? null);
    await assertLiveLayout('recording');
    await shot(page, 'recording-many-offers', PHONE_VIEWPORT);

    await page.getByTestId('capture-pause').click();
    await expect(page.locator('.capture')).toHaveAttribute('data-state', 'paused');
    await assertLiveLayout('paused');

    await page.getByTestId('capture-pause').click();
    await expect(page.locator('.capture')).toHaveAttribute('data-state', 'recording');

    await context.setOffline(true);
    await expect(page.getByTestId('capture-offline')).toBeVisible({ timeout: 5_000 });
    await assertLiveLayout('offline');
    await assertInside('capture-offline', 'offline banner');
    await shot(page, 'offline-many-offers', PHONE_VIEWPORT);
    await context.setOffline(false);
    await waitForSnapshot(page, (snapshot) => !(snapshot.offline as boolean), 10_000);

    await expect(page.getByTestId('capture-silence')).toBeVisible({ timeout: 16_000 });
    await assertLiveLayout('silent warning');
    await assertInside('capture-silence', 'silence banner');
    await shot(page, 'warning-many-offers', PHONE_VIEWPORT);

    await expect(page.getByTestId('capture-auto-paused')).toBeVisible({ timeout: 45_000 });
    await assertLiveLayout('auto paused');
    await assertInside('capture-auto-paused', 'auto-paused banner');
    await shot(page, 'auto-paused-many-offers', PHONE_VIEWPORT);
  } finally {
    cleanupCaptures([...cleanupIds, createdClientId]);
    await context.close();
  }
});
