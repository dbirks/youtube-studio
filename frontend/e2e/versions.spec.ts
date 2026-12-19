/**
 * Versions screen e2e (docs/contracts/app.md, handoff 04): newest first,
 * quoted causes, branch indentation, preview, restore/branch posting
 * /restore, Compare with opening Compare with both chosen, failed and
 * unfinished rows without preview or restore, and the loading, empty and
 * endpoint-down states, with screenshots into out/screens/. Fixtures from
 * e2e/fixtures-b (mock data).
 */

import { expect, type Page, test } from '@playwright/test';
import { type MockOptionsB, mockApiB } from './fixtures-b';

const SCREENSHOTS = 'out/screens';
const DESKTOP = { width: 1440, height: 900 };
const SMALL = { width: 1280, height: 800 };
const PHONE = { width: 390, height: 844 };

async function openVersions(
  page: Page,
  viewport: { width: number; height: number },
  path = '/projects/p1/versions',
  options: MockOptionsB = {},
) {
  await page.setViewportSize(viewport);
  const requests = await mockApiB(page, options);
  await page.goto(path);
  await page.evaluate(() => document.fonts.ready);
  return requests;
}

async function expectNoHorizontalScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, 'horizontal overflow').toBeLessThanOrEqual(1);
}

/** Revision ids of the listed rows, newest first. */
async function rowIds(page: Page): Promise<string[]> {
  return page
    .getByTestId('versions-row')
    .evaluateAll((rows) => rows.map((row) => row.getAttribute('data-revision-id') ?? ''));
}

