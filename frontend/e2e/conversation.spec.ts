/**
 * Conversation screen e2e (handoff 01 "Whole conversation"): every message
 * and card, newest at the bottom, the beginning marker at the top above the
 * oldest message, the full page width (no empty right panel), opened scrolled
 * to the newest, the Home link (desktop aside and phone home) opens it,
 * voice notes play from the server, and the transcript block says in plain
 * words what is available. Mock data (fixtures).
 */

import { expect, type Page, test } from '@playwright/test';
import { data, mockApi } from './fixtures';

const SCREENSHOTS = 'out/screens';

/* One screenshot file per project and viewport size. */
async function shot(page: Page, name: string): Promise<void> {
  const size = page.viewportSize() ?? { width: 1440, height: 900 };
  await page.screenshot({ path: `${SCREENSHOTS}/${name}-${size.width}x${size.height}.png` });
}

async function openConversation(page: Page): Promise<void> {
  await mockApi(page, { state: 'ready' });
  await page.goto('/conversation');
  await page.evaluate(() => document.fonts.ready);
  await expect(page.getByTestId('conversation')).toBeVisible();
}

test.describe('conversation', () => {
  test('the Home link opens the whole conversation', async ({ page }) => {
    await mockApi(page, { state: 'ready' });
    await page.goto('/');
    const isPhone = (page.viewportSize()?.width ?? 1440) < 700;
    // Desktop: the Home aside carries the link; phone: the phone home does.
    const link = isPhone
      ? page.getByTestId('phone-whole-conversation')
      : page.getByRole('button', { name: 'Whole conversation' });
    await expect(link).toBeVisible();
    await link.click();
    await page.waitForURL('**/conversation');
    await expect(page.getByTestId('conversation')).toBeVisible();
  });

  test('all messages and cards, newest at the bottom', async ({ page }) => {
    await openConversation(page);
    const rows = page.getByTestId('conversation-message');
    // The fixture has three messages (two owner, one director).
    await expect(rows).toHaveCount(3);
    // Newest at the bottom: the last row is the newest fixture message.
    await expect(rows.last()).toContainText('Use FP8 for the KV numbers.');
    await expect(rows.first()).toContainText('why the cache never shrinks');
    // The director message carries its question card.
    await expect(rows.nth(1)).toContainText('Filed into two places');
    await expect(rows.nth(1).locator('[data-testid="card-question"], .card')).toHaveCount(1);
    // Spoken length and time on the owner bubble; the director's message
    // shows its time the same way (usage review).
    await expect(rows.first()).toContainText('12:41 spoken');
    await expect(rows.nth(1).locator('.conv__bubble-meta')).toContainText(
      /Director · \d{1,2}:\d{2}/,
    );
    // A running transcription shows inline with a percentage.
    await expect(rows.last()).toContainText('Still transcribing (62%)');
    await shot(page, 'conversation');
  });

  test('the beginning marker sits above the oldest message; the page is full width', async ({
    page,
  }) => {
    await openConversation(page);
    const beginning = page.getByTestId('conversation-beginning');
    await expect(beginning).toContainText('The beginning of the conversation.');
    // Above the oldest message (the first row in the scroller).
    const beginningBox = await beginning.boundingBox();
    const firstRowBox = await page.getByTestId('conversation-message').first().boundingBox();
    expect(beginningBox, 'marker has a box').not.toBeNull();
    expect(firstRowBox, 'first message has a box').not.toBeNull();
    expect(
      (beginningBox?.y ?? 0) < (firstRowBox?.y ?? 0),
      'the beginning is above the oldest message',
    ).toBe(true);
    // Full page width: the shell's empty right panel is hidden.
    await expect(page.getByTestId('shell-panel')).toBeHidden();
  });

  test('opens scrolled to the newest message', async ({ page }) => {
    await mockApi(page, { state: 'ready' });
    // Enough messages to overflow the scroller. The backend delivers each
    // page oldest-to-newest (the first page holds the newest messages).
    const many = Array.from({ length: 40 }, (_, index) => ({
      ...data.messages[0],
      id: `m-bulk-${index}`,
      text: `Bulk message ${index}`,
      created_at: `2026-12-16T18:${String(index).padStart(2, '0')}:00Z`,
    }));
    await page.route('**/api/messages**', (route) =>
      route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ messages: many, has_more: false }),
      }),
    );
    await page.goto('/conversation');
    await expect(page.getByTestId('conversation')).toBeVisible();
    await expect(page.getByTestId('conversation-message')).toHaveCount(40);
    // Oldest at the top, newest at the bottom.
    await expect(page.getByTestId('conversation-message').first()).toContainText('Bulk message 0');
    await expect(page.getByTestId('conversation-message').last()).toContainText('Bulk message 39');
    const atBottom = await page.locator('.conversation__scroll').evaluate((element) => {
      return element.scrollHeight - element.clientHeight - element.scrollTop <= 2;
    });
    expect(atBottom, 'the page opens at the newest message').toBe(true);
  });

  test('a voice note plays from the server; the transcript block is honest', async ({ page }) => {
    await openConversation(page);
    const first = page.getByTestId('conversation-message').first();
    const play = first.getByTestId('voice-note-play');
    await expect(play).toBeVisible();
    await play.click();
    await expect(first.getByTestId('voice-note-audio')).toBeVisible({ timeout: 15_000 });

    await first.getByTestId('transcript-toggle').click();
    const body = first.getByTestId('transcript-body');
    await expect(body).toContainText('why the cache never shrinks');
    // Raw and cleaned transcripts are separate records the server does not
    // expose yet: the block says so instead of inventing text.
    await expect(body).toContainText('Raw and cleaned transcripts are separate records');
  });

  test('with no messages it says so', async ({ page }) => {
    await mockApi(page, { state: 'empty' });
    await page.goto('/conversation');
    await expect(page.getByTestId('conversation-empty')).toBeVisible();
  });

  test('error state offers Try again without a second phone back link', async ({ page }) => {
    await mockApi(page, { state: 'down' });
    await page.goto('/conversation');
    const err = page.getByTestId('conversation-error');
    await expect(err).toBeVisible();
    await expect(err.getByRole('button', { name: 'Try again' })).toBeVisible();
    const back = err.getByRole('link', { name: 'Back to Home' });
    const isPhone = (page.viewportSize()?.width ?? 1440) < 700;
    if (isPhone) await expect(back).toHaveCount(0);
    else await expect(back).toHaveAttribute('href', '/');
  });

  test('project entry error state offers Try again and Back to Home', async ({ page }) => {
    await mockApi(page, { state: 'down' });
    await page.goto('/projects/p1');
    const err = page.getByTestId('project-entry-error');
    await expect(err).toBeVisible();
    await expect(err.getByRole('button', { name: 'Try again' })).toBeVisible();
    await expect(err.getByRole('link', { name: 'Back to Home' })).toHaveAttribute('href', '/');
  });

  test('phone: interactive controls are at least 44 px high', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await openConversation(page);
    for (const locator of [
      page.getByTestId('voice-note-play').first(),
      page.getByTestId('transcript-toggle').first(),
    ]) {
      const box = await locator.boundingBox();
      expect(box, 'control has a bounding box').not.toBeNull();
      expect(box?.height ?? 0).toBeGreaterThanOrEqual(43.5);
      expect(box?.width ?? 0).toBeGreaterThanOrEqual(43.5);
    }
  });
});
