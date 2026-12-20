/**
 * Settings screen e2e (docs/contracts/app.md, handoff 08/09, ADR 0010):
 * the menu, each section — Voices auditions the server's voice list with
 * sample play/stop/loading/error and make-default (GET /api/voices,
 * GET /api/voices/sample, POST /api/voices/default) — secrets shown only as
 * Configured / Not configured with the environment variable to set (never an
 * input), and guidance proposals with kind, reason, a readable +/- diff,
 * evidence links and the four owner actions, plus older versions.
 * Screenshots into out/screens/. Fixtures from e2e/fixtures-c (mock data).
 */

import { expect, type Page, test } from '@playwright/test';
import { type MockOptionsC, mockApiC } from './fixtures-c';

const SCREENSHOTS = 'out/screens';
const DESKTOP = { width: 1440, height: 900 };
const PHONE = { width: 390, height: 844 };

async function openSettings(
  page: Page,
  viewport: { width: number; height: number },
  section = 'voices',
  options: MockOptionsC = {},
) {
  await page.setViewportSize(viewport);
  const requests = await mockApiC(page, options);
  await page.goto(`/settings/${section}`);
  await page.evaluate(() => document.fonts.ready);
  return requests;
}

async function expectNoHorizontalScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, 'horizontal overflow').toBeLessThanOrEqual(1);
}

