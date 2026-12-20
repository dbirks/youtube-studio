/**
 * Phone review round 5 (handoff screens 20–23): the small default sheet
 * with the transport and the video thumbnails, the two snap positions
 * (drag up/down, mic visible in both), tapping a thumbnail switching the
 * video from 0:00, and the first-visit hint shown once. 390×844.
 * Full-viewport screenshots go to out/screens/round5-phone-review5-*.png.
 */

import { expect, type Page, test } from '@playwright/test';
import { mockApi } from './fixtures';
import * as data from './fixtures/data';

const SCREENSHOTS = 'out/screens';
const VIEWPORT = { width: 390, height: 844 };

async function openReview(page: Page): Promise<void> {
  await page.setViewportSize(VIEWPORT);
  await mockApi(page, { state: 'ready' });
  await page.goto('/projects/p1/review');
  await page.evaluate(() => document.fonts.ready);
  await expect(page.getByTestId('video')).toBeVisible();
}

async function sheetBox(page: Page) {
  const box = await page.locator('.phone-sheet').boundingBox();
  if (box === null) throw new Error('the phone sheet is not rendered');
  return box;
}

async function dragSheet(page: Page, dy: number): Promise<void> {
  const handle = page.getByLabel(/sheet$/);
  const box = await handle.boundingBox();
  expect(box).not.toBeNull();
  const cx = (box?.x ?? 0) + (box?.width ?? 0) / 2;
  const cy = (box?.y ?? 0) + (box?.height ?? 0) / 2;
  await page.mouse.move(cx, cy);
  await page.mouse.down();
  await page.mouse.move(cx, cy + dy, { steps: 12 });
  await page.mouse.up();
}

test('opens with the small sheet: transport, thumbnails and scrubber visible', async ({ page }) => {
  await openReview(page);
  const review = page.getByTestId('phone-review');
  await expect(review).toHaveAttribute('data-sheet', 'small');

  const box = await sheetBox(page);
  // Screen 20: about 240 px; content-driven, so allow a band around it.
  expect(box.height).toBeGreaterThanOrEqual(220);
  expect(box.height).toBeLessThanOrEqual(360);
  expect(box.y + box.height).toBeGreaterThanOrEqual(843);
  // The video fills the space above the sheet and never sits under it.
  const video = await page.locator('.phone-review__video-box').boundingBox();
  expect(video).not.toBeNull();
  expect(video?.y ?? 99).toBeLessThanOrEqual(1);
  expect((video?.y ?? 0) + (video?.height ?? 0)).toBeLessThanOrEqual(box.y + 1);

  // Everything the handoff acceptance list names is visible without
  // scrolling or tapping: play/pause, ±5 s, the mic, the thumbnails.
  await expect(page.getByTestId('phone-play-toggle')).toBeVisible();
  await expect(page.getByTestId('phone-seek-back')).toBeVisible();
  await expect(page.getByTestId('phone-seek-forward')).toBeVisible();
  await expect(page.getByTestId('phone-dock-mic')).toBeVisible();
  // The fixture project has five candidates: three ready, one rendering
  // (dashed, 68 %) and one failed (handoff "Partial" states).
  await expect(page.getByTestId('phone-video-thumb')).toHaveCount(5);
  await expect(page.getByTestId('phone-rev-line')).toHaveText('rev 3 · 3 of 5 ready');
  await expect(page.getByTestId('phone-video-title')).toHaveText('Growing shelf');
  await expect(page.getByTestId('phone-video-thumb').first()).toHaveAttribute(
    'data-playing',
    'true',
  );
  await expect(
    page.locator('[data-testid="phone-video-thumb"][data-candidate-id="c4"]'),
  ).toHaveText('68%');
  await expect(page.getByTestId('phone-scene-label')).toHaveText(
    'Scene 1 of 4 · Remember every token',
  );
  await expect(page.getByTestId('phone-timecode')).toHaveText('0:00 / 0:06');
  // The small sheet has no room for the pin line; it shows in the tall sheet.
  await expect(page.getByTestId('phone-pin-note')).toHaveCount(0);
  await page.screenshot({ path: `${SCREENSHOTS}/round5-phone-review5-default.png` });
});

test('play/pause works from the sheet transport', async ({ page }) => {
  await openReview(page);
  const toggle = page.getByTestId('phone-play-toggle');
  await expect(toggle).toHaveAttribute('aria-label', 'Play');
  await toggle.click();
  await expect
    .poll(async () => page.evaluate(() => document.querySelector('video')?.paused ?? true), {
      timeout: 5_000,
    })
    .toBe(false);
  await expect(toggle).toHaveAttribute('aria-label', 'Pause');
  await toggle.click();
  await expect
    .poll(async () => page.evaluate(() => document.querySelector('video')?.paused ?? true), {
      timeout: 5_000,
    })
    .toBe(true);
  await expect(toggle).toHaveAttribute('aria-label', 'Play');
});

