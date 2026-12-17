/**
 * Capture e2e #5: the ways a note could be lost that the first round missed.
 * Real browser, real server, no fake timers.
 */
import { expect, type Page, test } from '@playwright/test';
import {
  type CaptureServers,
  cleanupCaptures,
  dbQuery,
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

const elapsed = (page: Page, ms: number) =>
  waitForSnapshot(page, (s) => (s.elapsedMs as number) >= ms, ms + 30_000);

const clientIdOf = (page: Page) =>
  page.evaluate(() => window.__studioCapture?.getClientId() ?? null);

const stored = (clientId: string | null) =>
  dbQuery(
    `SELECT c.state, (SELECT count(*) FROM capture_chunk k WHERE k.capture_id = c.id) AS chunks
       FROM capture c WHERE c.client_id = '${clientId}'`,
  );

for (const viewport of [DESKTOP_VIEWPORT, PHONE_VIEWPORT]) {
  const label = `${viewport.width}x${viewport.height}`;

  test(`a note started and stopped offline is sent once online (${label})`, async ({ browser }) => {
    test.setTimeout(120_000);
    const context = await browser.newContext({ viewport, permissions: ['microphone'] });
    const page = await context.newPage();
    await page.goto(`${servers.origin}/capture`);
    await expect(page.getByTestId('capture-start')).toBeVisible();
    await context.setOffline(true);
    await page.getByTestId('capture-start').click();
    await elapsed(page, 12_000);
    const clientId = await clientIdOf(page);
    if (clientId) cleanupClients.push(clientId);
    await page.getByTestId('capture-stop').click();
    await page.waitForTimeout(2_000);
    await context.setOffline(false);
    await expect(page.getByTestId('capture-sent')).toBeVisible({ timeout: 45_000 });
    expect(stored(clientId)).toHaveLength(1);
    await context.close();
  });

  test(`a note recorded offline survives a closed tab and can be sent (${label})`, async ({
    browser,
  }) => {
    test.setTimeout(120_000);
    const context = await browser.newContext({ viewport, permissions: ['microphone'] });
    const page = await context.newPage();
    await page.goto(`${servers.origin}/capture`);
    await expect(page.getByTestId('capture-start')).toBeVisible();
    await context.setOffline(true);
    await page.getByTestId('capture-start').click();
    await elapsed(page, 12_000);
    const clientId = await clientIdOf(page);
    if (clientId) cleanupClients.push(clientId);
    await page.close();
    await context.setOffline(false);
    const reopened = await context.newPage();
    await reopened.goto(`${servers.origin}/capture`);
    const offer = reopened.locator(
      `[data-testid="capture-recovery"][data-client-id="${clientId}"]`,
    );
    await expect(offer).toBeVisible({ timeout: 20_000 });
    await offer.getByRole('button', { name: 'Send' }).click();
    await expect(offer).toBeHidden({ timeout: 30_000 });
    expect(stored(clientId)).toHaveLength(1);
    expect(Number(stored(clientId)[0]?.chunks)).toBeGreaterThanOrEqual(2);
    await context.close();
  });

  test(`full browser storage does not lose the note or block Stop (${label})`, async ({
    browser,
  }) => {
    test.setTimeout(120_000);
    const context = await browser.newContext({ viewport, permissions: ['microphone'] });
    const page = await context.newPage();
    await page.addInitScript(() => {
      const put = IDBObjectStore.prototype.put;
      IDBObjectStore.prototype.put = function (this: IDBObjectStore, value, key) {
        if (value && typeof value === 'object' && 'blob' in value) {
          throw new DOMException('storage is full', 'QuotaExceededError');
        }
        return key === undefined ? put.call(this, value) : put.call(this, value, key);
      } as typeof put;
    });
    await page.goto(`${servers.origin}/capture`);
    await page.getByTestId('capture-start').click();
    await elapsed(page, 12_000);
    const clientId = await clientIdOf(page);
    if (clientId) cleanupClients.push(clientId);
    await page.getByTestId('capture-stop').click();
    await expect(page.getByTestId('capture-sent')).toBeVisible({ timeout: 40_000 });
    expect(Number(stored(clientId)[0]?.chunks)).toBeGreaterThanOrEqual(2);
    await context.close();
  });

  test(`the mic on Home works after the connection drops (${label})`, async ({ browser }) => {
    test.setTimeout(60_000);
    const context = await browser.newContext({ viewport, permissions: ['microphone'] });
    const page = await context.newPage();
    await page.goto(servers.origin);
    await page.waitForLoadState('networkidle', { timeout: 5_000 }).catch(() => undefined);
    await context.setOffline(true);
    await page.getByRole('button', { name: 'New voice note' }).first().click({ timeout: 5_000 });
    const start = page.getByTestId('capture-start');
    if (await start.isVisible({ timeout: 2_000 }).catch(() => false)) await start.click();
    await elapsed(page, 3_000);
    await context.close();
  });
}
