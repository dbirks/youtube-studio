/**
 * An unknown project id (ui-review-fit2 item 3): GET answers 404, which is
 * the server answering — the link is old or the project was removed. Every
 * project route says so with the ProjectNotFound state; only real network
 * failures say "Can't reach the studio server".
 */

import { expect, test } from '@playwright/test';
import { mockApi } from './fixtures';

const SCREENSHOTS = 'out/screens';
const UNKNOWN_PROJECT = '00000000-0000-0000-0000-000000000000';

test('every project route says the project does not exist on 404', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mockApi(page, { state: 'ready', projectNotFound: true });

  for (const route of ['review', 'compare', 'versions', 'narrate', 'publish']) {
    await page.goto(`/projects/${UNKNOWN_PROJECT}/${route}`);
    const notFound = page.getByTestId('project-not-found');
    await expect(notFound).toBeVisible();
    await expect(notFound.getByRole('heading')).toContainText('Project not found');
    await expect(notFound.getByRole('link', { name: 'Go to Library' })).toHaveAttribute(
      'href',
      '/library',
    );
    // The raw UUID must not appear anywhere on the page.
    await expect(page.getByText(UNKNOWN_PROJECT)).toHaveCount(0);
    // The network-error card must not appear on a 404.
    await expect(page.getByText("Can't reach the studio server")).toHaveCount(0);
  }
  await page.screenshot({ path: `${SCREENSHOTS}/project-not-found-1440x900.png` });
});
