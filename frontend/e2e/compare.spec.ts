/**
 * Compare screen e2e (docs/contracts/app.md, handoff 03): synced playback,
 * sync-by-scene, sound on exactly one video, combine (success and failure),
 * the fewer-than-two state, loading, endpoint-down and request-error states,
 * at 1440x900, 1280x800 and 390x844, with full-viewport screenshots into
 * out/screens/. Fixtures from e2e/fixtures-b (mock data).
 */

import { expect, type Page, test } from '@playwright/test';
import { type MockOptionsB, mockApiB } from './fixtures-b';

const SCREENSHOTS = 'out/screens';

interface VideoTimes {
  a: number;
  b: number;
  aMuted: boolean;
  bMuted: boolean;
}

async function openCompare(
  page: Page,
  viewport: { width: number; height: number },
  path = '/projects/p1/compare',
  options: MockOptionsB = {},
) {
  await page.setViewportSize(viewport);
  const requests = await mockApiB(page, options);
  await page.goto(path);
  await page.evaluate(() => document.fonts.ready);
  return requests;
}

async function videoTimes(page: Page): Promise<VideoTimes> {
  return page.evaluate(() => {
    const a = document.querySelector<HTMLVideoElement>('[data-testid="compare-video-a"]');
    const b = document.querySelector<HTMLVideoElement>('[data-testid="compare-video-b"]');
    return {
      a: a?.currentTime ?? -1,
      b: b?.currentTime ?? -1,
      aMuted: a?.muted ?? true,
      bMuted: b?.muted ?? true,
    };
  });
}

async function expectNoHorizontalScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, 'horizontal overflow').toBeLessThanOrEqual(1);
}

async function waitForBothTimes(page: Page, a: number, b: number): Promise<void> {
  await page.waitForFunction(
    ([ta, tb]) => {
      const va = document.querySelector<HTMLVideoElement>('[data-testid="compare-video-a"]');
      const vb = document.querySelector<HTMLVideoElement>('[data-testid="compare-video-b"]');
      return (
        va !== null &&
        vb !== null &&
        Math.abs(va.currentTime - ta) < 0.1 &&
        Math.abs(vb.currentTime - tb) < 0.1
      );
    },
    [a, b] as const,
    { timeout: 3000 },
  );
}

const DESKTOP = { width: 1440, height: 900 };
const SMALL = { width: 1280, height: 800 };
const PHONE = { width: 390, height: 844 };

test.describe('compare: ready project', () => {
  test('two pickers over every ready revision, synced transport', async ({ page }) => {
    await openCompare(page, DESKTOP);
    await expect(page.getByTestId('compare')).toBeVisible();
    // Six ready revisions exist in the fixture (five on Growing shelf, one
    // on Bytes per token); both pickers list every one of them.
    const optionsA = await page.getByTestId('compare-picker-a').locator('option').count();
    const optionsB = await page.getByTestId('compare-picker-b').locator('option').count();
    expect(optionsA).toBe(6);
    expect(optionsB).toBe(6);
    // Opens on the newest ready revision (r3, Growing shelf) and the newest
    // ready revision of a different candidate (Bytes per token) — comparing
    // a candidate with itself says nothing.
    await expect(page.getByTestId('compare-picker-a')).toHaveValue('r3');
    await expect(page.getByTestId('compare-picker-b')).toHaveValue('r-c2-1');
    await expect(page.getByTestId('compare-dock-chips')).toContainText(
      'Growing shelf rev 3 vs Bytes per token rev 1',
    );
    await expect(page.getByTestId('compare-video-a')).toBeVisible();
    await expect(page.getByTestId('compare-video-b')).toBeVisible();
    // One concise line with each mental model (ui-compare-publish2 item 1):
    // the first sentence of the paragraph, cut on a word boundary with no
    // ellipsis after sentence-ending punctuation, the full text on hover
    // and click. Bytes per token carries a one-line idea, so its line
    // stays a plain paragraph.
    const mentalA = page.getByTestId('compare-mental-a');
    await expect(mentalA).toContainText(
      'Picture a shelf where every spoken token adds one row, and the cost of recall is simply how long the shelf has grown.',
    );
    await expect(mentalA).not.toContainText('grown.\u2026');
    await expect(mentalA).not.toContainText('The librarian walks');
    await expect(mentalA).toHaveAttribute('title', /The librarian walks the shelf once/);
    await mentalA.click();
    await expect(mentalA).toContainText(
      'The librarian walks the shelf once and finds the phrase, so lookup never becomes a search.',
    );
    await mentalA.click();
    await expect(mentalA).not.toContainText('The librarian walks');
    await expect(page.getByTestId('compare-mental-b')).toHaveText('Count the bytes.');
    // The director's comparison note below Combine: the pick-first sentence
    // the API carries on the project (Home's ready card shows the same one).
    await expect(page.getByTestId('compare-director')).toContainText('Director');
    await expect(page.getByTestId('compare-director-text')).toContainText(
      'Start with “Growing shelf”, the one I’d watch first.',
    );
    // Both originals stay as they are (copy from the combine card).
    await expect(page.getByText('Both originals stay as they are.')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/compare-ready-1440x900.png` });
  });

  test('1280x800 renders the same layout', async ({ page }) => {
    await openCompare(page, SMALL);
    await expect(page.getByTestId('compare')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/compare-ready-1280x800.png` });
  });

  test('phone: one column, no horizontal scroll, 44px targets', async ({ page }) => {
    await openCompare(page, PHONE);
    await expect(page.getByTestId('compare')).toBeVisible();
    await expectNoHorizontalScroll(page);
    const picker = await page.getByTestId('compare-picker-a').boundingBox();
    expect(picker?.height ?? 0).toBeGreaterThanOrEqual(44);
    const sound = await page.getByTestId('compare-sound-a').boundingBox();
    expect(sound?.height ?? 0).toBeGreaterThanOrEqual(44);
    await page.screenshot({ path: `${SCREENSHOTS}/compare-ready-390x844.png` });
  });
});

