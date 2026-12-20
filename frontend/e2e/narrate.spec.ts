/**
 * Narration screen e2e (handoff 05; docs/contracts/app.md "Narration in the
 * owner's voice"). Mock data (fixtures) for the layout, the take states in
 * plain words, choosing and building. The recording flows drive the real
 * capture engine with a fake-microphone browser and the fake speech clip:
 * record -> stop -> the take is posted -> the word check settles. Recording
 * tests run in the desktop project only; the phone project covers layout.
 */

import {
  type Browser,
  type BrowserContext,
  chromium,
  expect,
  type Page,
  test,
} from '@playwright/test';
import { ensureCaptureAudio } from './capture-audio';
import { BASE_URL } from './constants';
import { mockApi } from './fixtures';

const SCREENSHOTS = 'out/screens';

/* One screenshot file per project and viewport size (task point 6: the
   phone run used to overwrite the desktop file). */
async function shot(page: Page, name: string): Promise<void> {
  const size = page.viewportSize() ?? { width: 1440, height: 900 };
  await page.screenshot({ path: `${SCREENSHOTS}/${name}-${size.width}x${size.height}.png` });
}

let speech: string | null = null;
try {
  speech = ensureCaptureAudio().speech;
} catch {
  // No ffmpeg: the recording tests skip; the layout tests still run.
  speech = null;
}

async function openNarrate(page: Page): Promise<void> {
  await mockApi(page, { state: 'ready' });
  await page.goto('/projects/p1/narrate');
  await page.evaluate(() => document.fonts.ready);
  await expect(page.getByTestId('narrate')).toBeVisible();
}

/**
 * The desktop/phone projects launch without a fake microphone, so the
 * recording tests launch their own browser with the fake speech clip (the
 * capture projects do the same in playwright.config.ts).
 */
async function openFakeMicNarrate(
  mockOptions: Parameters<typeof mockApi>[1],
): Promise<{ browser: Browser; context: BrowserContext; page: Page }> {
  const browser = await chromium.launch({
    args: [
      '--use-fake-device-for-media-stream',
      '--use-fake-ui-for-media-stream',
      `--use-file-for-fake-audio-capture=${speech ?? ''}`,
      '--autoplay-policy=no-user-gesture-required',
    ],
  });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    permissions: ['microphone'],
  });
  const page = await context.newPage();
  await mockApi(page, { state: 'ready', ...mockOptions });
  await page.goto(`${BASE_URL}/projects/p1/narrate`);
  await expect(page.getByTestId('narrate')).toBeVisible();
  return { browser, context, page };
}

const isCaptureCreate = (request: { method(): string; url(): string }): boolean =>
  request.method() === 'POST' && /\/api\/captures$/.test(new URL(request.url()).pathname);
const isTakePost = (request: { method(): string; url(): string }): boolean =>
  request.method() === 'POST' && request.url().includes('/narration/takes');
const isChoosePost = (request: { method(): string; url(): string }): boolean =>
  request.method() === 'POST' && request.url().includes('/narration/choose');
const isBuildPost = (request: { method(): string; url(): string }): boolean =>
  request.method() === 'POST' && request.url().includes('/narration/build');