test.describe('settings: menu and sections', () => {
  test('the menu lists the six sections from the design', async ({ page }) => {
    await openSettings(page, DESKTOP);
    const menu = page.getByTestId('settings-menu');
    await expect(menu).toBeVisible();
    for (const label of [
      'Voices',
      'Models and endpoints',
      'Guidance',
      'Proactive work',
      'Limits and queues',
      'YouTube channel',
    ]) {
      await expect(menu).toContainText(label);
    }
    await page.screenshot({ path: `${SCREENSHOTS}/settings-voices-desktop.png`, fullPage: true });
  });

  test('voices: the server list, default marked, one sample plays at a time', async ({ page }) => {
    await openSettings(page, DESKTOP);
    // The list comes from GET /api/voices: the models the inference server
    // really offers, with the stored default marked (docs/contracts/app.md).
    await expect(page.getByTestId('settings-voices-default')).toContainText('af_heart');
    await expect(page.getByTestId('settings-voices-default')).toContainText('kokoro-82m');
    await expect(page.getByTestId('settings-voices-list')).toContainText('Kokoro 82M');
    await expect(page.getByTestId('settings-voices-list')).toContainText('Phonon 31M');
    await expect(
      page.getByTestId('settings-voice-default-badge-kokoro-82m-af-heart'),
    ).toBeVisible();

    // Play a sample: loading, then playing. One shared element: starting
    // another voice stops the first.
    const bella = page.getByTestId('settings-voice-play-kokoro-82m-af-bella');
    await bella.click();
    // "loading" can last less than one poll (seen in a gate): accept it or "playing", then wait for playing.
    await expect(bella).toHaveAttribute('data-state', /^(loading|playing)$/);
    await expect(bella).toHaveAttribute('data-state', 'playing');
    const heart = page.getByTestId('settings-voice-play-kokoro-82m-af-heart');
    await heart.click();
    await expect(heart).toHaveAttribute('data-state', 'playing');
    await expect(bella).toHaveAttribute('data-state', 'idle');
    await expect(
      page.locator('[data-testid^="settings-voice-play-"][data-state="playing"]'),
    ).toHaveCount(1);

    // The same button stops it.
    await heart.click();
    await expect(heart).toHaveAttribute('data-state', 'idle');
    await expect(
      page.locator('[data-testid^="settings-voice-play-"][data-state="playing"]'),
    ).toHaveCount(0);
    // The old audition names are gone: nothing pretends beyond the server list.
    const body = (await page.textContent('body')) ?? '';
    expect(body).not.toContain('Calm technical');
    await page.screenshot({ path: `${SCREENSHOTS}/settings-voices-desktop.png`, fullPage: true });
  });

  test('voices: a failed sample shows an error and can retry', async ({ page }) => {
    await openSettings(page, DESKTOP, 'voices', { voicesSampleError: true });
    const play = page.getByTestId('settings-voice-play-kokoro-82m-af-bella');
    await play.click();
    const row = page.getByTestId('settings-voice-row-kokoro-82m-af-bella');
    await expect(row).toHaveAttribute('data-state', 'error');
    await expect(row).toContainText('could not be played');
    // Retrying is the same button; the server still fails, so the error stays.
    await play.click();
    await expect(row).toHaveAttribute('data-state', 'error');
    await page.screenshot({
      path: `${SCREENSHOTS}/settings-voices-sample-error.png`,
      fullPage: true,
    });
  });

  test('voices: make default moves the marked voice through the setting', async ({ page }) => {
    const requests = await openSettings(page, DESKTOP);
    await page.getByTestId('settings-voice-make-default-phonon-31m-easton').click();
    expect(requests.voiceDefault).toEqual([{ model: 'phonon-31m', voice: 'Easton' }]);
    await expect(page.getByTestId('settings-voice-default-badge-phonon-31m-easton')).toBeVisible();
    await expect(page.getByTestId('settings-voice-default-badge-kokoro-82m-af-heart')).toHaveCount(
      0,
    );
    await expect(page.getByTestId('settings-voices-default')).toContainText('Easton');
    await expect(page.getByTestId('settings-voices-default')).toContainText('phonon-31m');
  });

  test('voices: an unreachable inference server is a clear error state', async ({ page }) => {
    await openSettings(page, DESKTOP, 'voices', { voicesState: 'down' });
    await expect(page.getByTestId('settings-voices-down')).toBeVisible();
    await expect(page.getByTestId('settings-voices-down')).toContainText('could not be reached');
    await expect(page.getByTestId('settings-voices-retry')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/settings-voices-down.png`, fullPage: true });
  });

  test('phone: the voices list is usable at 390 px', async ({ page }) => {
    await openSettings(page, PHONE);
    await expect(page.getByTestId('settings-voices-list')).toBeVisible();
    await expectNoHorizontalScroll(page);
    const play = page.getByTestId('settings-voice-play-kokoro-82m-af-heart');
    await expect(play).toBeVisible();
    const box = await play.boundingBox();
    expect(box?.height ?? 0).toBeGreaterThanOrEqual(44);
    await page.screenshot({ path: `${SCREENSHOTS}/settings-voices-phone.png`, fullPage: true });
  });

  test('models: secrets are status only, with the env var to set', async ({ page }) => {
    await openSettings(page, DESKTOP, 'models');
    await expect(page.getByTestId('settings-secret-inference_api_key')).toContainText('Configured');
    await expect(page.getByTestId('settings-secret-inference_api_key')).toContainText(
      'never shown here',
    );
    const inputs = await page
      .getByTestId('settings-secret-inference_api_key')
      .locator('input, textarea, select');
    await expect(inputs).toHaveCount(0);
    await page.screenshot({ path: `${SCREENSHOTS}/settings-models-desktop.png`, fullPage: true });
  });

  test('channel: not-configured secret names the environment variable', async ({ page }) => {
    await openSettings(page, DESKTOP, 'channel');
    const secret = page.getByTestId('settings-secret-youtube_oauth_token');
    await expect(secret).toContainText('Not configured');
    await expect(secret).toContainText('STUDIO_YOUTUBE_OAUTH_TOKEN');
    await expect(secret.locator('input, textarea')).toHaveCount(0);
    await page.screenshot({ path: `${SCREENSHOTS}/settings-channel-desktop.png`, fullPage: true });
  });

  test('phone: a section page has no menu and does not repeat the title', async ({ page }) => {
    await openSettings(page, PHONE, 'guidance');
    // Round 5 (screen 24/25): the menu is desktop-only. The phone landing is
    // the grouped index; each section is its own page whose header back goes
    // to the index (rule 1: the body does not repeat the title).
    await expect(page.getByTestId('settings-menu')).toHaveCount(0);
    await expect(page.getByTestId('shell-header')).toContainText('Guidance');
    await expect(page.locator('.settings__section-head h2')).toHaveCount(0);
    await expectNoHorizontalScroll(page);
    await page.screenshot({
      path: `${SCREENSHOTS}/settings-guidance-phone.png`,
      fullPage: true,
    });
  });

  test('endpoint-down and error states per section', async ({ page }) => {
    await openSettings(page, DESKTOP, 'models', { settingsState: 'error' });
    await expect(page.getByTestId('settings-models-error')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/settings-models-error.png` });
  });
});

