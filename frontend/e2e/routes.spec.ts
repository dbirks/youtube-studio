import { expect, test } from '@playwright/test';
import { BASE_URL, NOT_FOUND_ROUTE, ROUTES } from './constants';
import { mockApi } from './fixtures';

/**
 * Visits every route at the project viewport (desktop 1440x900 and phone
 * 390x844) with the mock API and asserts: the page's real heading (built
 * pages) or "Not built yet" (placeholders), no console errors, no horizontal
 * scroll, no requests to other hosts.
 *
 * Home, review and capture are built here. Library, Compare and Versions are
 * being built by their own slices while this fix lands: their route checks
 * the screen title, which both the placeholder and the finished screen show.
 */

const BUILT_HEADINGS: Record<string, { desktop: string; phone: string }> = {
  '/': { desktop: 'READY FOR YOU', phone: 'READY FOR YOU' },
  '/capture': { desktop: 'Tap to talk', phone: 'Tap to talk' },
  '/projects/p1/review': {
    desktop: 'Growing shelf',
    phone: 'Remember every token',
  },
  '/library': { desktop: 'Library', phone: 'Library' },
  '/projects/p1/compare': { desktop: 'Compare', phone: 'Compare' },
  '/projects/p1/versions': { desktop: 'Versions', phone: 'Versions' },
  '/projects/p1/publish': { desktop: 'Publish', phone: 'Publish' },
  '/publishing': { desktop: 'Publishing', phone: 'Publishing' },
  '/settings': { desktop: 'Voices', phone: 'Voices' },
  '/settings/guidance': { desktop: 'Guidance', phone: 'Guidance' },
  '/conversation': { desktop: 'Conversation', phone: 'Conversation' },
  '/projects/p1/narrate': { desktop: 'Record narration', phone: 'Record narration' },
};

function expectedHeading(route: string, isPhone: boolean): string {
  if (route === NOT_FOUND_ROUTE) return 'That page does not exist.';
  const built = BUILT_HEADINGS[route];
  if (built !== undefined) return isPhone ? built.phone : built.desktop;
  return 'Not built yet';
}

for (const route of [...ROUTES, NOT_FOUND_ROUTE]) {
  test(`route ${route} loads cleanly`, async ({ page }) => {
    const consoleErrors: string[] = [];
    const externalRequests: string[] = [];
    const pageOrigin = new URL(BASE_URL).origin;

    page.on('console', (message) => {
      if (message.type() === 'error') consoleErrors.push(message.text());
    });
    page.on('pageerror', (error) => consoleErrors.push(String(error)));
    page.on('request', (request) => {
      const url = request.url();
      if (url.startsWith('data:') || url.startsWith('blob:')) return;
      try {
        if (new URL(url).origin !== pageOrigin) externalRequests.push(url);
      } catch {
        externalRequests.push(url);
      }
    });

    // The built screens read the API; run them against the route fixtures
    // like the home and review specs do (visual review 13).
    await mockApi(page, { state: 'ready' });
    await page.goto(route);

    const viewport = page.viewportSize();
    const isPhone = (viewport?.width ?? 1440) < 700;
    await expect(page.getByText(expectedHeading(route, isPhone)).first()).toBeVisible();

    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, `horizontal overflow on ${route}`).toBeLessThanOrEqual(1);

    expect(externalRequests, `external requests on ${route}`).toEqual([]);
    expect(consoleErrors, `console errors on ${route}`).toEqual([]);
  });
}

test('side menu highlights Projects and the current project on every project page', async ({
  page,
}) => {
  await mockApi(page, { state: 'ready' });
  for (const route of [
    '/projects/p1/review',
    '/projects/p1/compare',
    '/projects/p1/versions',
    '/projects/p1/narrate',
    '/projects/p1/publish',
  ]) {
    await page.goto(route);
    await expect(page.locator('.side-nav-item', { hasText: 'Projects' })).toHaveClass(/active/);
    await expect(page.locator('.side-project', { hasText: 'KV cache growth' })).toHaveClass(
      /active/,
    );
  }
});
