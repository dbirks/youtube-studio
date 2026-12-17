import { expect, test } from '@playwright/test';
import { DESKTOP_VIEWPORT, PHONE_VIEWPORT } from './constants';

/**
 * Layout assertions taken from the handoff text and canvas files
 * (ANav.dc.html, R2-home.dc.html) via getComputedStyle / getBoundingClientRect,
 * plus full-viewport screenshots of / at both sizes into out/.
 */

const RGB_BG = 'rgb(14, 15, 18)'; // --bg
const RGB_PANEL = 'rgb(18, 20, 24)'; // --panel
const RGB_TEXT = 'rgb(236, 237, 239)'; // --text (focus ring colour)

test.describe('desktop layout', () => {
  test.use({ viewport: DESKTOP_VIEWPORT });

  test('home geometry, colours, fonts, focus ring', async ({ page }) => {
    await page.goto('/');
    await page.evaluate(() => document.fonts.ready);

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
    await page.goto('/');
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: 'out/home-1440x900.png' });
  });
});

test.describe('phone layout', () => {
  test.use({ viewport: PHONE_VIEWPORT });

  test('side menu is hidden and there is no horizontal scroll', async ({ page }) => {
    await page.goto('/');
    await expect(page.getByTestId('shell-side')).toBeHidden();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(1);
  });

  test('screenshot of / at 390x844', async ({ page }) => {
    await page.goto('/');
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: 'out/home-390x844.png' });
  });
});

test.describe('breakpoints', () => {
  test('panel drops under content below 1000px', async ({ page }) => {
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
