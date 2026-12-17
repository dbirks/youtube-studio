/**
 * Lost-typing e2e (review repair): a save reply that lands after newer
 * typing must not replace the draft. Text typed while a save is in flight —
 * and text typed just before a quick save answers — is kept, stays unsaved
 * and is saved next.
 */

import { expect, type Page, test } from '@playwright/test';
import { type MockOptionsC, mockApiC } from './fixtures-c';

const DESKTOP = { width: 1440, height: 900 };
const PUBLISH_PATH = '/projects/p1/publish?revision=r3';

async function openPublish(
  page: Page,
  viewport: { width: number; height: number },
  options: MockOptionsC = {},
  path = PUBLISH_PATH,
) {
  await page.setViewportSize(viewport);
  const requests = await mockApiC(page, options);
  await page.goto(path);
  await page.evaluate(() => document.fonts.ready);
  return requests;
}

test('text typed while a save is in flight is kept and saved', async ({ page }) => {
  const requests = await openPublish(page, DESKTOP, { saveDelayMs: 1500 });
  const title = page.getByTestId('publish-title');
  await title.fill('First version');
  await expect.poll(() => requests.put.length, { timeout: 5000 }).toBe(1);
  await title.fill('First version, and more');
  await page.waitForTimeout(4500);
  await expect(title).toHaveValue('First version, and more');
  expect(requests.put.at(-1)?.title).toBe('First version, and more');
});

test('text typed just before a quick save answers is kept and saved', async ({ page }) => {
  const requests = await openPublish(page, DESKTOP, { saveDelayMs: 300 });
  const title = page.getByTestId('publish-title');
  await title.fill('First version');
  await expect.poll(() => requests.put.length, { timeout: 5000, intervals: [20] }).toBe(1);
  await title.fill('First version, and more');
  await page.waitForTimeout(2500);
  await expect(title).toHaveValue('First version, and more');
  expect(requests.put.at(-1)?.title).toBe('First version, and more');
});
