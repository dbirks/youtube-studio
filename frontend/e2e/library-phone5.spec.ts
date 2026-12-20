/**
 * Round-5 phone Library acceptance checks (handoff screen 27, rules 4–6 and 9).
 * The fixtures are mocked; these tests exercise the real React screen and CSS.
 */

import { expect, type Locator, type Page, test } from '@playwright/test';
import { mockApiB } from './fixtures-b';

const SCREENSHOTS = 'out/screens';
const PHONE = { width: 390, height: 844 };

test.use({ viewport: PHONE, hasTouch: true });

async function openLibrary(page: Page): Promise<void> {
  await mockApiB(page);
  await page.goto('/library');
  await page.evaluate(() => document.fonts.ready);
  await expect(page.getByTestId('library')).toBeVisible();
}

async function expectNoHorizontalScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, 'horizontal overflow').toBeLessThanOrEqual(1);
}

/** A result row must be thumbnail | text | chevron, never a stacked card. */
async function expectHorizontalRow(
  row: Locator,
  thumbnailSelector: string,
  bodySelector: string,
): Promise<void> {
  await expect(row.locator(thumbnailSelector)).toBeVisible();
  await expect(row.locator(bodySelector)).toBeVisible();
  await expect(row.locator('.library__row-chevron')).toBeVisible();
  expect(await row.evaluate((element) => getComputedStyle(element).flexDirection)).toBe('row');

  const rowBox = await row.boundingBox();
  const thumbnailBox = await row.locator(thumbnailSelector).boundingBox();
  const bodyBox = await row.locator(bodySelector).boundingBox();
  const chevronBox = await row.locator('.library__row-chevron').boundingBox();
  if (rowBox === null || thumbnailBox === null || bodyBox === null || chevronBox === null) {
    throw new Error('Expected visible result-row geometry');
  }
  expect(rowBox.height).toBeGreaterThanOrEqual(44);
  expect(thumbnailBox.x + thumbnailBox.width).toBeLessThanOrEqual(bodyBox.x);
  expect(bodyBox.x + bodyBox.width).toBeLessThanOrEqual(chevronBox.x);
  const thumbnailCenter = thumbnailBox.y + thumbnailBox.height / 2;
  const bodyCenter = bodyBox.y + bodyBox.height / 2;
  expect(Math.abs(thumbnailCenter - bodyCenter)).toBeLessThanOrEqual(2);
}

test('phone search is full width and filter chips stay on one scrolling line', async ({
  page,
}, testInfo) => {
  testInfo.skip(testInfo.project.name !== 'phone', 'phone layout acceptance check');
  await openLibrary(page);

  const search = page.getByTestId('library-search');
  const searchBox = await search.boundingBox();
  const mainBox = await page.getByTestId('shell-main').boundingBox();
  if (searchBox === null || mainBox === null) throw new Error('Missing search geometry');
  expect(searchBox.height).toBe(48);
  expect(Math.abs(searchBox.x - (mainBox.x + 16))).toBeLessThanOrEqual(1);
  expect(Math.abs(searchBox.width - (mainBox.width - 32))).toBeLessThanOrEqual(1);
  expect(await search.evaluate((element) => getComputedStyle(element).fontSize)).toBe('16px');
  await expect(page.locator('.library__title-row h1')).toBeHidden();

  const filters = page.locator('.library__filters');
  const metrics = await filters.evaluate((element) => ({
    clientWidth: element.clientWidth,
    scrollWidth: element.scrollWidth,
    flexWrap: getComputedStyle(element).flexWrap,
    overflowX: getComputedStyle(element).overflowX,
  }));
  expect(metrics.flexWrap).toBe('nowrap');
  expect(metrics.overflowX).toBe('auto');
  expect(metrics.scrollWidth).toBeGreaterThan(metrics.clientWidth);

  const chips = filters.locator('.chip');
  const chipBoxes = await chips.evaluateAll((elements) =>
    elements.map((element) => {
      const rect = element.getBoundingClientRect();
      return {
        top: Math.round(rect.top),
        height: rect.height,
        fontSize: Number.parseFloat(getComputedStyle(element).fontSize),
      };
    }),
  );
  expect(new Set(chipBoxes.map((box) => box.top)).size).toBe(1);
  for (const box of chipBoxes) {
    expect(box.height).toBeGreaterThanOrEqual(44);
    expect(box.fontSize).toBeGreaterThanOrEqual(14);
  }
  await expectNoHorizontalScroll(page);
  await page.screenshot({ path: `${SCREENSHOTS}/round5-phone-library5-search.png` });
  await filters.evaluate((element) => {
    element.scrollLeft = element.scrollWidth;
  });
  expect(await filters.evaluate((element) => element.scrollLeft)).toBeGreaterThan(0);
});

test('phone project and text-hit results are horizontal rows with highlighted matches', async ({
  page,
}, testInfo) => {
  testInfo.skip(testInfo.project.name !== 'phone', 'phone layout acceptance check');
  await openLibrary(page);

  const cards = page.getByTestId('library-card');
  await expect(cards).toHaveCount(4);
  for (let index = 0; index < 4; index += 1) {
    await expectHorizontalRow(cards.nth(index), '.library__card-thumb', '.library__card-body');
  }

  await page.getByTestId('library-search').fill('paged');
  const hits = page.getByTestId('library-hit');
  await expect(hits).toHaveCount(4);
  for (let index = 0; index < 4; index += 1) {
    await expectHorizontalRow(hits.nth(index), '.library__hit-thumb', '.library__hit-body');
  }
  const marks = page.locator('.library__mark');
  await expect(marks).toHaveCount(4);
  await expect(marks.first()).toHaveText('paged');
  await expect(hits.first().locator('.library__hit-text')).toContainText('paged blocks');
  await expectNoHorizontalScroll(page);
  await page.screenshot({ path: `${SCREENSHOTS}/round5-phone-library5-hits.png` });
});
