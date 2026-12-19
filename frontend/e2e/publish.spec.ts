/**
 * Publish screen e2e (docs/contracts/app.md, handoff 06, ADR 0009).
 *
 * Covers the approval rules: edits save after 600 ms and Approve is
 * disabled until the save lands (typing then clicking Approve at once can
 * never approve old text), Approve sends the on-screen digest, a 409
 * intent_changed reloads with "Something changed. Check it again.", a
 * double-click sends one request, past schedules and over-long titles are
 * problems, Scheduled reveals the date, Public needs a second confirmation
 * (and the question closes when the page changes server-side), a failed
 * save offers Try again, and test mode / not connected / earlier uploads /
 * the working row all render as specified for their real state.
 * Screenshots into out/screens/. Fixtures from e2e/fixtures-c (mock data).
 */

import { expect, type Page, test } from '@playwright/test';
import { computeDigest, type MockOptionsC, mockApiC } from './fixtures-c';

const SCREENSHOTS = 'out/screens';
const DESKTOP = { width: 1440, height: 900 };
const SMALL = { width: 1280, height: 800 };
const PHONE = { width: 390, height: 844 };
const PUBLISH_PATH = '/projects/p1/publish?revision=r3';

async function openPublish(
  page: Page,
  viewport: { width: number; height: number },
  options: MockOptionsC = {},
  path = PUBLISH_PATH,
) {
  await page.setViewportSize(viewport);
  const requests = await mockApiC(page, options);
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

test.describe('publish: ready revision', () => {
  test('preview, checks, fields and the approval sentence in words', async ({ page }) => {
    await openPublish(page, DESKTOP);
    await expect(page.getByTestId('publish-preview')).toBeVisible();
    await expect(page.getByTestId('publish-fields')).toBeVisible();
    await expect(page.getByTestId('publish-approval')).toContainText(
      "You're approving this exact render and these fields, for Growing shelf, as Private.",
    );
    await expect(page.getByTestId('publish-approve')).toBeEnabled();
    await expect(page.getByTestId('publish-final-description')).toContainText(
      'Every token adds one row to the KV cache in every layer.',
    );
    await expect(page.getByTestId('publish-preview')).toContainText(
      'Captions verified against the audio',
    );
    // The spoken-words check shows one plain sentence; the raw token diff
    // (token indices) stays behind Details (ui-compare-publish2 item 3).
    const wordsCheck = page.getByTestId('publish-check-words');
    await expect(wordsCheck).toContainText('Spoken words match the script');
    await expect(wordsCheck.locator('.publish__check-detail')).toHaveText(
      "2 small differences: 'grams,' was not heard; 'chews' was heard as 'chooses'",
    );
    const wordsDetails = wordsCheck.getByTestId('publish-check-details');
    await expect(wordsDetails.locator('summary')).toHaveText('Details');
    await expect(wordsDetails).not.toHaveAttribute('open');
    await expect(wordsDetails).toContainText("expected 'grams,' (201)");
    // Claims sits in the left checklist as in the design (N sourced · N assumed).
    await expect(page.getByTestId('publish-check-claims')).toContainText('Claims');
    await expect(page.getByTestId('publish-check-claims')).toContainText(
      '2 sourced · 1 assumed (example model)',
    );
    // The revision number appears once in the title, never twice.
    await expect(page.getByTestId('publish-preview-title')).toHaveText('Growing shelf · rev 3');
    // Never a hash longer than 12 characters, never an id, never JSON.
    const body = (await page.textContent('body')) ?? '';
    expect(body).not.toContain('7f3a9c2be41d');
    expect(body).toContain('7f3a…');
    expect(body).not.toContain('"intent_digest"');
    // The sticky action bar is phone-only; desktop keeps the card's buttons.
    await expect(page.getByTestId('publish-sticky')).toBeHidden();
    await page.screenshot({ path: `${SCREENSHOTS}/publish-ready-desktop.png`, fullPage: true });
  });

  test('1280x800 layout holds', async ({ page }) => {
    await openPublish(page, SMALL);
    await expect(page.getByTestId('publish-approval')).toBeVisible();
    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/publish-ready-1280.png`, fullPage: true });
  });

  test('phone: one column, no horizontal scroll, 44px targets', async ({ page }) => {
    await openPublish(page, PHONE);
    await expect(page.getByTestId('publish-approve')).toBeVisible();
    await expectNoHorizontalScroll(page);
    const height = await page
      .getByTestId('publish-approve')
      .evaluate((element) => getComputedStyle(element).minHeight);
    expect(parseFloat(height)).toBeGreaterThanOrEqual(44);
    // ui-walk item 13: the player fills the column (no dead gutter next to
    // the wider checklist) and the primary action stays on screen.
    const frame = await page
      .getByTestId('publish-preview')
      .locator('.publish__frame')
      .boundingBox();
    const checks = await page
      .getByTestId('publish-preview')
      .locator('.publish__checks')
      .boundingBox();
    expect(frame?.width ?? 0).toBeGreaterThan(300);
    expect(Math.abs((frame?.width ?? 0) - (checks?.width ?? 0))).toBeLessThanOrEqual(1);
    const sticky = page.getByTestId('publish-sticky-approve');
    await expect(sticky).toBeVisible();
    await expect(sticky).toBeEnabled();
    const stickyBox = await sticky.boundingBox();
    expect(stickyBox?.y ?? 0).toBeLessThan(PHONE.height);
    await page.screenshot({ path: `${SCREENSHOTS}/publish-ready-phone.png`, fullPage: true });
  });
});

test.describe('publish: approval safety', () => {
  test('typing then clicking Approve at once never approves the old text', async ({ page }) => {
    const requests = await openPublish(page, DESKTOP, { saveDelayMs: 60 });
    const title = page.getByTestId('publish-title');
    await title.fill('Why the KV cache only grows, revisited');
    // Immediately after typing: the save has not landed, so Approve is off.
    await expect(page.getByTestId('publish-approve')).toBeDisabled();
    expect(requests.approve).toHaveLength(0);
    // Once the save lands, Approve sends the digest of the saved (new) text.
    await expect(page.getByTestId('publish-approve')).toBeEnabled({ timeout: 5000 });
    expect(requests.put.length).toBeGreaterThan(0);
    const lastPut = requests.put[requests.put.length - 1];
    expect(lastPut?.title).toBe('Why the KV cache only grows, revisited');
    await page.getByTestId('publish-approve').click();
    await expect.poll(() => requests.approve.length).toBe(1);
    expect(requests.approve[0]).toBe(computeDigest(lastPut ?? {}));
  });

  test('a double-click on Approve sends one request', async ({ page }) => {
    const requests = await openPublish(page, DESKTOP, { approveDelayMs: 400 });
    const approve = page.getByTestId('publish-approve');
    await approve.dblclick();
    await expect.poll(() => requests.approve.length).toBe(1);
    await expect(approve).toBeDisabled();
  });

  test('409 intent_changed shows the reload message', async ({ page }) => {
    await openPublish(page, DESKTOP, { approveConflict: true });
    await page.getByTestId('publish-approve').click();
    await expect(
      page.getByRole('status').filter({ hasText: 'Something changed. Check it again.' }),
    ).toBeVisible();
    // The page reloads and Approve becomes available again.
    await expect(page.getByTestId('publish-approve')).toBeEnabled({ timeout: 5000 });
    await page.screenshot({ path: `${SCREENSHOTS}/publish-intent-changed.png`, fullPage: true });
  });

  test('a scheduled time in the past is a problem', async ({ page }) => {
    await openPublish(page, DESKTOP);
    await page.getByTestId('publish-privacy-scheduled').check();
    await page.getByTestId('publish-schedule').fill('2020-01-01T10:00');
    await expect(page.getByTestId('publish-problems')).toContainText(
      'The scheduled time is in the past',
    );
    await expect(page.getByTestId('publish-approve')).toBeDisabled();
    await page.screenshot({ path: `${SCREENSHOTS}/publish-schedule-past.png`, fullPage: true });
  });

  test('Scheduled reveals the date and still sends privacy=private with publish_at', async ({
    page,
  }) => {
    const requests = await openPublish(page, DESKTOP);
    // The date is hidden until Scheduled is chosen.
    await expect(page.getByTestId('publish-schedule')).toHaveCount(0);
    await page.getByTestId('publish-privacy-scheduled').check();
    await expect(page.getByTestId('publish-schedule')).toBeVisible();
    await page.getByTestId('publish-schedule').fill('2030-01-01T09:00');
    await expect(page.getByTestId('publish-approve')).toBeEnabled({ timeout: 5000 });
    const lastPut = requests.put.at(-1);
    expect(lastPut?.privacy).toBe('private');
    expect(lastPut?.publish_at).not.toBeNull();
    await expect(page.getByTestId('publish-approval')).toContainText('Scheduled for');
    await page.screenshot({ path: `${SCREENSHOTS}/publish-scheduled.png`, fullPage: true });
  });

  test('the title length limit blocks Approve', async ({ page }) => {
    await openPublish(page, DESKTOP);
    await page.getByTestId('publish-title').fill('a'.repeat(101));
    await expect(page.getByTestId('publish-title-count')).toHaveText('101/100');
    await expect(page.getByTestId('publish-problems')).toContainText('YouTube allows 100');
    await expect(page.getByTestId('publish-approve')).toBeDisabled();
    await page.screenshot({ path: `${SCREENSHOTS}/publish-title-limit.png`, fullPage: true });
  });

  test('Public requires a second confirmation', async ({ page }) => {
    const requests = await openPublish(page, DESKTOP);
    await page.getByTestId('publish-privacy-public').check();
    await expect(page.getByTestId('publish-approve')).toBeEnabled({ timeout: 5000 });
    await page.getByTestId('publish-approve').click();
    await expect(page.getByTestId('publish-public-confirm')).toContainText(
      'Anyone will be able to find and watch it',
    );
    expect(requests.approve).toHaveLength(0);
    await page.screenshot({ path: `${SCREENSHOTS}/publish-public-confirm.png`, fullPage: true });
    await page.getByRole('button', { name: 'Yes, make it public' }).click();
    await expect.poll(() => requests.approve.length).toBe(1);
  });

  test('a server-side change is announced for a private upload too', async ({ page }) => {
    const requests = await openPublish(page, DESKTOP, { serverPageChange: true });
    await expect(page.getByTestId('publish-approve')).toBeEnabled();
    const notice = page
      .getByRole('status')
      .filter({ hasText: 'Something changed. Check it again.' });
    await expect(notice).toHaveCount(0);
    await page.evaluate(() => window.fetch('/api/mock/fire-publish-event', { method: 'POST' }));
    await expect(notice).toBeVisible({ timeout: 20000 });
    expect(requests.approve).toHaveLength(0);
  });

  test("the owner's own save is not announced as a change", async ({ page }) => {
    const requests = await openPublish(page, DESKTOP);
    await page.getByTestId('publish-title').fill('My own edit');
    await expect.poll(() => requests.put.length, { timeout: 5000 }).toBe(1);
    await expect(page.getByTestId('publish-approve')).toBeEnabled({ timeout: 5000 });
    await expect(page.getByText('Something changed. Check it again.')).toHaveCount(0);
  });

  test('the approval names the year and the zone of the scheduled date', async ({ page }) => {
    await openPublish(page, DESKTOP);
    await page.getByTestId('publish-privacy-scheduled').check();
    await page.getByTestId('publish-schedule').fill('2030-07-01T09:00');
    const expected = await page.evaluate(
      () =>
        new Intl.DateTimeFormat(undefined, { timeZoneName: 'short' })
          .formatToParts(new Date('2030-07-01T09:00'))
          .find((part) => part.type === 'timeZoneName')?.value,
    );
    await expect(page.getByTestId('publish-approval')).toContainText('2030');
    await expect(page.getByTestId('publish-approval')).toContainText(`(${expected})`);
  });

  test('a server-side page change while the question is open closes it and asks again', async ({
    page,
  }) => {
    const requests = await openPublish(page, DESKTOP, { serverPageChange: true });
    await page.getByTestId('publish-privacy-public').check();
    await expect(page.getByTestId('publish-approve')).toBeEnabled({ timeout: 5000 });
    await page.getByTestId('publish-approve').click();
    await expect(page.getByTestId('publish-public-confirm')).toBeVisible();
    // The server changes the page (not the owner's edit) while the question
    // is open: the question must close and the owner must be told.
    await page.evaluate(() => window.fetch('/api/mock/fire-publish-event', { method: 'POST' }));
    await expect(page.getByTestId('publish-public-confirm')).toHaveCount(0, { timeout: 20000 });
    await expect(
      page.getByRole('status').filter({ hasText: 'Something changed. Check it again.' }),
    ).toBeVisible();
    expect(requests.approve).toHaveLength(0);
    // A fresh click asks again, bound to the new page.
    await page.getByTestId('publish-approve').click();
    await expect(page.getByTestId('publish-public-confirm')).toBeVisible();
    await page.getByRole('button', { name: 'Yes, make it public' }).click();
    await expect.poll(() => requests.approve.length).toBe(1);
  });

  test('a failed save offers Try again and saves on the next attempt', async ({ page }) => {
    const requests = await openPublish(page, DESKTOP, { saveFailCount: 1 });
    await page.getByTestId('publish-title').fill('Why the KV cache only grows, revisited');
    await expect(page.getByTestId('publish-save-status')).toHaveAttribute('data-status', 'error', {
      timeout: 10000,
    });
    await expect(page.getByTestId('publish-save-status')).toContainText('Saving failed');
    await expect(page.getByTestId('publish-approve')).toBeDisabled();
    // The draft is kept: the typed text is still there.
    await expect(page.getByTestId('publish-title')).toHaveValue(
      'Why the KV cache only grows, revisited',
    );
    await page.getByTestId('publish-save-retry').click();
    await expect(page.getByTestId('publish-save-status')).toHaveCount(0, { timeout: 10000 });
    await expect(page.getByTestId('publish-approve')).toBeEnabled({ timeout: 10000 });
    expect(requests.put).toHaveLength(2);
    expect(requests.put[1]?.title).toBe('Why the KV cache only grows, revisited');
  });
});

test.describe('publish: channel states', () => {
  test('test mode says nothing is sent to YouTube', async ({ page }) => {
    await openPublish(page, DESKTOP, { publishState: 'test-mode' });
    await expect(page.getByTestId('publish-test-mode')).toHaveText(
      'Test mode: nothing is sent to YouTube.',
    );
    await page.screenshot({ path: `${SCREENSHOTS}/publish-test-mode.png`, fullPage: true });
  });

  test('not connected explains and offers the download', async ({ page }) => {
    await openPublish(page, DESKTOP, { publishState: 'not-connected' });
    await expect(page.getByTestId('publish-not-connected')).toContainText(
      'No YouTube channel is connected',
    );
    // No channel, no playlists: a plain sentence, no chip and no
    // "+ New playlist" (creating one is not in the publish contract).
    await expect(page.getByTestId('publish-playlists-empty')).toHaveText(
      'No playlists on this channel yet.',
    );
    await expect(page.getByTestId('publish-playlist-pl1')).toHaveCount(0);
    await expect(page.getByRole('button', { name: '+ New playlist' })).toHaveCount(0);
    const download = page.getByRole('link', { name: 'Download MP4 + SRT' });
    await expect(download).toHaveAttribute('href', '/api/revisions/r3/export');
    await expect(page.getByTestId('publish-approve')).toHaveCount(0);
    // The approval card agrees with the field column: no channel means
    // "No channel connected", never a placeholder like "your channel"
    // (ui-walk item 9).
    await expect(page.getByTestId('publish-approval-channel')).toHaveText('No channel connected');
    await expect(page.getByTestId('publish-approval-target')).not.toContainText('your channel');
    await page.screenshot({ path: `${SCREENSHOTS}/publish-not-connected.png`, fullPage: true });
  });

  test('phone: not connected keeps the download action on screen', async ({ page }) => {
    // ui-walk item 13: above the fold on a screen titled "Publish" there
    // was no primary action at all; the sticky bar carries the download.
    await openPublish(page, PHONE, { publishState: 'not-connected' });
    const sticky = page.getByTestId('publish-sticky-download');
    await expect(sticky).toBeVisible();
    await expect(sticky).toHaveAttribute('href', '/api/revisions/r3/export');
    await expect(page.getByTestId('publish-approval-channel')).toHaveText('No channel connected');
  });

  test('earlier uploads warn before a second video', async ({ page }) => {
    await openPublish(page, DESKTOP, { publishState: 'earlier-uploads' });
    await expect(
      page.getByRole('status').filter({ hasText: 'This render is already on YouTube' }),
    ).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/publish-earlier-uploads.png`, fullPage: true });
  });
});