test.describe('versions: ready project', () => {
  test('newest first, quoted causes, branches indented', async ({ page }) => {
    await openVersions(page, DESKTOP);
    await expect(page.getByTestId('versions')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Growing shelf · versions' })).toBeVisible();
    await expect(page.getByTestId('versions-meta')).toHaveText(
      '5 revisions · nothing is ever overwritten',
    );
    // Newest first: rev 3, then the branches of rev 2 (2b, 2a), then 2, 1.
    expect(await rowIds(page)).toEqual(['r3', 'r2b', 'r2a', 'r2', 'r1']);
    await expect(page.locator('[data-testid="versions-row"][data-revision-id="r3"]')).toContainText(
      'latest · watching',
    );
    await expect(
      page.locator('[data-testid="versions-row"][data-revision-id="r2b"]'),
    ).toContainText('branch');
    await expect(page.locator('[data-testid="versions-row"][data-revision-id="r2"]')).toContainText(
      'approved Dec 14',
    );
    await expect(page.locator('[data-testid="versions-row"][data-revision-id="r1"]')).toContainText(
      'first draft',
    );
    // The remark that caused the newest revision, quoted.
    await expect(page.locator('[data-testid="versions-row"][data-revision-id="r3"]')).toContainText(
      'Your note: “Too fast when the rows stack.”',
    );
    // Branches are indented.
    const branchIndent = await page
      .locator('[data-testid="versions-row"][data-revision-id="r2b"]')
      .evaluate((row) => getComputedStyle(row).marginLeft);
    expect(branchIndent).toBe('28px');
    await page.screenshot({ path: `${SCREENSHOTS}/versions-ready-1440x900.png` });
  });

  test('1280x800 renders the same layout', async ({ page }) => {
    await openVersions(page, SMALL);
    await expect(page.getByTestId('versions')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/versions-ready-1280x800.png` });
  });

  test('phone: one column, no horizontal scroll, 44px targets', async ({ page }) => {
    await openVersions(page, PHONE);
    await expect(page.getByTestId('versions')).toBeVisible();
    await expectNoHorizontalScroll(page);
    // The newest revision has no restore; pick an older one to check targets.
    await page.locator('[data-testid="versions-row"][data-revision-id="r1"]').click();
    const button = await page.getByTestId('versions-restore').boundingBox();
    expect(button?.height ?? 0).toBeGreaterThanOrEqual(44);
    await page.screenshot({ path: `${SCREENSHOTS}/versions-ready-390x844.png` });
  });
});

test.describe('versions: preview and actions', () => {
  test('preview of the selected revision with branch, compare and no restore on the newest', async ({
    page,
  }) => {
    await openVersions(page, DESKTOP);
    // The latest ready revision is selected by default.
    await expect(page.getByTestId('versions-preview-video')).toBeVisible();
    // "Restore as rev N" is meaningless on the newest revision: hidden there.
    await expect(page.getByTestId('versions-restore')).toHaveCount(0);
    // Compare with suggests the revision before the newest.
    await expect(page.getByTestId('versions-compare')).toHaveText('Compare with rev 2b');
    await expect(page.getByTestId('versions-compare')).toHaveAttribute(
      'href',
      '/projects/p1/compare?a=r3&b=r2b',
    );
    await page.getByTestId('versions-compare').click();
    await expect(page).toHaveURL('/projects/p1/compare?a=r3&b=r2b');
    await expect(page.getByTestId('compare-video-a')).toBeVisible();
    await expect(page.getByTestId('compare-video-b')).toBeVisible();
  });

  test('an older revision offers restore, and Compare with suggests the newest', async ({
    page,
  }) => {
    await openVersions(page, DESKTOP);
    await page.locator('[data-testid="versions-row"][data-revision-id="r1"]').click();
    await expect(page.getByTestId('versions-restore')).toHaveText('Restore as rev 4');
    await expect(page.getByTestId('versions-compare')).toHaveText('Compare with rev 3');
    await expect(page.getByTestId('versions-compare')).toHaveAttribute(
      'href',
      '/projects/p1/compare?a=r1&b=r3',
    );
    await page.screenshot({ path: `${SCREENSHOTS}/versions-older-selected-1440x900.png` });
  });

  test('restore posts /restore as a revision and lists the new row', async ({ page }) => {
    const requests = await openVersions(page, DESKTOP);
    await page.locator('[data-testid="versions-row"][data-revision-id="r1"]').click();
    await page.getByTestId('versions-restore').click();
    await expect(page.getByTestId('versions-action-note')).toHaveText(
      'Restored as rev 4. Nothing was overwritten.',
    );
    expect(requests.restore).toEqual([{ revisionId: 'r1', as: 'revision' }]);
    // The new revision is listed (queued) and nothing was overwritten: the
    // five original rows are still there.
    await expect(page.getByTestId('versions-row')).toHaveCount(6);
    await expect(page.locator('[data-testid="versions-row"][data-revision-id="r3"]')).toContainText(
      'latest · watching',
    );
    await page.screenshot({ path: `${SCREENSHOTS}/versions-restored-1440x900.png` });
  });

  test('branch from here posts /restore as a branch', async ({ page }) => {
    const requests = await openVersions(page, DESKTOP);
    await page.getByTestId('versions-branch').click();
    await expect(page.getByTestId('versions-action-note')).toContainText(
      'Branched from rev 3. Nothing was overwritten.',
    );
    expect(requests.restore).toEqual([{ revisionId: 'r3', as: 'branch' }]);
  });
});

test.describe('versions: failed and unfinished revisions', () => {
  test('rendering revision: listed, no preview or restore', async ({ page }) => {
    await openVersions(page, DESKTOP);
    await page.getByRole('button', { name: 'Where memory goes' }).click();
    await expect(
      page.locator('[data-testid="versions-row"][data-revision-id="r-c4-1"]'),
    ).toContainText('rendering 68%');
    await expect(page.getByTestId('versions-preview-pending')).toBeVisible();
    await expect(page.getByTestId('versions-preview-video')).toHaveCount(0);
    await expect(page.getByTestId('versions-restore')).toHaveCount(0);
    await page.screenshot({ path: `${SCREENSHOTS}/versions-rendering-1440x900.png` });
  });

  test('failed revision: listed with its reason, no preview or restore', async ({ page }) => {
    await openVersions(page, DESKTOP);
    await page.getByRole('button', { name: 'Sliding windows' }).click();
    const row = page.locator('[data-testid="versions-row"][data-revision-id="r-c5-1"]');
    await expect(row).toContainText('failed');
    // A placeholder icon, not an empty dark box, and the plain failure line
    // where the change summary would be (ui-compare-publish2 item 2).
    await expect(row.locator('.versions__row-thumb-placeholder--failed')).toBeVisible();
    await expect(row.locator('.versions__row-thumb-icon')).toBeVisible();
    await expect(row).toContainText('The sandbox ran out of memory at scene 2.');
    // The run note quotes the owner's words only, once — no "Change
    // requests:" prefix, no unbalanced quotes, no director's comment.
    await expect(row).toContainText(
      "Your note: “Make the window slide instead of cut. I can't see the join.”",
    );
    await expect(row).not.toContainText('Change requests');
    await expect(row).not.toContainText('whole video');
    // Long notes are expandable to the full owner's words, quoted once.
    const noteDetails = page.getByTestId('versions-note-details');
    await expect(noteDetails).toBeVisible();
    await noteDetails.locator('summary').click();
    await expect(noteDetails).toContainText(
      "Your note: “Make the window slide instead of cut. I can't see the join.”",
    );
    await expect(page.getByTestId('versions-preview-failed')).toContainText(
      'the sandbox ran out of memory at scene 2.',
    );
    await expect(page.getByTestId('versions-preview-video')).toHaveCount(0);
    await expect(page.getByTestId('versions-restore')).toHaveCount(0);
    await page.screenshot({ path: `${SCREENSHOTS}/versions-failed-1440x900.png` });
  });
});

test.describe('versions: states', () => {
  test('no revisions: plain empty text', async ({ page }) => {
    await openVersions(page, DESKTOP, undefined, { state: 'no-revisions' });
    await expect(page.getByTestId('versions-empty')).toBeVisible();
    await expect(page.getByTestId('versions-empty')).toHaveText(
      'No revisions yet. Finished revisions appear here.',
    );
    await page.screenshot({ path: `${SCREENSHOTS}/versions-empty-1440x900.png` });
  });

  test('endpoint-down shows plain text and Retry', async ({ page }) => {
    await openVersions(page, DESKTOP, undefined, { state: 'down' });
    await expect(page.getByTestId('versions-down')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Retry' })).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/versions-down-1440x900.png` });
  });

  test('loading state while the project fetch is slow', async ({ page }) => {
    await openVersions(page, DESKTOP, undefined, { projectDelayMs: 1500 });
    await expect(page.getByTestId('versions-loading')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/versions-loading-1440x900.png` });
    await expect(page.getByTestId('versions')).toBeVisible({ timeout: 5000 });
  });
});
