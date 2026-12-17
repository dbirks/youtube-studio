/**
 * Narration screen e2e (handoff 05): the teleprompter shows the revision's
 * script, the synthetic voice is listed, and recording plus the takes list
 * say in plain words that the server has no narration endpoint yet (the
 * contract has none). Mock data (fixtures).
 */

import { expect, type Page, test } from '@playwright/test';
import { mockApi } from './fixtures';

const SCREENSHOTS = 'out/screens';

async function openNarrate(page: Page): Promise<void> {
  await mockApi(page, { state: 'ready' });
  await page.goto('/projects/p1/narrate');
  await page.evaluate(() => document.fonts.ready);
  await expect(page.getByTestId('narrate')).toBeVisible();
}

test.describe('narration', () => {
  test('the teleprompter shows the script with times', async ({ page }) => {
    await openNarrate(page);
    const lines = page.getByTestId('narrate-line');
    // The fixture revision has seven script lines.
    await expect(lines).toHaveCount(7);
    await expect(lines.first()).toContainText('0:00');
    // The first line is current (large), the rest readable.
    await expect(lines.first()).toHaveAttribute('data-state', 'current');
    await expect(lines.nth(2)).toHaveAttribute('data-state', 'upcoming');
    await expect(page.getByTestId('narrate-video')).toBeVisible();
  });

  test('recording and takes are unavailable in plain words', async ({ page }) => {
    await openNarrate(page);
    await expect(page.getByTestId('narrate-unavailable')).toContainText('not available yet');
    await expect(page.getByTestId('narrate-unavailable')).toContainText('no narration endpoint');
    await expect(page.getByTestId('narrate-takes-empty')).toContainText('No takes yet');
    // The synthetic voice is listed from the revision.
    await expect(page.getByTestId('narrate-take-synthetic')).toContainText('kokoro');
    await expect(page.getByTestId('narrate-take-synthetic')).toContainText('af_heart');
    // Nothing pretends to record: the record button is disabled.
    await expect(page.getByTestId('narrate-record')).toBeDisabled();
    await page.screenshot({ path: `${SCREENSHOTS}/narrate-1440x900.png` });
  });

  test('no revision yet: say so plainly', async ({ page }) => {
    await mockApi(page, { state: 'ready' });
    // The revision the narration would use does not exist: the screen says
    // so instead of showing an empty teleprompter.
    await page.route('**/api/revisions/**', (route) =>
      route.fulfill({
        status: 404,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ error: { code: 'not_found', message: 'No such revision.' } }),
      }),
    );
    await page.goto('/projects/p1/narrate');
    await expect(page.getByTestId('narrate-empty')).toBeVisible();
    await expect(page.getByTestId('narrate-empty')).toContainText('No revision to narrate yet');
  });
});
