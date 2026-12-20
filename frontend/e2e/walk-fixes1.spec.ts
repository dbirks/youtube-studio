/**
 * Walk-fixes1 (seen on the real app at d8f3c93, screenshots in
 * ~/.cache/pi-orch/youtube-studio/work/walk/):
 *  1. the Home ready card's thumbnail is never an empty dark box when the
 *     project's other videos have posters (the suggested/latest ready
 *     revision can be missing its poster);
 *  2. the phone hub counts videos, like the rest of the app;
 *  3. an unknown route is titled "Not found" on the phone header, the body
 *     keeps the plain line and "Back to Home", and "Not built yet." is gone;
 *  4. an unknown project on the phone review route gets the normal phone
 *     header (title "Project not found", back to Home, menu) and no
 *     duplicate heading in the body.
 * Mocked API throughout (e2e fixtures); phone and desktop viewports.
 */

import { expect, test } from '@playwright/test';
import { DESKTOP_VIEWPORT, NOT_FOUND_ROUTE, PHONE_VIEWPORT } from './constants';
import { mockApi } from './fixtures';

const SCREENSHOTS = 'out/screens';
const UNKNOWN_PROJECT = '00000000-0000-0000-0000-000000000000';

test.describe('home ready card poster', () => {
  test('desktop: the card shows the first ready poster when the latest has none', async ({
    page,
  }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await mockApi(page, { state: 'ready', homePosterGap: true });
    await page.goto('/');
    const thumb = page.locator('.ready-card__thumb');
    await expect(thumb.locator('img')).toBeVisible();
    await expect(thumb.locator('img')).toHaveAttribute('src', '/api/media/poster-1.png');
    await expect(thumb.locator('.poster__placeholder')).toHaveCount(0);
    await expect(thumb.locator('[data-testid="ready-poster-video"]')).toHaveCount(0);
    await page.screenshot({ path: `${SCREENSHOTS}/walk-fixes1-home-ready-1440x900.png` });
  });

  test('phone: the hub shows the first ready poster when the suggested has none', async ({
    page,
  }) => {
    await page.setViewportSize(PHONE_VIEWPORT);
    await mockApi(page, { state: 'ready', homePosterGap: true });
    await page.goto('/');
    const thumb = page.locator('.phone-ready__thumb');
    await expect(thumb.locator('img')).toBeVisible();
    await expect(thumb.locator('img')).toHaveAttribute('src', '/api/media/poster-1.png');
    await expect(thumb.locator('.poster__placeholder')).toHaveCount(0);
    await page.screenshot({ path: `${SCREENSHOTS}/walk-fixes1-home-phone-390x844.png` });
  });
});

test.describe('phone home wording', () => {
  test('the ready line counts videos, not candidates', async ({ page }) => {
    await page.setViewportSize(PHONE_VIEWPORT);
    await mockApi(page, { state: 'ready' });
    await page.goto('/');
    const line = page.locator('[data-testid="phone-ready"] .phone-ready__line');
    await expect(line).toContainText('3 videos');
    await expect(line).not.toContainText('candidates');
  });
});

test.describe('unknown route', () => {
  test('phone: the header says "Not found", the body the plain line, no placeholder text', async ({
    page,
  }) => {
    await page.setViewportSize(PHONE_VIEWPORT);
    await mockApi(page, { state: 'ready' });
    await page.goto(NOT_FOUND_ROUTE);
    const header = page.getByTestId('shell-header');
    await expect(header).toBeVisible();
    await expect(header.locator('.shell-header__phone-current')).toHaveText('Not found');
    await expect(page.getByTestId('header-back')).toHaveAttribute('href', '/');
    await expect(page.getByTestId('phone-menu-button')).toBeVisible();
    await expect(page.getByText('That page does not exist.')).toBeVisible();
    await expect(page.getByRole('link', { name: 'Back to Home' })).toHaveAttribute('href', '/');
    // The raw path segment is gone and the unbuilt placeholder never returns.
    await expect(page.getByText('definitely-not-a-route')).toHaveCount(0);
    await expect(page.getByText('Not built yet.')).toHaveCount(0);
    await expect(page.getByRole('heading')).toHaveCount(0);
    await page.screenshot({ path: `${SCREENSHOTS}/walk-fixes1-no-such-page-390x844.png` });
  });

  test('desktop: the body keeps the "Not found" heading', async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await mockApi(page, { state: 'ready' });
    await page.goto(NOT_FOUND_ROUTE);
    await expect(page.getByRole('heading', { name: 'Not found' })).toBeVisible();
    await expect(page.getByText('That page does not exist.')).toBeVisible();
    await expect(page.getByRole('link', { name: 'Back to Home' })).toHaveAttribute('href', '/');
    await expect(page.getByText('Not built yet.')).toHaveCount(0);
    await page.screenshot({ path: `${SCREENSHOTS}/walk-fixes1-no-such-page-1440x900.png` });
  });
});

test.describe('unknown project on the review route', () => {
  test('phone: the normal phone header appears and the body carries no duplicate heading', async ({
    page,
  }) => {
    await page.setViewportSize(PHONE_VIEWPORT);
    await mockApi(page, { state: 'ready', projectNotFound: true });
    await page.goto(`/projects/${UNKNOWN_PROJECT}/review`);
    const header = page.getByTestId('shell-header');
    await expect(header).toBeVisible();
    await expect(header.locator('.shell-header__phone-current')).toHaveText('Project not found');
    await expect(page.getByTestId('header-back')).toHaveAttribute('href', '/');
    await expect(page.getByTestId('phone-menu-button')).toBeVisible();
    await expect(page.getByTestId('project-not-found')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Project not found' })).toHaveCount(0);
    await expect(page.getByRole('link', { name: 'Go to Library' })).toBeVisible();
    await expect(page.getByText(UNKNOWN_PROJECT)).toHaveCount(0);
    await page.screenshot({
      path: `${SCREENSHOTS}/walk-fixes1-project-not-found-390x844.png`,
    });
  });

  test('desktop: the heading stays (the header did not change)', async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await mockApi(page, { state: 'ready', projectNotFound: true });
    await page.goto(`/projects/${UNKNOWN_PROJECT}/review`);
    await expect(page.getByRole('heading', { name: 'Project not found' })).toBeVisible();
    await expect(page.getByTestId('project-not-found')).toBeVisible();
  });
});
