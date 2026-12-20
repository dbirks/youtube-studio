/**
 * Review screen e2e: video stage and size, timeline geometry on the shared
 * time scale, playhead/Now agreement after a seek, candidate switching and
 * keyboard, invalid-card fallback, partial (rendering), failed, endpoint-down
 * and the phone layout with scene ticks, swipe and the pull-up sheet.
 * Full-viewport screenshots go to out/screens/.
 */

import { expect, type Page, test } from '@playwright/test';
import { mockApi } from './fixtures';

const SCREENSHOTS = 'out/screens';
const DURATION_MS = 6000;

async function openReview(
  page: Page,
  viewport: { width: number; height: number },
  url = '/projects/p1/review',
): Promise<void> {
  await page.setViewportSize(viewport);
  await mockApi(page, { state: 'ready' });
  await page.goto(url);
  await page.evaluate(() => document.fonts.ready);
  await expect(page.getByTestId('video')).toBeVisible();
}

async function expectNoHorizontalScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, 'horizontal overflow').toBeLessThanOrEqual(1);
}

test.describe('review: ready at desktop sizes', () => {
  test('stage, timeline, dock and panel render; video is at least 270x480', async ({ page }) => {
    await openReview(page, { width: 1440, height: 900 });

    const frame = await page.locator('.video-stage__frame').boundingBox();
    expect(frame).not.toBeNull();
    expect(frame?.width).toBeGreaterThanOrEqual(270);
    expect(frame?.height).toBeGreaterThanOrEqual(480);

    await expect(page.getByTestId('revision-meta')).toContainText('rev 3');
    // Meta lists only the parts that exist and never ends in a separator
    // (visual review 7).
    const metaText = (await page.getByTestId('revision-meta').textContent()) ?? '';
    expect(metaText).toMatch(/^rev 3 · 0:06( · (ready .+|latest))*$/);
    expect(metaText.trimEnd().endsWith('·')).toBe(false);
    // Breadcrumbs show the project's title, not "Project p1" (visual review 5).
    const breadcrumb = page.getByLabel('Breadcrumb');
    await expect(breadcrumb).toContainText('KV cache growth');
    await expect(breadcrumb).not.toContainText('Project p1');
    // Captions are part of the picture: no overlay, no <track> (visual review 6).
    await expect(page.getByTestId('captions')).toHaveCount(0);
    await expect(page.locator('video track')).toHaveCount(0);
    await expect(page.getByTestId('candidate-row').first()).toContainText('Growing shelf');
    await expect(page.getByTestId('play-button')).toBeVisible();
    await expect(page.getByTestId('timecode')).toHaveText('0:00 / 0:06');
    const timeline = page.getByTestId('timeline');
    await expect(timeline.getByText('SCENES', { exact: true })).toBeVisible();
    await expect(timeline.getByText('SCRIPT', { exact: true })).toBeVisible();
    await expect(timeline.getByText('YOU', { exact: true })).toBeVisible();
    await expect(page.getByTestId('tl-scene')).toHaveCount(4);
    await expect(page.getByTestId('tl-line')).toHaveCount(7);
    await expect(page.getByTestId('remark-pin')).toHaveCount(2);
    await expect(page.getByTestId('dock-chips')).toContainText('Growing shelf · rev 3');
    await expect(page.getByTestId('review-panel')).toBeVisible();
    await expect(page.getByTestId('panel-chip')).toHaveCount(5);
    await expect(page.getByTestId('panel-saying')).toContainText('Every token you add, one row');
    // Scene 1's two script lines share claim cl1: it is listed once (visual review 8).
    await expect(
      page.getByTestId('panel-now').getByText('One K and one V row per token per layer.'),
    ).toHaveCount(1);

    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/review-ready-1440x900.png` });
  });

  test('1280x800 keeps the video at least 270x480', async ({ page }) => {
    await openReview(page, { width: 1280, height: 800 });
    const frame = await page.locator('.video-stage__frame').boundingBox();
    expect(frame?.width).toBeGreaterThanOrEqual(270);
    expect(frame?.height).toBeGreaterThanOrEqual(480);
    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/review-ready-1280x800.png` });
  });

  test('8 candidates keep the timeline and the dock inside the 1440x900 viewport', async ({
    page,
  }) => {
    /* ui-review-fit2 item 1: with 8 candidates the list used to grow
       <main> to 1045 px and push SCENES/SCRIPT/YOU and the feedback dock
       below the fold. The list now scrolls inside its own area. */
    await page.setViewportSize({ width: 1440, height: 900 });
    await mockApi(page, { state: 'ready', extraReadyCandidates: 3 });
    await page.goto('/projects/p1/review');
    await page.evaluate(() => document.fonts.ready);
    await expect(page.getByTestId('video')).toBeVisible();
    await expect(page.getByTestId('candidate-row')).toHaveCount(8);

    // The candidate list scrolls inside its own area; it never grows the page.
    const listOverflows = await page
      .getByTestId('candidate-list')
      .evaluate((el) => el.scrollHeight > el.clientHeight + 1);
    expect(listOverflows, 'candidate list scrolls internally').toBe(true);

    // The timeline and the dock are within the viewport without scrolling.
    const timelineBox = await page.getByTestId('timeline').boundingBox();
    const dockBox = await page.getByTestId('feedback-dock').boundingBox();
    expect(timelineBox).not.toBeNull();
    expect(dockBox).not.toBeNull();
    expect((timelineBox?.y ?? 0) + (timelineBox?.height ?? 0)).toBeLessThanOrEqual(900);
    expect((dockBox?.y ?? 0) + (dockBox?.height ?? 0)).toBeLessThanOrEqual(900);

    // Nothing is pushed below the fold: the main column does not scroll.
    const mainOverflow = await page
      .locator('.shell-main')
      .evaluate((el) => el.scrollHeight - el.clientHeight);
    expect(mainOverflow, 'main column fits the viewport').toBeLessThanOrEqual(1);
    await page.screenshot({ path: `${SCREENSHOTS}/review-8-candidates-1440x900.png` });
  });

  test('timeline geometry: scene edges and pins within 1px of time/duration*width', async ({
    page,
  }) => {
    await openReview(page, { width: 1440, height: 900 });
    const track = await page.getByTestId('timeline-track').boundingBox();
    expect(track).not.toBeNull();
    const width = track?.width ?? 0;

    const expected = [
      { start: 0, end: 1400 },
      { start: 1400, end: 2600 },
      { start: 2600, end: 4600 },
      { start: 4600, end: 6000 },
    ];
    const scenes = page.getByTestId('tl-scene');
    await expect(scenes).toHaveCount(expected.length);
    for (const [index, scene] of expected.entries()) {
      const box = await scenes.nth(index).boundingBox();
      expect(box).not.toBeNull();
      const expectedLeft = (track?.x ?? 0) + (scene.start / DURATION_MS) * width;
      const expectedWidth = ((scene.end - scene.start) / DURATION_MS) * width;
      expect(Math.abs((box?.x ?? 0) - expectedLeft), `scene ${index} left`).toBeLessThanOrEqual(1);
      expect(
        Math.abs((box?.width ?? 0) - expectedWidth),
        `scene ${index} width`,
      ).toBeLessThanOrEqual(1);
    }

    const pins = page.getByTestId('remark-pin');
    await expect(pins).toHaveCount(2);
    const pinTimes = [1000, 3800];
    for (const [index, atMs] of pinTimes.entries()) {
      const box = await pins.nth(index).boundingBox();
      const expectedLeft = (track?.x ?? 0) + (atMs / DURATION_MS) * width;
      expect(Math.abs((box?.x ?? 0) - expectedLeft), `pin ${index} left`).toBeLessThanOrEqual(1);
    }
  });

  test('playhead and Now panel agree after a seek', async ({ page }) => {
    await openReview(page, { width: 1440, height: 900 });
    await page.evaluate(() => {
      const video = document.querySelector<HTMLVideoElement>('[data-testid="video"]');
      if (video === null) throw new Error('no video');
      video.currentTime = 2;
    });
    // Scene s2 (1400–2600 ms) contains 2 s; its script line is saying.
    await expect(page.getByTestId('panel-now')).toContainText('Rows stack up');
    await expect(page.getByTestId('panel-saying')).toContainText('one row to the cache');
    await expect(page.getByTestId('timecode')).toHaveText('0:02 / 0:06');

    const track = await page.getByTestId('timeline-track').boundingBox();
    const playhead = await page.getByTestId('playhead').boundingBox();
    const expectedLeft = (track?.x ?? 0) + (2000 / DURATION_MS) * (track?.width ?? 0);
    expect(Math.abs((playhead?.x ?? 0) - expectedLeft)).toBeLessThanOrEqual(2);

    await page.screenshot({ path: `${SCREENSHOTS}/review-seek-1440x900.png` });
  });
});