test('tapping a thumbnail switches the video and starts it at 0:00', async ({ page }) => {
  await openReview(page);
  const second = page.locator('[data-testid="phone-video-thumb"][data-candidate-id="c2"]');
  await second.click();
  await expect(page.getByTestId('phone-review')).toHaveAttribute('data-candidate', 'c2');
  await expect(page.getByTestId('phone-video-title')).toHaveText('Bytes per token');
  await expect(page.getByTestId('phone-timecode')).toHaveText('0:00 / 0:24');
  await expect(
    page.locator('[data-testid="phone-video-thumb"][data-candidate-id="c2"]'),
  ).toHaveAttribute('data-playing', 'true');
  // The second video is playing from the start (acceptance: "tapping the
  // second thumbnail plays the second video").
  await expect
    .poll(
      async () =>
        page.evaluate(() => {
          const video = document.querySelector('video');
          return video !== null && !video.paused && video.currentTime < 1.5;
        }),
      { timeout: 5_000 },
    )
    .toBe(true);
  await page.screenshot({ path: `${SCREENSHOTS}/round5-phone-review5-switched.png` });
});

test('dragging up snaps to tall and down to small; the mic stays visible', async ({ page }) => {
  await openReview(page);
  const review = page.getByTestId('phone-review');
  await expect(review).toHaveAttribute('data-sheet', 'small');

  await dragSheet(page, -320);
  await expect(review).toHaveAttribute('data-sheet', 'tall');
  await page.waitForTimeout(350); // the snap transition
  const tall = await sheetBox(page);
  // Screen 21: about 60 % of the screen.
  expect(tall.height).toBeGreaterThanOrEqual(440);
  expect(tall.height).toBeLessThanOrEqual(580);
  expect(tall.y + tall.height).toBeGreaterThanOrEqual(843);
  // The mini player keeps playing above with its scrubber.
  await expect(page.getByTestId('phone-mini-controls')).toBeVisible();
  await expect(page.getByTestId('phone-scene-label')).toBeVisible();
  // The transport is pinned at the bottom and the mic is visible.
  await expect(page.getByTestId('phone-dock-mic')).toBeVisible();
  await expect(page.getByTestId('phone-play-toggle')).toBeVisible();
  // The sheet shows the chips and the section content.
  await expect(page.getByRole('tab', { name: 'Model' })).toBeVisible();
  await expect(page.getByTestId('phone-panel-now')).toBeVisible();
  await expect(page.getByTestId('phone-pin-note')).toContainText('Remarks pin to');
  await page.screenshot({ path: `${SCREENSHOTS}/round5-phone-review5-tall.png` });

  await dragSheet(page, 400);
  await expect(review).toHaveAttribute('data-sheet', 'small');
  await page.waitForTimeout(350);
  const small = await sheetBox(page);
  expect(small.height).toBeLessThanOrEqual(360);
  await expect(page.getByTestId('phone-dock-mic')).toBeVisible();
  await expect(page.getByTestId('phone-video-thumb')).toHaveCount(5);
  await page.screenshot({ path: `${SCREENSHOTS}/round5-phone-review5-back-small.png` });
});

test('a chip tap opens the tall position', async ({ page }) => {
  await openReview(page);
  const review = page.getByTestId('phone-review');
  // Chips live in the tall position; open it via the handle first, then a
  // chip tap must keep it open and switch the section.
  await page.getByLabel('Pull up sheet').click();
  await expect(review).toHaveAttribute('data-sheet', 'tall');
  await page.getByRole('tab', { name: 'Claims' }).click();
  await expect(page.getByTestId('phone-panel-claims')).toBeVisible();
  await expect(review).toHaveAttribute('data-sheet', 'tall');
});

test('the first-visit hint shows once and is remembered', async ({ page }) => {
  await openReview(page);
  const hint = page.getByTestId('phone-review-hint');
  await expect(hint).toContainText('Swipe sideways or tap a thumbnail');
  await page.screenshot({ path: `${SCREENSHOTS}/round5-phone-review5-hint.png` });

  // A video switch dismisses it for good.
  await page.locator('[data-testid="phone-video-thumb"][data-candidate-id="c2"]').click();
  await expect(page.getByTestId('phone-review-hint')).toHaveCount(0);

  await page.reload();
  await page.evaluate(() => document.fonts.ready);
  await expect(page.getByTestId('video')).toBeVisible();
  await expect(page.getByTestId('phone-review-hint')).toHaveCount(0);
});