test.describe('compare: synced playback', () => {
  test('play both, pause both, and one video has sound', async ({ page }) => {
    await openCompare(page, DESKTOP);
    await expect(page.getByTestId('compare-video-a')).toBeVisible();
    // Exactly one video has sound, and it is clear which.
    let times = await videoTimes(page);
    expect(times.aMuted).toBe(false);
    expect(times.bMuted).toBe(true);
    await expect(page.getByTestId('compare-sound-a')).toHaveText('Sound on');
    await expect(page.getByTestId('compare-sound-b')).toHaveText('Muted');
    // Moving the sound to the other video makes it clear again.
    await page.getByTestId('compare-sound-b').click();
    times = await videoTimes(page);
    expect(times.aMuted).toBe(true);
    expect(times.bMuted).toBe(false);

    await page.getByTestId('compare-toggle').click();
    await page.waitForFunction(
      () => {
        const va = document.querySelector<HTMLVideoElement>('[data-testid="compare-video-a"]');
        return va !== null && !va.paused;
      },
      undefined,
      { timeout: 3000 },
    );
    await expect(page.getByTestId('compare-toggle')).toHaveText('Pause both');
    await page.getByTestId('compare-toggle').click();
    await page.waitForFunction(
      () => {
        const va = document.querySelector<HTMLVideoElement>('[data-testid="compare-video-a"]');
        return va?.paused ?? false;
      },
      undefined,
      { timeout: 3000 },
    );
    await expect(page.getByTestId('compare-toggle')).toHaveText('Play both');
  });

  test('seek keeps both videos in sync under 100 ms (time mode)', async ({ page }) => {
    await openCompare(page, DESKTOP);
    await expect(page.getByTestId('compare-video-a')).toBeVisible();
    await page.getByTestId('compare-scrubber').fill('2000');
    // The seek applies to both videos immediately.
    let times = await videoTimes(page);
    expect(Math.abs(times.a - 2), 'video A seek error').toBeLessThan(0.1);
    expect(Math.abs(times.b - 2), 'video B sync error').toBeLessThan(0.1);
    await waitForBothTimes(page, 2, 2);
    times = await videoTimes(page);
    expect(Math.abs(times.a - times.b), 'sync drift').toBeLessThan(0.1);
    await page.screenshot({ path: `${SCREENSHOTS}/compare-seek-sync-1440x900.png` });
  });

  test('sync by scene lines up scene starts by order', async ({ page }) => {
    // Explicit pair: A = r3 (scenes at 0/1.4/2.6/4.6 s), B = r2b (scenes at
    // 0/2.0/3.5/5.2 s), so scene starts differ by order.
    await openCompare(page, DESKTOP, '/projects/p1/compare?a=r3&b=r2b');
    await expect(page.getByTestId('compare-video-a')).toBeVisible();
    await page.getByTestId('compare-sync-by-scene').click();
    await expect(page.getByTestId('compare-sync-by-scene')).toHaveAttribute('aria-pressed', 'true');
    // Video A is at 2.0 s inside its scene 2 (1.4–2.6 s); video B's scene 2
    // starts at 2.0 s, so B shows 2.0 + (2.0 - 1.4) = 2.6 s: scene starts
    // line up by order, the elapsed time inside the scene is kept.
    await page.getByTestId('compare-scrubber').fill('2000');
    await waitForBothTimes(page, 2, 2.6);
    const times = await videoTimes(page);
    expect(Math.abs(times.a - 2), 'scene sync error A').toBeLessThan(0.1);
    expect(Math.abs(times.b - 2.6), 'scene sync error B').toBeLessThan(0.1);
    await page.screenshot({ path: `${SCREENSHOTS}/compare-scene-sync-1440x900.png` });
  });
});

