/** Round-5 phone header rules 1 and 10, and Versions screen 26 / rule 3. */

import { expect, type Page, test } from '@playwright/test';
import { mockApi } from './fixtures';

const PHONE = { width: 390, height: 844 };
const SCREENSHOTS = 'out/screens';

async function open(page: Page, path: string, testId: string): Promise<void> {
  await page.setViewportSize(PHONE);
  await mockApi(page, { state: 'ready' });
  await page.goto(path);
  await expect(page.getByTestId(testId)).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
}

const PAGES = [
  { path: '/projects/p1/compare', testId: 'compare', title: 'Compare' },
  { path: '/projects/p1/versions', testId: 'versions', title: 'Versions' },
  { path: '/projects/p1/narrate', testId: 'narrate', title: 'Record narration' },
  { path: '/conversation', testId: 'conversation', title: 'Conversation' },
  { path: '/publishing', testId: 'publishing', title: 'Publishing' },
] as const;

test('phone pages have one header title/back link and no body H1 or second back link', async ({
  page,
}) => {
  await page.setViewportSize(PHONE);
  await mockApi(page, { state: 'ready' });
  for (const entry of PAGES) {
    await page.goto(entry.path);
    await expect(page.getByTestId(entry.testId)).toBeVisible();
    await expect(page.locator('h1')).toHaveCount(0);
    await expect(page.getByRole('link', { name: /←|Back to / })).toHaveCount(0);
    await expect(page.getByTestId('header-back')).toHaveCount(1);
    await expect(page.locator('.shell-header__phone-current')).toHaveText(entry.title);
    await expect(page.getByTestId('running-pill')).toHaveText('2');
    await expect(page.getByTestId('running-pill')).toHaveAttribute('aria-label', '2 running');
    await expect(page.getByTestId('phone-menu-button')).toBeVisible();
    const back = await page.getByTestId('header-back').boundingBox();
    expect(back?.height ?? 0).toBeGreaterThanOrEqual(44);
    await page.screenshot({
      path: `${SCREENSHOTS}/round5-headers-phone5-${entry.testId}.png`,
    });
  }
});

test('phone menu lists all destinations and the current project as 56px rows', async ({ page }) => {
  await open(page, '/projects/p1/versions', 'versions');
  await page.getByTestId('phone-menu-button').click();
  const panel = page.getByTestId('phone-menu-panel');
  await expect(panel).toBeVisible();
  const links = panel.getByRole('link');
  await expect(links).toHaveCount(6);
  expect(await links.allTextContents()).toEqual([
    'Home',
    'Library',
    'Publishing',
    'Conversation',
    'Settings',
    'KV cache growth',
  ]);
  await expect(panel.getByRole('link', { name: 'Publishing' })).toHaveAttribute(
    'href',
    '/publishing',
  );
  await expect(panel.getByRole('link', { name: 'Conversation' })).toHaveAttribute(
    'href',
    '/conversation',
  );
  await expect(panel.getByRole('link', { name: 'KV cache growth' })).toHaveAttribute(
    'href',
    '/projects/p1/review',
  );
  for (const link of await links.all()) {
    const box = await link.boundingBox();
    expect(box?.height).toBe(56);
    const label = link.locator('.phone-menu__label');
    expect(
      await label.evaluate((element) => element.scrollWidth <= element.clientWidth),
      (await label.textContent()) ?? undefined,
    ).toBe(true);
  }
  await page.screenshot({ path: `${SCREENSHOTS}/round5-headers-phone5-menu.png` });
});

test('Versions has one video picker, not wrapping candidate chips', async ({ page }) => {
  await open(page, '/projects/p1/versions', 'versions');
  const picker = page.getByTestId('versions-video-picker');
  await expect(picker).toBeVisible();
  await expect(picker).toHaveValue('c1');
  await expect(picker).toHaveAttribute('title', 'Growing shelf · 1 of 5');
  await expect(picker.locator('option')).toHaveCount(5);
  await expect(page.locator('.versions__video-picker-count')).toHaveText('1 of 5');
  await expect(page.locator('.versions__candidates')).toHaveCount(0);
  await expect(page.locator('.versions__preview')).toBeHidden();
  const pickerBox = await picker.boundingBox();
  expect(pickerBox?.height).toBe(48);
  await expect(page.getByTestId('versions-row')).toHaveCount(3);
  await page.screenshot({ path: `${SCREENSHOTS}/round5-headers-phone5-versions-picker.png` });

  await picker.selectOption('c2');
  await expect(page).toHaveURL(/\/projects\/p1\/versions\?candidate=c2$/);
  await expect(picker).toHaveValue('c2');
  await expect(picker).toHaveAttribute('title', 'Bytes per token · 2 of 5');
  await expect(page.locator('.versions__video-picker-count')).toHaveText('2 of 5');
  await expect(page.getByTestId('versions-row')).toHaveCount(1);
});
