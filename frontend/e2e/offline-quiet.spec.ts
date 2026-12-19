/**
 * Offline quietness (ui-compare2 item 1). Going offline used to fire a burst
 * of GET /api/home requests (the SSE stream replays the event history and
 * every event invalidates the home query; while the connection is dropping
 * those refetches fail instantly and stack up). The query layer now stays
 * quiet without a network and resumes with a single refetch on reconnect —
 * the same shape as the capture uploader. This goes offline for 10 s and
 * asserts the home query does not hammer the server.
 */

import { expect, test } from '@playwright/test';
import { BASE_URL, DESKTOP_VIEWPORT } from './constants';
import { mockApi } from './fixtures';

test('the home query stays quiet offline and resumes once on reconnect', async ({ page }) => {
  await page.setViewportSize(DESKTOP_VIEWPORT);
  await mockApi(page, { state: 'ready' });

  let homeRequests = 0;
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (url.pathname === '/api/home') homeRequests += 1;
  });

  await page.goto(`${BASE_URL}/`);
  await expect(page.getByTestId('home')).toBeVisible();
  await page.waitForTimeout(500);
  const beforeOffline = homeRequests;
  // The first load fetched the home data exactly once.
  expect(beforeOffline).toBe(1);

  // Offline for 10 s: nothing may hammer /api/home while navigator.onLine is
  // false. A retry storm would add hundreds of requests in milliseconds.
  await page.context().setOffline(true);
  await page.waitForTimeout(10_000);
  const duringOffline = homeRequests - beforeOffline;
  expect(duringOffline, 'quiet while offline').toBeLessThan(10);

  // Reconnect: the query resumes with a single refetch, then stays quiet.
  await page.context().setOffline(false);
  await expect
    .poll(() => homeRequests, { timeout: 8000, message: 'refetches once on reconnect' })
    .toBeGreaterThan(beforeOffline + duringOffline);
  const afterResume = homeRequests;
  await page.waitForTimeout(1500);
  // It resumed once — it did not start polling again.
  expect(homeRequests - afterResume).toBeLessThan(3);
});