test.describe('review: keyboard', () => {
  test('arrows switch candidates, J/L seek, Space plays, Esc closes the remark', async ({
    page,
  }) => {
    await openReview(page, { width: 1440, height: 900 });

    // ← → switch candidates.
    await page.keyboard.press('ArrowRight');
    await expect(page.locator('h1')).toHaveText('Bytes per token');
    await page.keyboard.press('ArrowLeft');
    await expect(page.locator('h1')).toHaveText('Growing shelf');

    // J/L seek ±5 s.
    await page.keyboard.press('l');
    await expect(page.getByTestId('timecode')).toHaveText('0:05 / 0:06');
    await page.keyboard.press('j');
    await expect(page.getByTestId('timecode')).toHaveText('0:00 / 0:06');

    // Space toggles playback.
    await page.keyboard.press(' ');
    await expect(page.getByTestId('play-button')).toHaveAttribute('data-playing', 'true');
    await page.keyboard.press(' ');
    await expect(page.getByTestId('play-button')).toHaveAttribute('data-playing', 'false');

    // A pin opens the remark; Esc closes it.
    await page.getByTestId('remark-pin').first().click();
    await expect(page.getByTestId('open-remark')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.getByTestId('open-remark')).toHaveCount(0);
  });
});

test.describe('review: cards', () => {
  test('an invalid card renders as fallback text with no actions', async ({ page }) => {
    await openReview(page, { width: 1440, height: 900 });
    await page.locator('[data-testid="panel-chip"]', { hasText: 'Director' }).click();
    const director = page.getByTestId('panel-director');
    await expect(director).toBeVisible();
    const fallback = director.locator('.fallback-card--invalid', {
      hasText: "Shown as text: this card couldn't be displayed",
    });
    await expect(fallback).toBeVisible();
    // The broken card itself carries no buttons.
    const brokenCard = director.locator('[data-testid="card-question"]', {
      hasText: 'Comparison of the two scene orders',
    });
    await expect(brokenCard.locator('button')).toHaveCount(0);
    // The valid question card still has its choices.
    await expect(
      director
        .locator('[data-testid="card-question"]', { hasText: 'INT4 weight-only or W8A8' })
        .locator('button')
        .first(),
    ).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/review-invalid-card-1440x900.png` });
  });
});

test.describe('review: partial and failed', () => {
  test('rendering candidate is dashed, not playable; failed shows reason and Retry', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await mockApi(page, { state: 'partial' });
    await page.goto('/projects/p1/review');
    await page.evaluate(() => document.fonts.ready);
    await expect(page.getByTestId('video')).toBeVisible();

    // Rendering candidate: dashed row with %, selecting it shows no video.
    const renderingRow = page.locator('[data-testid="candidate-row"]', {
      hasText: 'Where memory goes',
    });
    await expect(renderingRow).toHaveClass(/candidate--static/);
    await renderingRow.click();
    await expect(page.getByTestId('video-rendering')).toBeVisible();
    await expect(page.getByTestId('video')).toHaveCount(0);
    await expect(page.getByTestId('video-rendering')).toContainText('68%');
    // A video that does not exist has no playhead, no scene times and no
    // publish/compare/narrate (visual review 7).
    await expect(page.getByTestId('revision-meta')).toHaveText('rev 1 · rendering 68%');
    await expect(page.getByTestId('play-button')).toHaveCount(0);
    await expect(page.getByTestId('timecode')).toHaveCount(0);
    await expect(page.getByTestId('timeline')).toHaveCount(0);
    for (const label of ['Compare', 'Narrate', 'Publish…']) {
      const button = page.getByRole('button', { name: label });
      await expect(button).toBeDisabled();
      expect((await button.getAttribute('title')) ?? '').not.toBe('');
    }
    await expect(page.getByRole('link', { name: 'Versions' })).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/review-partial-1440x900.png` });

    // Failed candidate: reason + Retry; a successful retry makes it playable.
    await mockApi(page, { state: 'failed' });
    await page.goto('/projects/p1/review');
    const failedRow = page.locator('[data-testid="candidate-row"]', { hasText: 'Sliding windows' });
    await failedRow.click();
    await expect(page.getByTestId('video-failed')).toBeVisible();
    await expect(page.getByTestId('video-failed')).toContainText('sandbox ran out of memory');
    // Sentence case heading; the reason does not repeat its first words
    // (visual review 9).
    await expect(page.getByTestId('video-failed')).toContainText('Render failed');
    await expect(page.getByTestId('video-failed')).not.toContainText('Render failed:');
    await expect(page.getByTestId('revision-meta')).toHaveText('rev 1 · failed');
    await page.screenshot({ path: `${SCREENSHOTS}/review-failed-1440x900.png` });
    // Retry posts to the contract endpoint POST /api/revisions/{id}/retry
    // (visual review 14).
    const retryRequest = page.waitForRequest(
      (request) =>
        request.method() === 'POST' &&
        new URL(request.url()).pathname === '/api/revisions/r-c5-1/retry',
    );
    await page.getByTestId('video-failed').getByRole('button', { name: 'Retry' }).click();
    await retryRequest;
    await expect(page.getByTestId('video')).toBeVisible();
  });
});

