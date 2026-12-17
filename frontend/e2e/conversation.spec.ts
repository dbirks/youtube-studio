/**
 * Conversation screen e2e (handoff 01 "Whole conversation"): every message
 * and card, newest at the bottom, the Home link opens it, voice notes play
 * from the server, the transcription state shows inline, and the transcript
 * block says in plain words what is available. Mock data (fixtures).
 */

import { expect, type Page, test } from '@playwright/test';
import { mockApi } from './fixtures';

const SCREENSHOTS = 'out/screens';

async function openConversation(page: Page): Promise<void> {
  await mockApi(page, { state: 'ready' });
  await page.goto('/conversation');
  await page.evaluate(() => document.fonts.ready);
  await expect(page.getByTestId('conversation')).toBeVisible();
}

test.describe('conversation', () => {
  test('the Home link opens the whole conversation', async ({ page }, testInfo) => {
    // The desktop Home aside carries the link; the phone home shows the
    // director's last message instead (home screen, another slice).
    testInfo.skip(
      testInfo.project.name !== 'desktop',
      'the phone home does not carry the Whole conversation link yet',
    );
    await mockApi(page, { state: 'ready' });
    await page.goto('/');
    const link = page.getByRole('button', { name: 'Whole conversation' });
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
    // Spoken length and time on the owner bubble.
    await expect(rows.first()).toContainText('12:41 spoken');
    // A running transcription shows inline with a percentage.
    await expect(rows.last()).toContainText('Still transcribing (62%)');
    await page.screenshot({ path: `${SCREENSHOTS}/conversation-1440x900.png` });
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
});
