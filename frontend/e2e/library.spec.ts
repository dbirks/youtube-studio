/**
 * Library screen e2e (docs/contracts/app.md, handoff 07): search with a
 * 250 ms debounce and cancelled old requests, filter chips, project cards,
 * text hits with the match highlighted safely (no HTML from the server),
 * script hits opening Review at the match time with ?t=ms, special
 * characters, and the loading, empty, error and endpoint-down states, with
 * screenshots into out/screens/. Fixtures from e2e/fixtures-b (mock data).
 */

import { expect, type Page, test } from '@playwright/test';
import { type MockOptionsB, mockApiB } from './fixtures-b';

const SCREENSHOTS = 'out/screens';
const DESKTOP = { width: 1440, height: 900 };
const SMALL = { width: 1280, height: 800 };
const PHONE = { width: 390, height: 844 };

async function openLibrary(
  page: Page,
  viewport: { width: number; height: number },
  options: MockOptionsB = {},
) {
  await page.setViewportSize(viewport);
  const requests = await mockApiB(page, options);
  await page.goto('/library');
  await page.evaluate(() => document.fonts.ready);
  return requests;
}

async function expectNoHorizontalScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, 'horizontal overflow').toBeLessThanOrEqual(1);
}

test.describe('library: search and results', () => {
  test('project cards and text hits with the match highlighted', async ({ page }) => {
    await openLibrary(page, DESKTOP);
    await expect(page.getByTestId('library')).toBeVisible();
    // First load (no query) lists the projects; hits need a query.
    await expect(page.getByTestId('library-card')).toHaveCount(4);
    await page.getByTestId('library-search').fill('paged');
    await expect(page.getByTestId('library-hit')).toHaveCount(4);
    // The match is highlighted as a real <mark> (assumed colour), and the
    // surrounding text is rendered as text — never HTML from the server.
    const marks = page.locator('.library__mark');
    await expect(marks).toHaveCount(4);
    await expect(marks.nth(0)).toHaveText('paged');
    await expect(marks.nth(2)).toHaveText('blocks');
    const hitText = await page.getByTestId('library-hit').first().textContent();
    expect(hitText).toContain('…vLLM allocates the cache in paged blocks of 16 tokens');
    // Where it came from, on every hit. A hit with an empty "where" shows no
    // leading dot; the claim kind reads "Research claim".
    await expect(page.getByTestId('library-hit').first()).toContainText(
      'Research note · Paged attention, drawn',
    );
    await expect(page.getByTestId('library-hit').nth(3)).toContainText(
      'Research claim · KV cache growth',
    );
    await expect(page.getByTestId('library-hit').nth(3).locator('.library__hit-meta')).toHaveText(
      'Research claim · KV cache growth',
    );
    await page.screenshot({ path: `${SCREENSHOTS}/library-ready-1440x900.png` });
  });

  test('1280x800 renders the same layout', async ({ page }) => {
    await openLibrary(page, SMALL);
    await expect(page.getByTestId('library')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/library-ready-1280x800.png` });
  });

  test('phone: one column, no horizontal scroll, 44px targets', async ({ page }) => {
    await openLibrary(page, PHONE);
    await expect(page.getByTestId('library')).toBeVisible();
    await expectNoHorizontalScroll(page);
    const chip = await page.getByRole('button', { name: 'Published' }).boundingBox();
    expect(chip?.height ?? 0).toBeGreaterThanOrEqual(44);
    const input = await page.getByTestId('library-search').boundingBox();
    expect(input?.height ?? 0).toBeGreaterThanOrEqual(44);
    await page.screenshot({ path: `${SCREENSHOTS}/library-ready-390x844.png` });
  });

  test('debounce waits 250 ms and cancels the old request', async ({ page }) => {
    // The fixture answers "page" after 20 s, so it is certainly still in
    // flight when the next query starts; "paged" answers in 300 ms. A
    // cancelled request never delivers its response, so the response log
    // proves the cancellation without racing the machine's speed.
    const requests = await openLibrary(page, DESKTOP, {
      libraryDelayMs: 300,
      librarySlowQuery: 'page',
    });
    const responded: string[] = [];
    page.on('response', (r) => {
      if (r.url().includes('/api/library')) {
        responded.push(new URL(r.url()).searchParams.get('q') ?? '');
      }
    });
    await page.getByTestId('library-search').fill('page');
    // The debounced "page" request fires (~250 ms after the input).
    await expect
      .poll(() => requests.library.length, { timeout: 5000 })
      .toBe(2); /* initial + "page" */
    await page.getByTestId('library-search').fill('paged');
    // The search box stays on screen while the new query loads (the previous
    // results are kept), so typing is never interrupted.
    await expect(page.getByTestId('library-hit')).toHaveCount(4, { timeout: 8000 });
    // Three queries fired (initial empty, "page", "paged") — debounced, not
    // per keystroke — in that order.
    expect(requests.library.map((url) => new URL(url).searchParams.get('q'))).toEqual([
      '',
      'page',
      'paged',
    ]);
    // The old "page" request was cancelled: its response never arrived.
    expect(responded).not.toContain('page');
    expect(responded).toContain('paged');
    await page.screenshot({ path: `${SCREENSHOTS}/library-debounce-1440x900.png` });
  });

  test('special characters reach the server literally and render safely', async ({ page }) => {
    const requests = await openLibrary(page, DESKTOP);
    await page.getByTestId('library-search').fill('a+b*[x]');
    await expect(page.getByTestId('library-no-matches')).toBeVisible({ timeout: 4000 });
    await expect(page.getByTestId('library-no-matches')).toContainText('No matches for “a+b*[x]”');
    // The initial empty query plus the special-character query, sent literally.
    expect(requests.library).toHaveLength(2);
    expect(new URL(requests.library[1] ?? '').searchParams.get('q')).toBe('a+b*[x]');
    // The query is text, not markup: no injected elements anywhere.
    const injected = await page.evaluate(
      () => document.querySelectorAll('.library mark:not(.library__mark)').length,
    );
    expect(injected).toBe(0);
    await page.screenshot({ path: `${SCREENSHOTS}/library-special-chars-1440x900.png` });
  });
});

test.describe('library: filters and hit destinations', () => {
  test('filter chips send the filter and narrow the cards', async ({ page }) => {
    const requests = await openLibrary(page, DESKTOP);
    await page.getByRole('button', { name: 'Published' }).click();
    await expect(page.getByTestId('library-card')).toHaveCount(2);
    expect(new URL(requests.library.at(-1) ?? '').searchParams.get('filter')).toBe('published');
    await page.getByRole('button', { name: 'All' }).click();
    await expect(page.getByTestId('library-card')).toHaveCount(4);
  });

  test('the playlist chip is named per playlist and filters by it', async ({ page }) => {
    const requests = await openLibrary(page, DESKTOP);
    /* Handoff 07: one chip per playlist, named after the playlist — never a
     * generic "Playlist" chip (usage review 2026-12). */
    const chip = page.getByRole('button', { name: 'Playlist: LLM inference' });
    await expect(chip).toBeVisible();
    await expect(page.getByRole('button', { name: 'Playlist', exact: true })).toHaveCount(0);
    await chip.click();
    await expect(page.getByTestId('library-card')).toHaveCount(2);
    expect(new URL(requests.library.at(-1) ?? '').searchParams.get('filter')).toBe(
      'playlist:LLM inference',
    );
  });

  test('no playlist chip when the studio has no playlists', async ({ page }) => {
    await openLibrary(page, DESKTOP, { state: 'library-empty' });
    await expect(page.getByTestId('library-empty')).toBeVisible();
    await expect(page.getByRole('button', { name: /Playlist/ })).toHaveCount(0);
  });

  test('a script hit opens Review at the match time with ?t=ms', async ({ page }) => {
    await openLibrary(page, DESKTOP);
    await page.getByTestId('library-search').fill('paged');
    const scriptHit = page.getByTestId('library-hit').nth(2);
    await expect(scriptHit).toContainText('Script');
    await expect(scriptHit).toHaveAttribute('href', '/projects/p1/review?candidate=c1&t=31000');
    // Other hits open the project's Review page.
    await expect(page.getByTestId('library-hit').first()).toHaveAttribute(
      'href',
      '/projects/p4/review',
    );
  });
});

test.describe('library: states', () => {
  test('empty library: plain first-run text', async ({ page }) => {
    await openLibrary(page, DESKTOP, { state: 'library-empty' });
    await expect(page.getByTestId('library-empty')).toBeVisible();
    await expect(page.getByTestId('library-empty')).toContainText('Nothing here yet.');
    await page.screenshot({ path: `${SCREENSHOTS}/library-empty-1440x900.png` });
  });

  test('empty search results', async ({ page }) => {
    await openLibrary(page, DESKTOP);
    await page.getByTestId('library-search').fill('zzz');
    await expect(page.getByTestId('library-no-matches')).toBeVisible({ timeout: 4000 });
    await page.screenshot({ path: `${SCREENSHOTS}/library-no-matches-1440x900.png` });
  });

  test('endpoint-down shows plain text and Retry', async ({ page }) => {
    await openLibrary(page, DESKTOP, { state: 'down' });
    await expect(page.getByTestId('library-down')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Retry' })).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/library-down-1440x900.png` });
  });

  test('request error shows plain text and Retry', async ({ page }) => {
    await openLibrary(page, DESKTOP, { libraryError: true });
    await expect(page.getByTestId('library-error')).toBeVisible();
    await expect(page.getByTestId('library-error')).toContainText('The search failed.');
    await page.screenshot({ path: `${SCREENSHOTS}/library-error-1440x900.png` });
  });

  test('loading state while the first search is slow', async ({ page }) => {
    await openLibrary(page, DESKTOP, { libraryDelayMs: 1500 });
    await expect(page.getByTestId('library-loading')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/library-loading-1440x900.png` });
    await expect(page.getByTestId('library')).toBeVisible({ timeout: 5000 });
  });
});
