/**
 * The side menu on a revision's publish page (ui-small-2, handoff 06).
 *
 * The design (design/handoff/screens/06-publish.png; canvas R2-publish
 * imports the nav with active="Publishing") marks "Publishing", not
 * "Projects", while the project keeps its highlight in the Active list.
 * The phone layout has no side menu at all (handoff Layout): the phone
 * publish page shows the page name in the header and marks nothing as a
 * menu item — nothing there may mark "Projects" either.
 *
 * Screenshots into out/screens/ for the design comparison.
 */

import { expect, type Page, test } from '@playwright/test';
import { mockApiC } from './fixtures-c';

const SCREENSHOTS = 'out/screens';
const DESKTOP = { width: 1440, height: 900 };
const PHONE = { width: 390, height: 844 };
const PUBLISH_PATH = '/projects/p1/publish?revision=r3';

function navLink(page: Page, label: string) {
  return page.getByTestId('shell-side').locator('a').filter({ hasText: label }).first();
}

test.describe('publish page menu marking (handoff 06)', () => {
  test('desktop: the menu marks Publishing, not Projects; the project stays active', async ({
    page,
  }) => {
    await page.setViewportSize(DESKTOP);
    await mockApiC(page);
    await page.goto(PUBLISH_PATH);
    await page.evaluate(() => document.fonts.ready);
    await expect(page.getByTestId('publish')).toBeVisible();

    const publishing = navLink(page, 'Publishing');
    await expect(publishing).toHaveClass(/active/);
    await expect(publishing).toHaveAttribute('aria-current', 'page');
    await expect(navLink(page, 'Projects')).not.toHaveClass(/active/);

    // The design keeps the project highlighted in the Active list while
    // the menu marks Publishing (canvas ANav: active="Publishing"
    // project="KV cache growth").
    await expect(page.locator('.side-project').filter({ hasText: 'KV cache growth' })).toHaveClass(
      /active/,
    );
    await page.screenshot({ path: `${SCREENSHOTS}/publish-nav-desktop-1440x900.png` });
  });

  test('phone: no side menu marks anything; the header names the page', async ({ page }) => {
    await page.setViewportSize(PHONE);
    await mockApiC(page);
    await page.goto(PUBLISH_PATH);
    await page.evaluate(() => document.fonts.ready);
    await expect(page.getByTestId('publish')).toBeVisible();

    // The phone layout hides the side menu (handoff Layout): there is no
    // menu item that could mark "Projects" on the publish page.
    await expect(page.getByTestId('shell-side')).toBeHidden();
    // The header shows the page name and a way back to the project.
    await expect(page.getByTestId('header-back')).toBeVisible();
    await expect(page.locator('.shell-header__phone-current')).toHaveText('Publish');
    await page.screenshot({ path: `${SCREENSHOTS}/publish-nav-phone-390x844.png` });
  });
});
