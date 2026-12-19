import { expect, test } from '@playwright/test';
import { DESKTOP_VIEWPORT, PHONE_VIEWPORT } from './constants';
import { mockApi } from './fixtures';

/**
 * Layout assertions taken from the handoff text and canvas files
 * (ANav.dc.html, R2-home.dc.html, R2-phone-home.dc.html) via
 * getComputedStyle / getBoundingClientRect, plus full-viewport screenshots
 * of / at both sizes into out/. All pages run against the mock API.
 */

const RGB_BG = 'rgb(14, 15, 18)'; // --bg
const RGB_PANEL = 'rgb(18, 20, 24)'; // --panel
const RGB_TEXT = 'rgb(236, 237, 239)'; // --text (focus ring colour)

test.describe('desktop layout', () => {
  test.use({ viewport: DESKTOP_VIEWPORT });

  test('home geometry, colours, fonts, focus ring', async ({ page }) => {
    await mockApi(page, { state: 'ready' });
    await page.goto('/');
    await page.evaluate(() => document.fonts.ready);
    // A built page shows its real heading, not a placeholder (visual review 13).
    await expect(page.getByText('READY FOR YOU')).toBeVisible();

    // Header is 56px.
    const header = page.getByTestId('shell-header');
    const headerBox = await header.boundingBox();
    expect(headerBox?.height).toBe(56);

    // Side menu is 240px; nav items are 40px tall.
    const side = page.getByTestId('shell-side');
    const sideBox = await side.boundingBox();
    expect(sideBox?.width).toBe(240);
    const navItem = page.getByTestId('side-nav-item').first();
    const navBox = await navItem.boundingBox();
    expect(navBox?.height).toBe(40);

    // Page and panel background colours.
    const mainBg = await page
      .getByTestId('shell-main')
      .evaluate((el) => getComputedStyle(el.closest('.shell') ?? el).backgroundColor);
    expect(mainBg).toBe(RGB_BG);
    const panelBg = await page
      .getByTestId('shell-panel')
      .evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(panelBg).toBe(RGB_PANEL);

    // Plex Sans and Mono actually loaded and applied.
    const fontsLoaded = await page.evaluate(async () => {
      await document.fonts.load('16px "IBM Plex Sans"');
      await document.fonts.load('16px "IBM Plex Mono"');
      return {
        sans: document.fonts.check('16px "IBM Plex Sans"'),
        mono: document.fonts.check('16px "IBM Plex Mono"'),
      };
    });
    expect(fontsLoaded.sans).toBe(true);
    expect(fontsLoaded.mono).toBe(true);
    const wordmarkFont = await page
      .getByText('STUDIO')
      .evaluate((el) => getComputedStyle(el).fontFamily);
    expect(wordmarkFont).toContain('IBM Plex Mono');
    const bodyFont = await page.evaluate(() => getComputedStyle(document.body).fontFamily);
    expect(bodyFont).toContain('IBM Plex Sans');

    // Focus ring: 2px text colour, 2px offset, on keyboard focus.
    await page.keyboard.press('Tab');
    const ring = await page.evaluate(() => {
      const el = document.activeElement;
      if (!el) return null;
      const style = getComputedStyle(el);
      return {
        tag: el.tagName,
        width: style.outlineWidth,
        style: style.outlineStyle,
        color: style.outlineColor,
        offset: style.outlineOffset,
      };
    });
    expect(ring).not.toBeNull();
    expect(ring?.width).toBe('2px');
    expect(ring?.style).toBe('solid');
    expect(ring?.color).toBe(RGB_TEXT);
    expect(ring?.offset).toBe('2px');
  });

  test('screenshot of / at 1440x900', async ({ page }) => {
    await mockApi(page, { state: 'ready' });
    await page.goto('/');
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: 'out/home-1440x900.png' });
  });
});