test.describe('compare: combine', () => {
  test('posts /combine and shows the new revision as a working row', async ({ page }) => {
    const requests = await openCompare(page, DESKTOP, '/projects/p1/compare?a=r3&b=r2b');
    await expect(page.getByTestId('compare-combine-submit')).toBeVisible();
    // The combine action spans the card, as on the canvas.
    const combineCard = await page.locator('.compare__combine').boundingBox();
    const combineButton = await page.getByTestId('compare-combine-submit').boundingBox();
    expect(combineCard).not.toBeNull();
    expect(combineButton).not.toBeNull();
    expect((combineButton?.width ?? 0) + 40).toBeGreaterThanOrEqual(combineCard?.width ?? 0);
    await page.getByTestId('compare-combine-submit').click();
    await expect(page.getByTestId('compare-combine-working')).toBeVisible();
    await expect(page.getByTestId('compare-combine-working')).toContainText('Combined revision');
    await expect(page.getByTestId('compare-combine-working')).toContainText('Queued');
    // Both originals are chosen (defaults: visuals from A, script from B) and
    // the two originals are never changed.
    expect(requests.combine).toEqual([{ visuals: 'r3', script: 'r2b' }]);
    const optionsA = await page.getByTestId('compare-picker-a').locator('option').count();
    expect(optionsA).toBe(6);
    await expect(page.getByText('Both originals stay as they are.')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/compare-combine-working-1440x900.png` });
  });

  test('a combine failure is reported plainly; originals unchanged', async ({ page }) => {
    const requests = await openCompare(page, DESKTOP, undefined, { state: 'combine-fail' });
    await page.getByTestId('compare-combine-submit').click();
    await expect(page.getByTestId('compare-combine-error')).toBeVisible();
    await expect(page.getByTestId('compare-combine-error')).toContainText(
      "Couldn't start the combined revision. Both originals are unchanged.",
    );
    await expect(page.getByTestId('compare-combine-working')).toHaveCount(0);
    expect(requests.combine).toHaveLength(1);
    // Retry after the failure posts again.
    await page.getByTestId('compare-combine-error').getByRole('button').click();
    await expect.poll(() => requests.combine.length).toBe(2);
    await page.screenshot({ path: `${SCREENSHOTS}/compare-combine-error-1440x900.png` });
  });
});

test.describe('compare: states', () => {
  test('fewer than two ready revisions: say so and link to Review', async ({ page }) => {
    await openCompare(page, DESKTOP, undefined, { state: 'few' });
    await expect(page.getByTestId('compare-few')).toBeVisible();
    await expect(page.getByTestId('compare-few')).toContainText(
      'fewer than two finished revisions',
    );
    await expect(page.getByRole('link', { name: 'Open Review' })).toHaveAttribute(
      'href',
      '/projects/p1/review',
    );
    await page.screenshot({ path: `${SCREENSHOTS}/compare-few-1440x900.png` });
  });

  test('endpoint-down shows plain text and Retry', async ({ page }) => {
    await openCompare(page, DESKTOP, undefined, { state: 'down' });
    await expect(page.getByTestId('compare-down')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Retry' })).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/compare-down-1440x900.png` });
  });

  test('loading state while the project fetch is slow', async ({ page }) => {
    await openCompare(page, DESKTOP, undefined, { projectDelayMs: 1500 });
    await expect(page.getByTestId('compare-loading')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/compare-loading-1440x900.png` });
    await expect(page.getByTestId('compare')).toBeVisible({ timeout: 5000 });
  });
});

test.describe('compare: the feedback dock', () => {
  test('the mic is pinned to both revisions; the old note is gone', async ({ page }) => {
    await mockApiB(page, {});
    await page.goto('/projects/p1/compare');
    await page.getByTestId('compare-video-a').waitFor();
    await expect(page.getByTestId('compare-dock-mic')).toBeVisible();
    await expect(page.getByTestId('compare-dock-mic')).toHaveAttribute(
      'aria-label',
      'Start a review session',
    );
    await expect(page.getByTestId('compare-dock-chips')).toContainText('vs');
    // "Remarks are made in Review" is replaced by the real dock.
    await expect(page.getByText('Remarks are made in Review')).toHaveCount(0);
    await page.getByTestId('compare-dock-mic').click();
    // No fake-audio device in this project: the failure lands in the dock
    // in plain words.
    await expect(page.getByTestId('compare-dock-status')).toContainText(/microphone/i, {
      timeout: 15_000,
    });
  });

  test('a video without a poster shows its first frame, not a black box', async ({ page }) => {
    await page.addInitScript(() => {
      // Strip poster_url from every revision response so both videos load
      // without a poster; the screen must then show the first frame.
      const original = window.fetch;
      window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
        const response = await original(input, init);
        const url =
          typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
        if (!url.includes('/api/revisions/')) return response;
        try {
          const body = (await response.clone().json()) as Record<string, unknown>;
          if (typeof body.poster_url === 'string') {
            return new Response(JSON.stringify({ ...body, poster_url: '' }), {
              status: response.status,
              headers: { 'Content-Type': 'application/json' },
            });
          }
        } catch {
          // Not JSON: leave the response alone.
        }
        return response;
      };
    });
    await mockApiB(page, {});
    await page.goto('/projects/p1/compare');
    const frame = page.getByTestId('compare-first-frame').first();
    await expect(frame).toBeVisible({ timeout: 30_000 });
    const src = await frame.evaluate((element) => (element as HTMLImageElement).src);
    expect(src.startsWith('data:image/')).toBe(true);
  });
});