test.describe('publish: after approval', () => {
  test('the working row shows each step while uploading', async ({ page }) => {
    await openPublish(page, DESKTOP, { publishState: 'approved' });
    await expect(page.getByTestId('publish-operation')).toBeVisible();
    await expect(page.getByTestId('publish-operation')).toContainText('Files verified');
    await expect(page.getByTestId('publish-operation')).toContainText('Uploading the video');
    // The headline says which step it is working on — never a contradictory
    // pair like "Uploading · Captions uploaded".
    await expect(page.getByTestId('publish-operation-headline')).toHaveText(
      'Working on: Uploading the video',
    );
    await expect(page.getByTestId('publish-approved-note')).toContainText(
      'The upload is running below; nothing changes unless you change a field.',
    );
    await expect(page.getByTestId('publish-youtube-link')).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Resume' })).toHaveCount(0);
    await page.screenshot({
      path: `${SCREENSHOTS}/publish-approved-operation.png`,
      fullPage: true,
    });
  });

  test('the link appears when done', async ({ page }) => {
    await openPublish(page, DESKTOP, { publishState: 'complete' });
    await expect(page.getByTestId('publish-youtube-link')).toBeVisible();
    await expect(page.getByTestId('publish-operation-headline')).toHaveText('Published');
    await expect(page.getByTestId('publish-approved-note')).toContainText('The upload is complete');
    await page.screenshot({ path: `${SCREENSHOTS}/publish-complete.png`, fullPage: true });
  });

  test('needs attention explains and Resume continues', async ({ page }) => {
    const requests = await openPublish(page, DESKTOP, { publishState: 'needs-attention' });
    await expect(page.getByTestId('publish-operation-attention')).toContainText(
      'YouTube rejected the caption track encoding.',
    );
    // The headline says which step it stopped at; the approved note says
    // what is true: stopped, not running.
    await expect(page.getByTestId('publish-operation-headline')).toHaveText(
      'Needs attention · stopped at Uploading captions',
    );
    await expect(page.getByTestId('publish-approved-note')).toContainText(
      'The upload stopped and needs you.',
    );
    await expect(page.getByTestId('publish-approved-note')).not.toContainText('running below');
    // Screenshot BEFORE Resume, so the captured state is the stopped one.
    await page.screenshot({ path: `${SCREENSHOTS}/publish-needs-attention.png`, fullPage: true });
    const resume = page.getByRole('button', { name: 'Resume' });
    await expect(resume).toBeVisible();
    await resume.click();
    await expect.poll(() => requests.resume).toBe(1);
  });

  test('failed shows the reason, the stopped step and Resume', async ({ page }) => {
    const requests = await openPublish(page, DESKTOP, { publishState: 'failed' });
    await expect(page.getByTestId('publish-operation-attention')).toContainText(
      'The upload session expired.',
    );
    await expect(page.getByTestId('publish-operation-headline')).toHaveText(
      'Failed · stopped at Uploading the video',
    );
    await expect(page.getByTestId('publish-approved-note')).toContainText(
      'The upload failed and stopped.',
    );
    await page.screenshot({ path: `${SCREENSHOTS}/publish-failed.png`, fullPage: true });
    const resume = page.getByRole('button', { name: 'Resume' });
    await expect(resume).toBeVisible();
    await resume.click();
    await expect.poll(() => requests.resume).toBe(1);
  });
});

test.describe('publish: states', () => {
  test('loading, endpoint-down, request error and no revision', async ({ page }) => {
    await openPublish(page, DESKTOP, { publishDelayMs: 1200 });
    await expect(page.getByTestId('publish-loading')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/publish-loading.png` });

    await openPublish(page, DESKTOP, { publishDown: true });
    await expect(page.getByTestId('publish-down')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/publish-down.png` });

    await openPublish(page, DESKTOP, { publishError: true });
    await expect(page.getByTestId('publish-error')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/publish-error.png` });

    await openPublish(page, DESKTOP, { projectNoSuggestion: true }, '/projects/p1/publish');
    await expect(page.getByTestId('publish-empty')).toContainText(
      'No revision is ready to publish',
    );
    await page.screenshot({ path: `${SCREENSHOTS}/publish-empty.png` });
  });
});