test.describe('phone layout', () => {
  test.use({ viewport: PHONE_VIEWPORT });

  test('phone header: STUDIO, running pill and menu button, content below it', async ({ page }) => {
    await mockApi(page, { state: 'ready' });
    await page.goto('/');
    await expect(page.getByTestId('shell-side')).toBeHidden();
    // Phone Home header: STUDIO, "N running" and the phone menu button
    // (canvas R2-phone-home.dc.html, visual review 3; the menu arrived with
    // the phone-menu walk, so the right edge is no longer a bare 16px).
    await expect(page.getByTestId('phone-running')).toHaveText('2 running');
    await expect(page.getByLabel('Breadcrumb')).toHaveCount(0);
    const header = page.getByTestId('shell-header');
    const headerBox = await header.boundingBox();
    const wordmark = await header.getByText('STUDIO').boundingBox();
    const running = await page.getByTestId('phone-running').boundingBox();
    const menu = await page.getByTestId('phone-menu-button').boundingBox();
    expect(headerBox).not.toBeNull();
    expect(wordmark).not.toBeNull();
    expect(running).not.toBeNull();
    expect(menu).not.toBeNull();
    // Header stays slim: at most 72px tall.
    expect(headerBox?.height ?? 0).toBeLessThanOrEqual(72);
    // Touch targets are at least 44px. "N running" on phone Home is
    // informational text, not a link, so it only has to sit inside the
    // header without overlapping its neighbours.
    expect(wordmark?.height ?? 0).toBeGreaterThanOrEqual(44);
    expect(running?.y ?? 0).toBeGreaterThanOrEqual(headerBox?.y ?? 0);
    expect((running?.y ?? 0) + (running?.height ?? 0)).toBeLessThanOrEqual(
      (headerBox?.y ?? 0) + (headerBox?.height ?? 0),
    );
    expect(menu?.width ?? 0).toBeGreaterThanOrEqual(44);
    expect(menu?.height ?? 0).toBeGreaterThanOrEqual(44);
    // The wordmark keeps its 16px left edge; the menu button keeps the
    // 16px right edge; nothing overlaps: wordmark, pill, menu in a row.
    expect(Math.round(wordmark?.x ?? 0)).toBe(16);
    expect(
      Math.round(
        (headerBox?.x ?? 0) + (headerBox?.width ?? 0) - (menu?.x ?? 0) - (menu?.width ?? 0),
      ),
    ).toBe(16);
    expect((wordmark?.x ?? 0) + (wordmark?.width ?? 0)).toBeLessThanOrEqual(running?.x ?? 0);
    expect((running?.x ?? 0) + (running?.width ?? 0)).toBeLessThanOrEqual(menu?.x ?? 0);
    // Content starts below the header, not under it.
    const mainBox = await page.getByTestId('shell-main').boundingBox();
    expect(mainBox).not.toBeNull();
    expect(mainBox?.y ?? 0).toBeGreaterThanOrEqual((headerBox?.y ?? 0) + (headerBox?.height ?? 0));
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(1);
  });

  test('phone project header: back arrow to the parent and the page name only', async ({
    page,
  }) => {
    await mockApi(page, { state: 'ready' });
    await page.goto('/projects/p1/compare');
    // No breadcrumb chain on the phone (it shrank to "S… › V"): a back arrow
    // to the parent (the project's Review) and the current page name.
    await expect(page.getByLabel('Breadcrumb')).toHaveCount(0);
    const back = page.getByTestId('header-back');
    await expect(back).toBeVisible();
    await expect(back).toHaveAttribute('href', '/projects/p1/review');
    const backBox = await back.boundingBox();
    expect(backBox?.height ?? 0).toBeGreaterThanOrEqual(40);
    await expect(page.locator('.shell-header__phone-current')).toHaveText('Compare');
    // The running pill stays clear of the page name.
    const pill = page.getByTestId('running-pill');
    await expect(pill).toBeVisible();
    const currentBox = await page.locator('.shell-header__phone-current').boundingBox();
    const pillBox = await pill.boundingBox();
    expect(currentBox).not.toBeNull();
    expect(pillBox).not.toBeNull();
    expect((currentBox?.x ?? 0) + (currentBox?.width ?? 0)).toBeLessThanOrEqual(pillBox?.x ?? 0);
    // Back goes to the project's Review.
    await back.click();
    await expect(page).toHaveURL('/projects/p1/review');
    const pageOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(pageOverflow).toBeLessThanOrEqual(1);
  });

  test('screenshot of / at 390x844', async ({ page }) => {
    await mockApi(page, { state: 'ready' });
    await page.goto('/');
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: 'out/home-390x844.png' });
  });
});

test.describe('breakpoints', () => {
  test('panel drops under content below 1000px', async ({ page }) => {
    await mockApi(page, { state: 'ready' });
    await page.setViewportSize({ width: 900, height: 900 });
    await page.goto('/');
    const panel = page.getByTestId('shell-panel');
    const main = page.getByTestId('shell-main');
    const panelBox = await panel.boundingBox();
    const mainBox = await main.boundingBox();
    expect(panelBox).not.toBeNull();
    expect(mainBox).not.toBeNull();
    // Panel sits below the main content.
    expect(panelBox?.y).toBeGreaterThanOrEqual(mainBox?.y ?? 0);
  });
});
