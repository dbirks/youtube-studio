/**
 * Stopping a video that is being made (contract: POST /api/revisions/{id}/stop).
 *
 * On desktop and on the phone, a revision in progress shows a quiet Stop;
 * one press posts the stop job (no extra confirmation — nothing is lost);
 * while the worker settles the cancel the button says "Stopping…"; the
 * settled revision says "Stopped" with "Continue", and Continue resumes the
 * retry endpoint so the video becomes playable again. Full-viewport
 * screenshots go to out/screens/.
 */

import { expect, test } from '@playwright/test';
import { mockApi } from './fixtures';

const SCREENSHOTS = 'out/screens';
const RENDERING_URL = '/projects/p1/review?candidate=c4&revision=r-c4-1';

test('a rendering video can be stopped and continued, on desktop and phone', async ({ page }) => {
  // --- desktop -------------------------------------------------------------
  await page.setViewportSize({ width: 1440, height: 900 });
  await mockApi(page, { state: 'partial' });
  await page.goto(RENDERING_URL);
  await page.evaluate(() => document.fonts.ready);
  await expect(page.getByTestId('video-rendering')).toBeVisible();
  await expect(page.getByTestId('video-rendering')).toContainText('68%');

  // A quiet Stop sits on the in-progress stage; no confirmation dialog.
  const stopButton = page.getByTestId('revision-stop');
  await expect(stopButton).toHaveText('Stop');
  const stopRequest = page.waitForRequest(
    (request) =>
      request.method() === 'POST' &&
      new URL(request.url()).pathname === '/api/revisions/r-c4-1/stop',
  );
  await stopButton.click();
  // While waiting for the worker: "Stopping…".
  await expect(stopButton).toHaveText('Stopping…');
  await stopRequest;

  // Settled: "Stopped" with the plain reason and "Continue".
  await expect(page.getByTestId('video-failed')).toContainText('Stopped');
  await expect(page.getByTestId('video-failed')).toContainText(
    'What was finished is kept; you can continue it.',
  );
  await expect(page.getByTestId('video-failed')).not.toContainText('Render failed');
  // The list beside it says the same thing.
  await expect(page.getByTestId('candidate-stop')).toHaveCount(0);
  const continueButton = page.getByTestId('video-failed').getByRole('button', { name: 'Continue' });
  await expect(continueButton).toBeVisible();
  await page.screenshot({ path: `${SCREENSHOTS}/review-stop-desktop-1440x900.png` });

  // Continue posts the retry job; the saved work finishes the video.
  const retryRequest = page.waitForRequest(
    (request) =>
      request.method() === 'POST' &&
      new URL(request.url()).pathname === '/api/revisions/r-c4-1/retry',
  );
  await continueButton.click();
  await retryRequest;
  await expect(page.getByTestId('video')).toBeVisible();

  // --- phone ---------------------------------------------------------------
  await page.setViewportSize({ width: 390, height: 844 });
  await mockApi(page, { state: 'partial' });
  await page.goto(RENDERING_URL);
  await page.evaluate(() => document.fonts.ready);
  await expect(page.getByTestId('phone-review')).toBeVisible();

  // The phone stop button is a 44 px touch target.
  const phoneStop = page.getByTestId('revision-stop');
  await expect(phoneStop).toHaveText('Stop');
  const phoneBox = await phoneStop.boundingBox();
  expect(phoneBox?.height ?? 0).toBeGreaterThanOrEqual(44);

  const phoneStopRequest = page.waitForRequest(
    (request) =>
      request.method() === 'POST' &&
      new URL(request.url()).pathname === '/api/revisions/r-c4-1/stop',
  );
  await phoneStop.click();
  await expect(phoneStop).toHaveText('Stopping…');
  await phoneStopRequest;

  await expect(page.getByTestId('phone-revision-stopped')).toContainText('Stopped');
  await expect(page.getByTestId('phone-revision-stopped')).toContainText(
    'What was finished is kept; you can continue it.',
  );
  await page.screenshot({ path: `${SCREENSHOTS}/review-stop-phone-390x844.png` });

  const phoneContinue = page.getByTestId('revision-continue');
  const phoneRetryRequest = page.waitForRequest(
    (request) =>
      request.method() === 'POST' &&
      new URL(request.url()).pathname === '/api/revisions/r-c4-1/retry',
  );
  await phoneContinue.click();
  await phoneRetryRequest;
  await expect(page.getByTestId('video')).toBeVisible();
});