test.describe('review: endpoint down', () => {
  test('shows an error state with Retry', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await mockApi(page, { state: 'down' });
    await page.goto('/projects/p1/review');
    await expect(page.getByTestId('review-error')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Retry' })).toBeVisible();
    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/review-down-1440x900.png` });
  });
});

test.describe('review: phone', () => {
  test('scene ticks, scene label, swipe between candidates, pull-up sheet', async ({ browser }) => {
    const context = await browser.newContext({
      viewport: { width: 390, height: 844 },
      hasTouch: true,
    });
    const page = await context.newPage();
    await mockApi(page, { state: 'ready' });
    await page.goto('/projects/p1/review');
    await page.evaluate(() => document.fonts.ready);

    await expect(page.getByTestId('video')).toBeVisible();
    // No top bar on phone review; the back button sits on the video area
    // (visual review 3).
    await expect(page.getByTestId('shell-header')).toHaveCount(0);
    await expect(page.getByLabel('Back', { exact: true })).toBeVisible();
    // Scene ticks on the scrubber (scenes 2–4 start after 0).
    await expect(page.locator('.scrubber__tick')).toHaveCount(3);
    await expect(page.getByTestId('phone-scene-label')).toHaveText(
      'Scene 1 of 4 · Remember every token',
    );
    await expect(page.getByTestId('phone-timecode')).toHaveText('0:00 / 0:06');
    await expect(page.getByTestId('phone-pin-note')).toHaveCount(0); // small sheet: no pin line
    // Round 5 (screen 20): the sheet opens small and carries the video
    // thumbnails with the title and the "rev N · i of n ready" line — the
    // switcher David could not find on the phone.
    await expect(page.locator('[data-testid="phone-review"]')).toHaveAttribute(
      'data-sheet',
      'small',
    );
    await expect(page.getByTestId('phone-video-thumb')).toHaveCount(5);
    await expect(page.getByTestId('phone-rev-line')).toHaveText('rev 3 · 3 of 5 ready');
    await expect(page.getByTestId('phone-candidate')).toHaveCount(0);
    const scrubberBox = await page.locator('.phone-review__scrubber').boundingBox();
    const sceneRowBox = await page.locator('.phone-review__scene-row').boundingBox();
    expect(scrubberBox).not.toBeNull();
    expect(sceneRowBox).not.toBeNull();
    expect(sceneRowBox?.y ?? 0).toBeGreaterThanOrEqual(
      (scrubberBox?.y ?? 0) + (scrubberBox?.height ?? 0),
    );
    // Captions are part of the picture on the phone too (visual review 6).
    await expect(page.locator('video track')).toHaveCount(0);

    // Swipe left → next candidate; swipe right → back.
    const client = await context.newCDPSession(page);
    const swipe = async (fromX: number, toX: number): Promise<void> => {
      await client.send('Input.dispatchTouchEvent', {
        type: 'touchStart',
        touchPoints: [{ x: fromX, y: 260 }],
      });
      await client.send('Input.dispatchTouchEvent', {
        type: 'touchMove',
        touchPoints: [{ x: toX, y: 260 }],
      });
      await client.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    };
    const review = page.getByTestId('phone-review');
    await expect(review).toHaveAttribute('data-candidate', 'c1');
    await swipe(260, 100);
    await expect(review).toHaveAttribute('data-candidate', 'c2');
    await swipe(100, 260);
    await expect(review).toHaveAttribute('data-candidate', 'c1');

    // Pull-up sheet: small by default (round 5, screen 20); the handle
    // toggles between the two snap positions.
    await expect(page.locator('.phone-sheet__body')).toHaveCount(0);
    await page.getByLabel('Pull up sheet').click();
    await expect(page.locator('.phone-sheet__body')).toBeVisible();
    await expect(page.locator('[data-testid="phone-review"]')).toHaveAttribute(
      'data-sheet',
      'tall',
    );
    await page.getByLabel('Collapse sheet').click();
    await expect(page.locator('.phone-sheet__body')).toHaveCount(0);

    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(1);
    await page.screenshot({ path: `${SCREENSHOTS}/review-phone-390x844.png` });
    await context.close();
  });

  test('the sheet reaches the bottom edge and the video starts at the top', async ({ page }) => {
    await openReview(page, { width: 390, height: 844 });
    const sheetBox = await page.locator('.phone-sheet').boundingBox();
    const videoBox = await page.locator('.phone-review__video-box').boundingBox();
    expect(sheetBox).not.toBeNull();
    expect(videoBox).not.toBeNull();
    /* Round 5 (screen 20): the sheet opens SMALL (about 240 px, content-
     * driven) instead of the old expanded sheet that started at y≈486;
     * it still reaches the bottom edge and the video still starts at the
     * very top, filling the space above the sheet. */
    expect((sheetBox?.y ?? 0) + (sheetBox?.height ?? 0)).toBeGreaterThanOrEqual(843);
    expect(videoBox?.y ?? 99).toBeLessThanOrEqual(1);
    expect(sheetBox?.y ?? 999).toBeGreaterThan(450);
    expect(sheetBox?.y ?? 999).toBeLessThan(700);
    const paddingBottom = await page
      .locator('.phone-sheet')
      .evaluate((el) => getComputedStyle(el).paddingBottom);
    // 24px content padding plus the safe-area inset (0 in this viewport).
    expect(paddingBottom.startsWith('24px')).toBe(true);
    await page.screenshot({ path: `${SCREENSHOTS}/review-phone-sheet-geometry-390x844.png` });
  });
});

test.describe('review: the feedback dock', () => {
  test('the mic starts a real review capture; a blocked mic is reported in the dock', async ({
    page,
  }) => {
    await openReview(page, { width: 1440, height: 900 });
    const mic = page.getByTestId('dock-mic');
    await expect(mic).toHaveAttribute('aria-label', 'Start a review session');
    await expect(page.getByTestId('dock-chips')).toContainText('Growing shelf · rev 3');
    await mic.click();
    // This project runs without a fake-audio device, so getUserMedia fails
    // here: the dock must say so in plain words instead of pretending to
    // record (the real-device path is review-voice.spec.ts).
    await expect(page.getByTestId('dock-status')).toContainText(/microphone/i, {
      timeout: 15_000,
    });
    // The mic is offered again after the failure.
    await expect(mic).toHaveAttribute('aria-label', 'Start a review session');
  });

  test('the phone sheet carries the same mic and its states', async ({ browser }) => {
    const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
    const page = await context.newPage();
    await mockApi(page, { state: 'ready' });
    await page.goto('/projects/p1/review');
    await expect(page.getByTestId('phone-review')).toBeVisible();
    const mic = page.getByTestId('phone-dock-mic');
    await expect(mic).toHaveAttribute('aria-label', 'Talk about this');
    await expect(page.getByTestId('phone-pin-note')).toHaveCount(0); // small sheet: no pin line
    await mic.click();
    await expect(page.getByTestId('phone-dock-status')).toContainText(/microphone/i, {
      timeout: 15_000,
    });
    await context.close();
  });
});

test.describe('review actions carry the video being watched', () => {
  // Seen live 2026-12-19: Publish… opened /publish with no revision, and the page fell back to the
  // project's suggested revision: another video than the one on screen.
  for (const [label, pattern] of [
    ['Publish…', /\/projects\/p1\/publish\?revision=[^&]+$/],
    ['Narrate', /\/projects\/p1\/narrate\?revision=[^&]+$/],
    ['Compare', /\/projects\/p1\/compare\?a=[^&]+$/],
  ] as const) {
    test(`${label} names the watched revision`, async ({ page }) => {
      await openReview(page, { width: 1440, height: 900 });
      // A ready video's actions are links (disabled buttons only while it renders).
      await page.getByRole('link', { name: label }).click();
      await expect(page).toHaveURL(pattern);
    });
  }

  test('Versions names the watched video', async ({ page }) => {
    await openReview(page, { width: 1440, height: 900 });
    await expect(page.getByRole('link', { name: 'Versions' })).toHaveAttribute(
      'href',
      /\/projects\/p1\/versions\?candidate=[^&]+$/,
    );
  });
});