test.describe('narration layout', () => {
  test('the page fits the viewport without scrolling', async ({ page }) => {
    await openNarrate(page);
    const viewport = page.viewportSize() ?? { width: 1440, height: 900 };
    const isPhone = viewport.width < 700;
    // No empty right panel: the shell hides it for this screen.
    await expect(page.getByTestId('shell-panel')).toBeHidden();

    if (isPhone) {
      // Teleprompter first, record controls fixed at the bottom, takes below.
      await expect(page.locator('.narrate__video-col')).toBeHidden();
      const prompter = page.getByTestId('narrate-prompter');
      const controls = page.getByTestId('narrate-controls');
      const takes = page.getByTestId('narrate-takes-body');
      await expect(prompter).toBeVisible();
      await expect(page.getByTestId('narrate-record')).toBeVisible();
      const controlBox = await controls.boundingBox();
      expect(controlBox, 'controls bar has a box').not.toBeNull();
      expect(
        Math.abs((controlBox?.y ?? 0) + (controlBox?.height ?? 0) - viewport.height),
        'controls bar sits at the bottom of the viewport',
      ).toBeLessThanOrEqual(2);
      const takesBox = await takes.boundingBox();
      const prompterBox = await prompter.boundingBox();
      expect((takesBox?.y ?? 0) > (prompterBox?.y ?? 0), 'takes are below the teleprompter').toBe(
        true,
      );
      const buildBox = await page.locator('.narrate__build').boundingBox();
      expect(
        (buildBox?.y ?? 0) >= (takesBox?.y ?? 0) + (takesBox?.height ?? 0) - 1,
        'the build controls do not overlap the takes list',
      ).toBe(true);
    } else {
      // Video column: the video with "video muted" inside and the timecode
      // line below; teleprompter with the script; controls under it.
      await expect(page.getByTestId('narrate-video')).toBeVisible();
      await expect(page.locator('.narrate__muted-chip')).toHaveText('video muted');
      await expect(page.getByTestId('narrate-video-time')).toContainText('follows your voice');
      await expect(page.getByTestId('narrate-video-time')).toContainText(/\d+:\d\d \/ \d+:\d\d/);
      const lines = page.getByTestId('narrate-line');
      await expect(lines).toHaveCount(7);
      await expect(lines.first()).toHaveAttribute('data-state', 'current');
      await expect(lines.nth(2)).toHaveAttribute('data-state', 'upcoming');
      await expect(page.getByTestId('narrate-record')).toBeVisible();
      await expect(page.getByTestId('narrate-redo')).toBeVisible();
      await expect(page.getByTestId('narrate-pause')).toBeVisible();
      await expect(page.getByTestId('narrate-explain')).toContainText('No take is overwritten');
    }

    // Nothing scrolls the page sideways; on desktop nothing scrolls at all.
    const metrics = await page.evaluate(() => ({
      overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      overflowY: document.documentElement.scrollHeight - window.innerHeight,
    }));
    expect(metrics.overflowX, 'no horizontal overflow').toBeLessThanOrEqual(1);
    if (!isPhone) {
      expect(metrics.overflowY, 'desktop fits without scrolling').toBeLessThanOrEqual(1);
    }
    await shot(page, 'narrate-layout');
  });

  test('1280x800 keeps every control visible without scrolling', async ({ page }, testInfo) => {
    testInfo.skip(
      testInfo.project.name !== 'desktop',
      'desktop viewport check; phone has its own layout test',
    );
    await openNarrate(page);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.evaluate(() => document.fonts.ready);
    await expect(page.getByTestId('narrate-record')).toBeVisible();
    await expect(page.getByTestId('narrate-redo')).toBeVisible();
    await expect(page.getByTestId('narrate-pause')).toBeVisible();
    await expect(page.getByTestId('narrate-build')).toBeVisible();
    const metrics = await page.evaluate(() => ({
      overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      overflowY: document.documentElement.scrollHeight - window.innerHeight,
    }));
    expect(metrics.overflowX, 'no horizontal overflow').toBeLessThanOrEqual(1);
    expect(metrics.overflowY, 'everything fits without scrolling').toBeLessThanOrEqual(1);
    await shot(page, 'narrate-small');
  });

  test('build is disabled with a reason while nothing is chosen', async ({ page }) => {
    await openNarrate(page);
    await expect(page.getByTestId('narrate-build')).toBeDisabled();
    await expect(page.getByTestId('narrate-build-reason')).toContainText('choose a take');
    await expect(page.getByTestId('narrate-build-count')).toContainText(
      'All 7 lines stay synthetic.',
    );
    // The synthetic voice is listed from the revision, with Play.
    await expect(page.getByTestId('narrate-take-synthetic')).toContainText('kokoro');
    await expect(page.getByTestId('narrate-take-synthetic')).toContainText('af_heart');
    await expect(page.getByTestId('narrate-takes-empty')).toContainText(
      'No takes for this line yet',
    );
  });

  test('seeded takes show plain-word states and can be chosen', async ({ page }) => {
    await mockApi(page, {
      state: 'ready',
      seededTakes: [
        { segment_id: 'l1', state: 'ok' },
        { segment_id: 'l2', state: 'differs' },
        { segment_id: 'l3', state: 'failed' },
      ],
    });
    await page.goto('/projects/p1/narrate');
    await expect(page.getByTestId('narrate')).toBeVisible();
    const lines = page.getByTestId('narrate-line');

    // Line 1 is the target: its take reads "Matches the script".
    await expect(page.getByTestId('narrate-take-state').first()).toContainText(
      'Matches the script',
    );
    // A stored take carries its measured length (the seeded 4-second
    // recording shows 0:04); "length unknown" is only for audio that
    // cannot be measured (ui-small-2).
    await expect(page.getByTestId('narrate-take-length').first()).toHaveText('0:04');
    // Choosing sends the request; the line shows the chosen take. The takes
    // column moves to the next line that still needs a voice.
    const chooseRequest = page.waitForRequest(isChoosePost);
    await page.getByTestId('narrate-take-use').first().click();
    await chooseRequest;
    await expect(lines.first()).toContainText('take 1 · matches the script');
    await expect(lines.first()).toHaveAttribute('data-chosen', 'true');
    await expect(page.getByTestId('narrate-build-count')).toContainText(
      '6 of 7 lines stay synthetic.',
    );
    await expect(page.getByTestId('narrate-build')).toBeEnabled();
    // Opening line 1 again marks its take chosen.
    await lines.first().click();
    await expect(page.getByTestId('narrate-take-chosen').first()).toBeVisible();

    // The synthetic voice row plays the revision's audio.
    const syntheticRequest = page.waitForRequest((request) =>
      request.url().includes('/api/media/'),
    );
    await page.getByTestId('narrate-synthetic-play').click();
    await syntheticRequest;

    // Line 3: the check could not run, and the screen says why.
    await lines.nth(2).click();
    await expect(page.getByTestId('narrate-take-state').first()).toContainText(
      'Could not be checked:',
    );

    // Line 2: a differing take, in words, and it can still be chosen.
    await lines.nth(1).click();
    await expect(page.getByTestId('narrate-take-state').first()).toContainText('2 words differ');
    await expect(page.getByTestId('narrate-take-state').first()).toContainText(
      'said “rows”, script says “one row”',
    );
    const differsChoose = page.waitForRequest(isChoosePost);
    await page.getByTestId('narrate-take-use').first().click();
    await differsChoose;
    await expect(lines.nth(1)).toContainText('take 1 · 2 words differ');
    await lines.nth(1).click();
    await expect(page.getByTestId('narrate-take-chosen').first()).toBeVisible();
  });

  test('no revision yet: say so plainly', async ({ page }) => {
    await mockApi(page, { state: 'ready' });
    await page.route('**/api/revisions/**', (route) =>
      route.fulfill({
        status: 404,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ error: { code: 'not_found', message: 'No such revision.' } }),
      }),
    );
    await page.goto('/projects/p1/narrate');
    await expect(page.getByTestId('narrate-empty')).toBeVisible();
    await expect(page.getByTestId('narrate-empty')).toContainText('No revision to narrate yet');
  });
});