test.describe('settings: guidance', () => {
  test('current version, proposals with kind, reason, diff and evidence', async ({ page }) => {
    await openSettings(page, DESKTOP, 'guidance');
    await expect(page.getByTestId('guidance-current')).toContainText(
      'teaching and visual guide v7 · accepted Dec 10, 2026',
    );
    const proposal = page.getByTestId('guidance-proposal-prop1');
    await expect(proposal).toContainText('Teaching guide');
    await expect(proposal).toContainText('would become v8');
    await expect(proposal).toContainText('You said “too fast” 4 times in 3 projects');
    // Readable diff: +/- signs carry the meaning, not colour alone.
    const diff = proposal.getByTestId('guidance-diff');
    await expect(diff.locator('.settings__diff-line--add')).toContainText(
      'Give a new concept at least 6 s on screen',
    );
    await expect(diff.locator('.settings__diff-line--add .settings__diff-sign')).toHaveText('+');
    await expect(diff).toContainText('Pacing: calm but not sluggish.');
    // Evidence links to the revision and time.
    await expect(proposal.locator('a.settings__evidence-chip').first()).toHaveAttribute(
      'href',
      '/projects/p1/review?revision=r2&t=14000',
    );
    await page.screenshot({ path: `${SCREENSHOTS}/settings-guidance-desktop.png`, fullPage: true });
  });

  test('Accept resolves the proposal and it moves to earlier decisions', async ({ page }) => {
    const requests = await openSettings(page, DESKTOP, 'guidance');
    await page.getByTestId('guidance-accept-prop2').click();
    await expect.poll(() => requests.guidance.length).toBe(1);
    expect(requests.guidance[0]).toEqual({ id: 'prop2', action: 'accept' });
    await expect(page.getByTestId('guidance-proposal-prop2')).toHaveCount(0);
    await expect(page.getByTestId('settings-guidance')).toContainText('Accepted');
  });

  test('Reject and Only for this project act on their proposals', async ({ page }) => {
    const requests = await openSettings(page, DESKTOP, 'guidance');
    await page.getByTestId('guidance-reject-prop1').click();
    await page.getByTestId('guidance-project-only-prop2').click();
    await expect
      .poll(() => requests.guidance.map((entry) => `${entry.id}:${entry.action}`))
      .toEqual(['prop1:reject', 'prop2:project_only']);
  });

  test('Edit first edits the diff, then accepts', async ({ page }) => {
    const requests = await openSettings(page, DESKTOP, 'guidance');
    await page.getByTestId('guidance-edit-prop1').click();
    const editor = page.getByTestId('guidance-edit-diff');
    await editor.fill('+ Give a new concept at least 8 s on screen.');
    await page.getByTestId('guidance-edit-accept').click();
    await expect.poll(() => requests.guidance.length).toBe(1);
    expect(requests.guidance[0]).toEqual({ id: 'prop1', action: 'edit' });
  });

  test('older versions stay listed and expandable', async ({ page }) => {
    await openSettings(page, DESKTOP, 'guidance');
    await expect(page.getByTestId('settings-guidance')).toContainText('Older versions');
    const version = page.getByTestId('guidance-version-6');
    await expect(version).toContainText('v6');
    await version.locator('summary').click();
    await expect(version).toContainText('Two ideas per scene is fine.');
  });

  test('guidance endpoint-down state', async ({ page }) => {
    await openSettings(page, DESKTOP, 'guidance', { guidanceState: 'down' });
    await expect(page.getByTestId('guidance-down')).toBeVisible();
  });
});
