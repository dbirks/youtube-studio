/**
 * Round-5 phone Settings acceptance checks (handoff screens 24–25, rules 7
 * and 8). The fixtures are mocked; these tests exercise the real React
 * screens and CSS at 390×844.
 *
 * - The settings landing is an index: grouped 56px rows, label left, current
 *   value right, chevron — no pill row (rule 2). "not connected" is the only
 *   needs-you value (rule 8).
 * - A section is its own page: the header says the section, its back goes to
 *   the index, fields are full width 48px tall with 16px input text.
 * - The save bar appears only when something changed ("1 unsaved change ·
 *   Undo · Save"), Save posts once, and the back link returns to the index.
 */

import { expect, type Page, test } from '@playwright/test';
import { mockApi } from './fixtures';
import { mockApiC } from './fixtures-c';

const SCREENSHOTS = 'out/screens';
const PHONE = { width: 390, height: 844 };

test.use({ viewport: PHONE, hasTouch: true });

async function expectNoHorizontalScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, 'horizontal overflow').toBeLessThanOrEqual(1);
}

async function openIndex(page: Page): Promise<void> {
  await mockApi(page, { state: 'ready' });
  await page.goto('/settings');
  await page.evaluate(() => document.fonts.ready);
  await expect(page.getByTestId('settings-index')).toBeVisible();
}

test('phone Settings is a grouped index of six rows, not pill buttons', async ({
  page,
}, testInfo) => {
  testInfo.skip(testInfo.project.name !== 'phone', 'phone layout acceptance check');
  await openIndex(page);

  // No menu, no pill row: the index replaces the desktop menu on the phone.
  await expect(page.getByTestId('settings-menu')).toHaveCount(0);
  await expect(page.locator('.settings__menu-item')).toHaveCount(0);

  // The three groups from the design, in order.
  const groups = page.locator('.settings-index__group-label');
  await expect(groups).toHaveCount(3);
  await expect(groups.nth(0)).toHaveText('Making videos');
  await expect(groups.nth(1)).toHaveText('Machines');
  await expect(groups.nth(2)).toHaveText('Publishing');

  // Six rows with their current values.
  const rows: [string, string][] = [
    ['voices', 'af_heart'],
    ['guidance', 'no version yet'],
    ['proactive', 'ask first'],
    ['models', 'not set'],
    ['limits', '3 at once'],
    ['channel', 'not connected'],
  ];
  for (const [slug, value] of rows) {
    const row = page.getByTestId(`settings-index-row-${slug}`);
    await expect(row).toBeVisible();
    await expect(row).toHaveCSS('min-height', '56px');
    await expect(row).toHaveCSS('flex-direction', 'row');
    await expect(page.getByTestId(`settings-index-value-${slug}`)).toHaveText(value);
    // Label left, value right, chevron: the row lays out horizontally.
    const labelBox = await row.locator('.settings-index__label').boundingBox();
    const valueBox = await row.locator('.settings-index__value').boundingBox();
    const chevronBox = await row.locator('.settings-index__chevron').boundingBox();
    if (labelBox === null || valueBox === null || chevronBox === null) {
      throw new Error('Expected visible row geometry');
    }
    expect(labelBox.x + labelBox.width).toBeLessThanOrEqual(valueBox.x);
    expect(valueBox.x + valueBox.width).toBeLessThanOrEqual(chevronBox.x);
  }

  // Rule 8: needs-you only for the channel that needs the owner.
  const channelValue = page.getByTestId('settings-index-value-channel');
  await expect(channelValue).toHaveCSS('color', 'rgb(255, 176, 143)');
  const voiceValue = page.getByTestId('settings-index-value-voices');
  await expect(voiceValue).toHaveCSS('color', 'rgb(158, 162, 172)');

  await expectNoHorizontalScroll(page);
  await page.screenshot({
    path: `${SCREENSHOTS}/round5-settings5-index.png`,
    fullPage: true,
  });
});

test('a section page: header says the section, fields are 48px/16px, save bar on change, Save, back', async ({
  page,
}, testInfo) => {
  testInfo.skip(testInfo.project.name !== 'phone', 'phone layout acceptance check');
  const requests = await mockApiC(page);
  await page.goto('/settings');
  await expect(page.getByTestId('settings-index')).toBeVisible();

  // Open the Limits and queues section from its row.
  await page.getByTestId('settings-index-row-limits').click();
  await page.waitForURL('**/settings/limits');
  await expect(page.getByTestId('shell-header')).toContainText('Limits and queues');
  await expect(page.getByTestId('header-back')).toHaveAttribute('href', '/settings');
  // Rule 1: the body does not repeat the title as a heading.
  await expect(page.locator('.settings__section h2')).toHaveCount(0);

  // Fields: full width, 48px tall, 16px input text (rule 9 stops iOS zoom).
  const tasks = page.getByTestId('settings-max-concurrent');
  await expect(tasks).toHaveValue('3');
  await expect(tasks).toHaveCSS('font-size', '16px');
  const box = await tasks.boundingBox();
  expect(box?.height ?? 0).toBeGreaterThanOrEqual(48);
  expect(box?.width ?? 0).toBeGreaterThan(300);

  // No save bar until something changed (rule 7: no disabled grey Save).
  await expect(page.getByTestId('settings-save-bar')).toHaveCount(0);

  await tasks.fill('5');
  const bar = page.getByTestId('settings-save-bar');
  await expect(bar).toBeVisible();
  await expect(page.getByTestId('settings-save-count')).toHaveText('1 unsaved change');
  await expect(bar).toHaveCSS('position', 'fixed');
  await page.screenshot({
    path: `${SCREENSHOTS}/round5-settings5-section.png`,
    fullPage: true,
  });

  // Save posts once and the bar goes away.
  await page.getByTestId('settings-save').click();
  await expect.poll(() => requests.settingsPut.length).toBe(1);
  expect(requests.settingsPut[0]?.section).toBe('limits');
  await expect(page.getByTestId('settings-save-note')).toBeVisible();
  await expect(bar).toHaveCount(0);

  // Back goes to the Settings index.
  await page.getByTestId('header-back').click();
  await page.waitForURL('**/settings');
  await expect(page.getByTestId('settings-index')).toBeVisible();
});

test('Undo in the save bar restores the loaded values', async ({ page }, testInfo) => {
  testInfo.skip(testInfo.project.name !== 'phone', 'phone layout acceptance check');
  const requests = await mockApiC(page);
  await page.goto('/settings/limits');
  const tasks = page.getByTestId('settings-max-concurrent');
  await expect(tasks).toHaveValue('3');
  await tasks.fill('7');
  await expect(page.getByTestId('settings-save-count')).toHaveText('1 unsaved change');
  await page.getByTestId('settings-save-undo').click();
  await expect(page.getByTestId('settings-save-bar')).toHaveCount(0);
  await expect(tasks).toHaveValue('3');
  expect(requests.settingsPut).toHaveLength(0);
});
