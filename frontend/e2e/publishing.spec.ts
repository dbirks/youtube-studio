/**
 * Publishing screen e2e (docs/contracts/app.md, GET /api/publishing):
 * the list of uploads and drafts with plain state words, the YouTube link
 * when a video is out, drafts linking back to their publish page, and the
 * loading, empty, error and endpoint-down states. Screenshots into
 * out/screens/. Fixtures from e2e/fixtures-c (mock data).
 */

import { expect, type Page, test } from '@playwright/test';
import { type MockOptionsC, mockApiC } from './fixtures-c';

const SCREENSHOTS = 'out/screens';
const DESKTOP = { width: 1440, height: 900 };
const PHONE = { width: 390, height: 844 };

async function openPublishing(
  page: Page,
  viewport: { width: number; height: number },
  options: MockOptionsC = {},
) {
  await page.setViewportSize(viewport);
  const requests = await mockApiC(page, options);
  await page.goto('/publishing');
  await page.evaluate(() => document.fonts.ready);
  return requests;
}

async function expectNoHorizontalScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, 'horizontal overflow').toBeLessThanOrEqual(1);
}

test.describe('publishing: list', () => {
  test('uploads and drafts with state and link', async ({ page }) => {
    await openPublishing(page, DESKTOP);
    await expect(page.getByTestId('publishing')).toBeVisible();
    const rows = page.getByTestId('publishing-row');
    await expect(rows).toHaveCount(3);
    // States in words, never raw ids or JSON.
    await expect(rows.nth(0)).toContainText('Uploading');
    await expect(rows.nth(1)).toContainText('Published');
    await expect(rows.nth(2)).toContainText('Draft');
    // Published item links out; the draft links back to its publish page.
    await expect(rows.nth(1).getByTestId('publishing-youtube-link')).toHaveAttribute(
      'href',
      'https://youtube.com/watch?v=done01',
    );
    await expect(rows.nth(2).getByTestId('publishing-open-link')).toHaveAttribute(
      'href',
      '/projects/p2/publish?revision=r1',
    );
    const body = (await page.textContent('body')) ?? '';
    expect(body).not.toContain('"revision_id"');
    await page.screenshot({ path: `${SCREENSHOTS}/publishing-list-desktop.png`, fullPage: true });
  });

  test('phone: one column, no horizontal scroll', async ({ page }) => {
    await openPublishing(page, PHONE);
    await expect(page.getByTestId('publishing-row')).toHaveCount(3);
    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/publishing-list-phone.png`, fullPage: true });
  });

  test('empty, request error and endpoint-down states', async ({ page }) => {
    await openPublishing(page, DESKTOP, { publishingState: 'empty' });
    await expect(page.getByTestId('publishing-empty')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/publishing-empty.png` });

    await openPublishing(page, DESKTOP, { publishingState: 'error' });
    await expect(page.getByTestId('publishing-error')).toBeVisible();

    await openPublishing(page, DESKTOP, { publishingState: 'down' });
    await expect(page.getByTestId('publishing-down')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/publishing-down.png` });
  });

  test('loading state', async ({ page }) => {
    await page.setViewportSize(DESKTOP);
    await mockApiC(page, {});
    await page.route('**/api/publishing', async (route) => {
      await new Promise((resolveSleep) => setTimeout(resolveSleep, 1200));
      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'application/json' },
        body: '{"items":[]}',
      });
    });
    await page.goto('/publishing');
    await expect(page.getByTestId('publishing-loading')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/publishing-loading.png` });
  });
});
