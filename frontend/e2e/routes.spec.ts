import { expect, test } from '@playwright/test';
import { BASE_URL, NOT_FOUND_ROUTE, ROUTES } from './constants';

/**
 * Visits every route at the project viewport (desktop 1440x900 and phone
 * 390x844) and asserts: no console errors, no horizontal scroll, no requests
 * to other hosts.
 */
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

    await page.goto(route);

    const expectedText = route === NOT_FOUND_ROUTE ? 'That page does not exist.' : 'Not built yet';
    await expect(page.getByText(expectedText).first()).toBeVisible();

    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, `horizontal overflow on ${route}`).toBeLessThanOrEqual(1);

    expect(externalRequests, `external requests on ${route}`).toEqual([]);
    expect(consoleErrors, `console errors on ${route}`).toEqual([]);
  });
}