test('8 videos at 390x844: the thumb row scrolls sideways and the title keeps its line', async ({
  page,
}) => {
  /* walk-fixes2 (seen on the real app at d8f3c93): with 8 videos the thumb
     row took the whole width and squeezed the title to "Key ..." with the
     rev line wrapped into a narrow column. The row now scrolls sideways
     (the playing one scrolled into view) and the title + rev keep at least
     ~140 px, one line each. */
  await page.setViewportSize(VIEWPORT);
  await mockApi(page, { state: 'ready', extraReadyCandidates: 3 });
  /* The extra candidates answer with revision summaries; give their
     revisions a playable record so tapping one does not 404. Registered
     after mockApi: Playwright checks later routes first. */
  await page.route(/\/api\/revisions\/r-extra-\d+$/, async (route) => {
    const match = /r-extra-(\d+)$/.exec(new URL(route.request().url()).pathname);
    const index = match?.[1] ?? '1';
    await route.fulfill({
      status: 200,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ...data.revisionReady,
        id: `r-extra-${index}`,
        candidate_id: `c-extra-${index}`,
        number: 1,
        title: `Extra candidate ${index}`,
      }),
    });
  });
  await page.goto('/projects/p1/review');
  await page.evaluate(() => document.fonts.ready);
  await expect(page.getByTestId('video')).toBeVisible();

  await expect(page.getByTestId('phone-video-thumb')).toHaveCount(8);

  // The row scrolls sideways when the videos do not fit beside the title.
  const row = page.getByTestId('phone-thumbs-row');
  const rowInfo = await row.evaluate((el) => ({
    scrollWidth: el.scrollWidth,
    clientWidth: el.clientWidth,
    overflowX: getComputedStyle(el).overflowX,
  }));
  expect(rowInfo.overflowX).toBe('auto');
  expect(rowInfo.scrollWidth, 'the 8 thumbs do not fit and the row scrolls').toBeGreaterThan(
    rowInfo.clientWidth + 1,
  );

  // The title keeps at least ~140 px and each meta line stays one line.
  const titleBox = await page.getByTestId('phone-video-title').boundingBox();
  expect(titleBox).not.toBeNull();
  expect(titleBox?.width ?? 0).toBeGreaterThanOrEqual(140);
  expect(titleBox?.height ?? 99).toBeLessThanOrEqual(24);
  const revLine = page.getByTestId('phone-rev-line');
  await expect(revLine).toHaveText('rev 3 · 6 of 8 ready');
  const revBox = await revLine.boundingBox();
  expect(revBox?.height ?? 99).toBeLessThanOrEqual(20);

  // The sheet stays at its small ~240 px height (screen 20).
  const sheet = await sheetBox(page);
  expect(sheet.height).toBeGreaterThanOrEqual(220);
  expect(sheet.height).toBeLessThanOrEqual(360);

  const rowBox = await row.boundingBox();
  expect(rowBox).not.toBeNull();
  const playingThumb = page.locator('[data-testid="phone-video-thumb"][data-playing="true"]');
  const assertVisible = async (): Promise<void> => {
    const box = await playingThumb.boundingBox();
    expect(box).not.toBeNull();
    expect(box?.x ?? 99_999).toBeGreaterThanOrEqual((rowBox?.x ?? 0) - 1);
    expect((box?.x ?? 0) + (box?.width ?? 0)).toBeLessThanOrEqual(
      (rowBox?.x ?? 0) + (rowBox?.width ?? 0) + 1,
    );
  };

  // The playing thumbnail is visible without scrolling …
  await expect(playingThumb).toHaveAttribute('data-candidate-id', 'c1');
  await assertVisible();
  await page.screenshot({ path: `${SCREENSHOTS}/round5-phone-review5-8-videos.png` });

  // … and stays visible after switching to the last video: the row has
  // scrolled it into view.
  await page.locator('[data-testid="phone-video-thumb"][data-candidate-id="c-extra-3"]').click();
  await expect(page.getByTestId('phone-review')).toHaveAttribute('data-candidate', 'c-extra-3');
  await expect(playingThumb).toHaveAttribute('data-candidate-id', 'c-extra-3');
  await assertVisible();
  await expect(page.getByTestId('phone-video-title')).toHaveText('Extra candidate 3');
  await page.screenshot({ path: `${SCREENSHOTS}/round5-phone-review5-8-videos-last.png` });
});
