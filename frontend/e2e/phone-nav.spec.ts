/**
 * Phone navigation (walk item #3): Library and Settings are dead ends on a
 * 390px phone — no back, no menu. The phone header now has a back link
 * (Home for top-level pages) and a menu with the round-5 destinations and
 * the current project, as 56px rows.
 */

import { expect, test } from '@playwright/test';
import { mockApi } from './fixtures';

test('phone Library has a back link and a menu reaching Home, Library and Settings', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mockApi(page, { state: 'ready' });
  await page.goto('/library');
  await expect(page.getByTestId('header-back')).toHaveAttribute('href', '/');
  await page.getByTestId('phone-menu-button').click();
  const panel = page.getByTestId('phone-menu-panel');
  await expect(panel).toBeVisible();
  await expect(panel.getByRole('link', { name: 'Home' })).toHaveAttribute('href', '/');
  await expect(panel.getByRole('link', { name: 'Library' })).toHaveAttribute('href', '/library');
  await expect(panel.getByRole('link', { name: 'Settings' })).toHaveAttribute('href', '/settings');
  // Every menu target is a 56px row (phone rule 10).
  for (const link of await panel.getByRole('link').all()) {
    await expect(link).toHaveCSS('min-height', '56px');
  }
  await panel.getByRole('link', { name: 'Settings' }).click();
  await expect(page).toHaveURL(/\/settings/);
  await expect(page.getByTestId('header-back')).toHaveAttribute('href', '/');
});

test('phone Versions menu includes the current project', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mockApi(page, { state: 'ready' });
  await page.goto('/projects/p1/versions');
  await page.getByTestId('phone-menu-button').click();
  const panel = page.getByTestId('phone-menu-panel');
  await expect(panel).toBeVisible();
  const current = panel.getByRole('link', { name: 'KV cache growth' });
  await expect(current).toBeVisible();
  await expect(current).toHaveAttribute('href', '/projects/p1/review');
});