test.describe('narration recording', () => {
  test.skip(speech === null, 'ffmpeg is missing; the fake speech clip cannot be built');

  // biome-ignore lint/correctness/noEmptyPattern: Playwright requires the fixtures parameter to be destructured.
  test('record a line: the capture and the take are posted, the check settles', async ({}, testInfo) => {
    testInfo.skip(
      testInfo.project.name !== 'desktop',
      'recording tests run in the desktop project; phone covers the layout',
    );
    test.setTimeout(120_000);
    const { browser, page } = await openFakeMicNarrate({});
    try {
      // The Record button sends the capture creation: no request, no test.
      const captureRequest = page.waitForRequest(isCaptureCreate);
      await page.getByTestId('narrate-record').click();
      await captureRequest;
      await expect(page.getByTestId('narrate-stop')).toBeVisible();
      await page.waitForTimeout(2_200);

      // Stop sends the recording; the screen posts it as the line's take.
      const takeRequest = page.waitForRequest(isTakePost);
      await page.getByTestId('narrate-stop').click();
      await takeRequest;

      // The take appears and its word check runs, then settles in plain words.
      await expect(page.getByTestId('narrate-take')).toBeVisible();
      // The server just stored the audio, so the take carries its length
      // (a timecode like 0:02), never "length unknown" (ui-small-2).
      await expect(page.getByTestId('narrate-take-length').first()).toHaveText(/^\d+:\d\d$/);
      await expect(page.getByTestId('narrate-take-state').first()).toContainText(
        'Checking the words…',
      );
      await expect(page.getByTestId('narrate-take-state').first()).toContainText(
        'Matches the script',
        { timeout: 15_000 },
      );

      // Play requests the take's audio.
      const audioRequest = page.waitForRequest((request) => request.url().includes('/audio'));
      await page.getByTestId('narrate-take-play').first().click();
      await audioRequest;

      // Choosing sends the request; the line shows the chosen take and the
      // takes column moves to the next line that still needs a voice.
      const chooseRequest = page.waitForRequest(isChoosePost);
      await page.getByTestId('narrate-take-use').first().click();
      await chooseRequest;
      await expect(page.getByTestId('narrate-line').first()).toContainText(
        'take 1 · matches the script',
      );
      await expect(page.getByTestId('narrate-line').first()).toHaveAttribute('data-chosen', 'true');
      await page.getByTestId('narrate-line').first().click();
      await expect(page.getByTestId('narrate-take-chosen').first()).toBeVisible();

      // Build: enabled now, posts, and links to the new version.
      await expect(page.getByTestId('narrate-build-count')).toContainText(
        '6 of 7 lines stay synthetic.',
      );
      const buildRequest = page.waitForRequest(isBuildPost);
      await page.getByTestId('narrate-build').click();
      await buildRequest;
      await expect(page.getByTestId('narrate-build-done')).toContainText('rev');
      await expect(page.getByTestId('narrate-build-done').getByRole('link')).toHaveAttribute(
        'href',
        /\/projects\/p1\/review\?revision=/,
      );
      await shot(page, 'narrate-recording');
    } finally {
      await browser.close();
    }
  });

  // biome-ignore lint/correctness/noEmptyPattern: Playwright requires the fixtures parameter to be destructured.
  test('Redo this line records another take and keeps the old one', async ({}, testInfo) => {
    testInfo.skip(
      testInfo.project.name !== 'desktop',
      'recording tests run in the desktop project; phone covers the layout',
    );
    test.setTimeout(120_000);
    const { browser, page } = await openFakeMicNarrate({
      seededTakes: [{ segment_id: 'l1', state: 'ok' }],
    });
    try {
      await expect(page.getByTestId('narrate-take-state').first()).toContainText(
        'Matches the script',
      );
      const redo = page.getByTestId('narrate-redo');
      await expect(redo, 'redo is enabled once the line has a take').toBeEnabled();

      const captureRequest = page.waitForRequest(isCaptureCreate);
      await redo.click();
      await captureRequest;
      await expect(page.getByTestId('narrate-stop')).toBeVisible();
      await page.waitForTimeout(2_200);
      const takeRequest = page.waitForRequest(isTakePost);
      await page.getByTestId('narrate-stop').click();
      await takeRequest;

      // Two takes: the new one first, the old one kept below it.
      await expect(page.getByTestId('narrate-take')).toHaveCount(2);
      await expect(page.getByTestId('narrate-take').first()).toContainText('Take 2');
      await expect(page.getByTestId('narrate-take').nth(1)).toContainText('Take 1');
      await expect(page.getByTestId('narrate-take').nth(1)).toContainText('Matches the script');
    } finally {
      await browser.close();
    }
  });

  // biome-ignore lint/correctness/noEmptyPattern: Playwright requires the fixtures parameter to be destructured.
  test('leaving the page mid-recording keeps the recording', async ({}, testInfo) => {
    testInfo.skip(
      testInfo.project.name !== 'desktop',
      'recording tests run in the desktop project; phone covers the layout',
    );
    test.setTimeout(120_000);
    const { browser, page } = await openFakeMicNarrate({});
    try {
      await page.getByTestId('narrate-record').click();
      await expect(page.getByTestId('narrate-stop')).toBeVisible();
      await page.waitForTimeout(1_000);

      // Away and back inside the app: the shared controller keeps recording.
      await page.getByRole('link', { name: '← Review' }).click();
      await expect(page).toHaveURL(/\/projects\/p1\/review$/);
      await page.getByRole('link', { name: 'Narrate', exact: true }).click();
      await expect(page.getByTestId('narrate')).toBeVisible();
      await expect(page.getByTestId('narrate-stop')).toBeVisible();
      await expect(page.getByTestId('narrate-elapsed')).not.toHaveText('0:00');

      const takeRequest = page.waitForRequest(isTakePost);
      await page.getByTestId('narrate-stop').click();
      await takeRequest;
      await expect(page.getByTestId('narrate-take')).toBeVisible();
    } finally {
      await browser.close();
    }
  });

  // biome-ignore lint/correctness/noEmptyPattern: Playwright requires the fixtures parameter to be destructured.
  test('reloading mid-recording keeps the recording: the offer sends it', async ({}, testInfo) => {
    testInfo.skip(
      testInfo.project.name !== 'desktop',
      'recording tests run in the desktop project; phone covers the layout',
    );
    test.setTimeout(150_000);
    const { browser, page } = await openFakeMicNarrate({});
    try {
      await page.getByTestId('narrate-record').click();
      await expect(page.getByTestId('narrate-stop')).toBeVisible();
      // Past the first 3 s chunk so there is something to recover.
      await page.waitForTimeout(3_800);

      await page.reload();
      await expect(page.getByTestId('narrate')).toBeVisible();
      const recovery = page.getByTestId('narrate-recovery');
      await expect(recovery, 'the interrupted recording is offered back').toBeVisible({
        timeout: 15_000,
      });
      await expect(recovery).toContainText('saved');

      const takeRequest = page.waitForRequest(isTakePost);
      await page.getByTestId('narrate-recovery-send').click();
      await takeRequest;
      await expect(page.getByTestId('narrate-take')).toBeVisible({ timeout: 15_000 });
    } finally {
      await browser.close();
    }
  });

  // biome-ignore lint/correctness/noEmptyPattern: Playwright requires the fixtures parameter to be destructured.
  test('going offline at stop keeps the recording; the take posts when back online', async ({}, testInfo) => {
    testInfo.skip(
      testInfo.project.name !== 'desktop',
      'recording tests run in the desktop project; phone covers the layout',
    );
    test.setTimeout(150_000);
    const { browser, context, page } = await openFakeMicNarrate({});
    try {
      await page.getByTestId('narrate-record').click();
      await expect(page.getByTestId('narrate-stop')).toBeVisible();
      await page.waitForTimeout(1_500);
      await context.setOffline(true);
      await page.getByTestId('narrate-stop').click();
      // Stop waits for the connection; the chunks are safe on the device.
      await page.waitForTimeout(500);
      await context.setOffline(false);

      // Either the upload completes by itself or an offer appears; both end
      // in the posted take.
      await expect
        .poll(
          async () => {
            if ((await page.getByTestId('narrate-take').count()) > 0) return 'take';
            if ((await page.getByTestId('narrate-recovery').count()) > 0) return 'offer';
            return 'waiting';
          },
          { timeout: 30_000 },
        )
        .not.toBe('waiting');
      if ((await page.getByTestId('narrate-recovery').count()) > 0) {
        const takeRequest = page.waitForRequest(isTakePost);
        await page.getByTestId('narrate-recovery-send').click();
        await takeRequest;
      }
      await expect(page.getByTestId('narrate-take')).toBeVisible({ timeout: 15_000 });
    } finally {
      await browser.close();
    }
  });
});
