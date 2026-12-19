/**
 * Home screen e2e (docs/contracts/app.md route fixtures): empty (first run),
 * ready, partial, failed and endpoint-down states at 1440x900, 1280x800 and
 * 390x844, with full-viewport screenshots into out/screens/.
 */

import { expect, type Page, test } from '@playwright/test';
import { data, type FixtureState, mockApi } from './fixtures';

const SCREENSHOTS = 'out/screens';

async function openHome(
  page: Page,
  state: FixtureState,
  viewport: { width: number; height: number },
): Promise<void> {
  await page.setViewportSize(viewport);
  await mockApi(page, { state });
  await page.goto('/');
  await page.evaluate(() => document.fonts.ready);
}

async function expectNoHorizontalScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, 'horizontal overflow').toBeLessThanOrEqual(1);
}

/** getBoundingClientRect of a locator, for the visual-review geometry checks. */
async function boxOf(page: Page, selector: string): Promise<DOMRect> {
  const rect = await page.locator(selector).evaluate((el) => {
    const box = el.getBoundingClientRect();
    return {
      x: box.x,
      y: box.y,
      width: box.width,
      height: box.height,
      top: box.top,
      bottom: box.bottom,
      left: box.left,
      right: box.right,
    };
  });
  return rect as DOMRect;
}

test.describe('home: first run (empty)', () => {
  test('shows the mic and one line; no invented projects', async ({ page }) => {
    await openHome(page, 'empty', { width: 1440, height: 900 });
    await expect(page.getByTestId('home-empty')).toBeVisible();
    await expect(page.getByText('Tell the director what you want to understand')).toBeVisible();
    // Usage review 4: on an empty Home the middle mic stays alone — the
    // aside used to stand a second, identical microphone beside it.
    await expect(page.getByLabel('New voice note')).toHaveCount(1);
    await expect(page.getByText('READY FOR YOU')).toHaveCount(0);
    // Truly empty fixture: no running count anywhere, no invented projects
    // (visual review 11 — the header is the only place the count would live).
    await expect(page.getByTestId('running-pill')).toHaveCount(0);
    await expect(page.getByText(/tasks running/)).toHaveCount(0);
    await expect(page.getByText('No active projects yet.')).toBeVisible();
    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/home-empty-1440x900.png` });
  });

  test('phone first run: the fixed mic is fully visible', async ({ page }) => {
    await openHome(page, 'empty', { width: 390, height: 844 });
    await expect(page.getByTestId('phone-home-empty')).toBeVisible();
    await expect(page.getByText('Tell the director what you want to understand')).toBeVisible();
    const mic = await boxOf(page, '[data-testid="phone-mic"] .mic');
    expect(mic.width).toBe(80);
    expect(mic.height).toBe(80);
    expect(Math.abs(mic.x - (390 - 80) / 2)).toBeLessThanOrEqual(1);
    expect(mic.top).toBeGreaterThanOrEqual(0);
    expect(mic.bottom).toBeLessThanOrEqual(844);
    await expect(page.getByText('Tap to talk')).toBeVisible();
    await expect(page.getByTestId('phone-running')).toHaveCount(0);
    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/home-empty-390x844.png` });
  });
});

test.describe('home: ready', () => {
  test('ready card, chips, question and idea cards, conversation, working now', async ({
    page,
  }) => {
    await openHome(page, 'ready', { width: 1440, height: 900 });

    // Ready card.
    await expect(page.getByText('READY FOR YOU')).toBeVisible();
    await expect(page.locator('.ready-card__title')).toHaveText('KV cache growth');
    // The sample-projects banner shows once, above the content (visual
    // review: it used to render twice on desktop Home).
    await expect(page.getByText('Sample projects are shown for preview.')).toHaveCount(1);
    const bannerBox = await boxOf(page, '.home__column .banner');
    const readyBox = await boxOf(page, '[data-testid="ready-card"]');
    expect(bannerBox.top).toBeLessThan(readyBox.top);
    await expect(page.getByText('Growing shelf · 0:06')).toBeVisible();
    await expect(page.getByRole('button', { name: /Watch latest/ })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Compare all' })).toBeVisible();

    // Question and idea cards (contract card kinds rendered by the app).
    const questions = page.getByTestId('home-questions');
    await expect(questions.getByTestId('card-question')).toBeVisible();
    await expect(questions.getByRole('button', { name: 'INT4 weight-only' })).toBeVisible();
    await expect(page.getByTestId('card-idea')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Draft the videos' })).toBeVisible();
    // Each question card is shown once, in the middle column; the
    // conversation carries a one-line reference instead (visual review 12).
    await expect(page.getByTestId('card-question')).toHaveCount(1);
    const reference = page.getByTestId('conv-card-ref');
    await expect(reference).toHaveCount(1);
    await expect(reference).toContainText('Question ·');

    // Right column: conversation and working now.
    await expect(page.getByTestId('home-aside')).toBeVisible();
    await expect(page.getByTestId('conv-owner').first()).toBeVisible();
    await expect(
      page.getByTestId('conv-director').first().locator('.conv__bubble-meta'),
    ).toContainText(/Director · \d{1,2}:\d{2}/);
    await expect(page.getByText('Still transcribing (62%)')).toBeVisible();
    await expect(page.getByText(/WORKING NOW · 2/)).toBeVisible();
    await expect(page.getByText('Render “Where memory goes”')).toBeVisible();
    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/home-ready-1440x900.png` });
  });

  test('1280x800 keeps the layout and the video-free home scrollable vertically only', async ({
    page,
  }) => {
    await openHome(page, 'ready', { width: 1280, height: 800 });
    await expect(page.getByTestId('ready-card')).toBeVisible();
    await expect(page.getByTestId('home-aside')).toBeVisible();
    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/home-ready-1280x800.png` });
  });

  test('phone hub: compact cards, fixed mic, header — all inside 844 px', async ({ page }) => {
    await openHome(page, 'ready', { width: 390, height: 844 });

    // Header: only STUDIO and "N running" (visual review 3).
    await expect(page.getByTestId('shell-header')).toBeVisible();
    await expect(page.getByTestId('shell-header').getByText('STUDIO')).toBeVisible();
    await expect(page.getByTestId('phone-running')).toHaveText('2 running');
    await expect(page.getByLabel('Breadcrumb')).toHaveCount(0);

    // Ready card and compact summaries.
    await expect(page.getByTestId('phone-ready')).toBeVisible();
    await expect(page.locator('.phone-ready__thumb img')).toBeVisible();
    await expect(page.getByTestId('phone-questions')).toContainText('1 question · not blocking');
    await expect(page.getByTestId('phone-questions')).toContainText('Quantization:');
    await expect(page.getByText('Idea from the director')).toHaveCount(1);
    await expect(page.getByTestId('phone-last-message')).toBeVisible();

    // Everything fits in 844 px without scrolling (visual review 2).
    for (const selector of [
      '[data-testid="phone-ready"]',
      '[data-testid="phone-questions"]',
      '[data-testid="phone-idea"]',
      '[data-testid="phone-last-message"]',
      '[data-testid="phone-mic"]',
    ]) {
      const rect = await boxOf(page, selector);
      expect(rect.top, `${selector} top`).toBeGreaterThanOrEqual(0);
      expect(rect.bottom, `${selector} bottom`).toBeLessThanOrEqual(844);
    }

    // The mic: 80x80, centred, fixed near the bottom, "Tap to talk" under it.
    const mic = await boxOf(page, '[data-testid="phone-mic"] .mic');
    expect(mic.width).toBe(80);
    expect(mic.height).toBe(80);
    expect(Math.abs(mic.x - (390 - 80) / 2)).toBeLessThanOrEqual(1);
    expect(mic.bottom).toBeLessThanOrEqual(844);
    const position = await page
      .locator('[data-testid="phone-mic"]')
      .evaluate((el) => getComputedStyle(el).position);
    expect(position).toBe('fixed');
    await expect(page.getByText('Tap to talk')).toBeVisible();

    // The mic stays fully visible when the content is scrolled to the bottom.
    await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
    const micAfterScroll = await boxOf(page, '[data-testid="phone-mic"] .mic');
    expect(micAfterScroll.top).toBeGreaterThanOrEqual(0);
    expect(micAfterScroll.bottom).toBeLessThanOrEqual(844);
    await page.evaluate(() => window.scrollTo(0, 0));

    // Tapping a compact card opens the full card with its buttons in a sheet.
    await page.getByTestId('phone-questions').click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole('button', { name: 'INT4 weight-only' })).toBeVisible();
    await expect(dialog.getByRole('button', { name: 'Answer by voice' })).toBeVisible();
    await page.getByRole('button', { name: 'Close', exact: true }).click();
    await expect(dialog).toHaveCount(0);
    await page.getByTestId('phone-idea').click();
    await expect(
      page.getByRole('dialog').getByRole('button', { name: 'Draft the videos' }),
    ).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.getByRole('dialog')).toHaveCount(0);

    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/home-ready-390x844.png` });

    // The mic opens /capture.
    await page.getByLabel('New voice note').click();
    await page.waitForURL('**/capture');
    await expect(page.getByTestId('capture-screen')).toBeVisible();
  });

  test('the phone question summary shows the whole question on two lines', async ({ page }) => {
    await openHome(page, 'ready', { width: 390, height: 844 });
    const line = page.locator('[data-testid="phone-questions"] .phone-card__line');
    /* Usage review 2026-12: the question was cut to one line with an
     * ellipsis. The design lets the 14px/1.45 question wrap; the line keeps
     * at most two lines so the hub still fits 844 px. One line at 14px ×
     * 1.45 is ≈ 20 px, two lines ≈ 41 px. */
    await expect(line).toContainText(
      'Quantization: For the example, INT4 weight-only or W8A8? They teach different things.',
    );
    const rect = await line.boundingBox();
    expect(rect?.height ?? 0).toBeGreaterThan(30);
    expect(rect?.height ?? 0).toBeLessThanOrEqual(2 * 14 * 1.45 + 2);
  });

  test('the conversation question reference shows the full question', async ({ page }) => {
    await openHome(page, 'ready', { width: 1440, height: 900 });
    const reference = page.getByTestId('conv-card-ref');
    await expect(reference).toContainText(
      'Question · For the example, INT4 weight-only or W8A8? They teach different things.',
    );
    /* The reference wraps instead of cutting the prompt with an ellipsis
     * (usage review 2026-12). */
    const whiteSpace = await reference.evaluate((el) => getComputedStyle(el).whiteSpace);
    expect(whiteSpace).not.toBe('nowrap');
  });
});

test.describe('home: N starts talking', () => {
  test('N opens capture and starts right away, without a second tap', async ({ page }) => {
    await openHome(page, 'ready', { width: 1440, height: 900 });
    await page.keyboard.press('n');
    await page.waitForURL('**/capture');
    const capture = page.getByTestId('capture-screen');
    await expect(capture).toBeVisible();
    /* The key press is the user gesture: the screen must not sit on the
       idle "Tap to talk" state waiting for another tap (home-truth item
       3). In the headless browser with no microphone the start attempt
       ends in the error state; with one it records. Either way it left
       idle without a tap. */
    await expect(capture).not.toHaveAttribute('data-state', 'idle');
    await page.screenshot({ path: `${SCREENSHOTS}/home-n-shortcut-1440x900.png` });
  });
});

test.describe('home: partial', () => {
  test('rendering candidate dashed with %, queued work, endpoint banner', async ({ page }) => {
    await openHome(page, 'partial', { width: 1440, height: 900 });
    await expect(page.getByText('Where memory goes · 68%')).toBeVisible();
    const dashed = page.locator('.chip--dashed', { hasText: 'Where memory goes' });
    await expect(dashed).toBeVisible();
    await expect(page.getByText('The model endpoint timed out twice.')).toBeVisible();
    // Usage review 2 + ui-walk item 11: the header count matches the rows
    // listed — three running or queued pieces, and the failed task below is
    // said as "need you" work instead of sitting silently under a 0 count.
    await expect(page.getByText(/WORKING NOW · 3 · 1 NEED YOU/)).toBeVisible();
    await expect(page.getByText('GPU busy')).toBeVisible();
    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/home-partial-1440x900.png` });
  });
});

test.describe('home: failed', () => {
  test('failed task shows the reason and Retry', async ({ page }) => {
    await openHome(page, 'failed', { width: 1440, height: 900 });
    await expect(
      page.getByText('Model endpoint timed out twice; partial notes kept.'),
    ).toBeVisible();
    const retry = page.getByRole('button', { name: 'Retry' }).first();
    await expect(retry).toBeVisible();
    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/home-failed-1440x900.png` });
  });
});

test.describe('home: endpoint down', () => {
  test('shows an error state with Retry, not mock data', async ({ page }) => {
    await openHome(page, 'down', { width: 1440, height: 900 });
    await expect(page.getByTestId('home-error')).toBeVisible();
    await expect(page.getByText("Can't reach the studio server. Nothing is lost")).toBeVisible();
    await expect(page.getByRole('button', { name: 'Retry' })).toBeVisible();
    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/home-down-1440x900.png` });
  });
});

/* ---------- Usage reviews 2–4: one activity source, honest waits,
   one mic on an empty Home. These failed before services/shell.py and the
   rebuilt home screens: the pill, the panel and the sidebar counted three
   different things, the middle sentence claimed work that was not running,
   and a second microphone stood beside the first. ---------- */

const SEVEN_MIN_AG = new Date(Date.now() - 7 * 60_000).toISOString();

const answeredNote = {
  id: 'm-obs',
  role: 'owner',
  project_id: null,
  text: 'I want to understand why the sky is blue.',
  capture_id: null,
  spoken_ms: 38_000,
  transcription: { state: 'done', progress: null },
  cards: [],
  created_at: SEVEN_MIN_AG,
};

function phaseActivity(label = 'Planning research tasks') {
  return [
    {
      kind: 'phase',
      id: 'a1',
      label,
      detail: '',
      state: 'researching',
      started_at: SEVEN_MIN_AG,
      project_id: data.PROJECT_ID,
      project_title: data.project.title,
      task_id: null,
      progress: null,
    },
  ];
}

/**
 * Open Home with explicit /api/shell and /api/home payloads registered after
 * mockApi (later routes win), so the activity list is exactly what the test
 * says the backend sent.
 */
async function openHomeWithActivity(
  page: Page,
  viewport: { width: number; height: number },
  options: {
    activity: unknown[];
    expectation?: string | null;
    runningTasks?: number;
  },
): Promise<void> {
  await page.setViewportSize(viewport);
  await mockApi(page, { state: 'empty' });
  const expectation = options.expectation ?? null;
  await page.route('**/api/shell', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        badge: 0,
        active_projects: [data.project],
        running_tasks: options.runningTasks ?? options.activity.length,
        activity: options.activity,
        expectation,
      }),
    });
  });
  await page.route('**/api/home', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ready: null,
        questions: [],
        ideas: [],
        messages: [answeredNote],
        tasks: [],
        banners: [],
        activity: options.activity,
        expectation,
      }),
    });
  });
  await page.goto('/');
  await page.evaluate(() => document.fonts.ready);
}

test.describe('home: working now comes from one place', () => {
  test('header pill, panel and sidebar agree while a run is active', async ({ page }) => {
    await openHomeWithActivity(
      page,
      { width: 1440, height: 900 },
      {
        activity: phaseActivity(),
      },
    );

    // The top bar counts the activity list.
    await expect(page.getByTestId('running-pill')).toHaveText(/1 running/);
    // The panel beside the middle column shows the same one piece of work,
    // in plain words, with the time since it began.
    await expect(page.getByText(/WORKING NOW · 1/)).toBeVisible();
    const row = page.getByTestId('working-row');
    await expect(row).toContainText('Planning research tasks');
    await expect(row).toContainText(data.project.title);
    await expect(row).toContainText(/7 min in/);
    // The sidebar shows the same plain words, not a raw state.
    await expect(page.locator('.side-project__state')).toContainText('Planning research tasks');
    // The middle sentence is honest: something IS running, and it says what.
    await expect(page.getByTestId('home-empty')).toContainText('The director is working');
    await expect(page.getByTestId('home-empty-activity')).toContainText('Planning research tasks');
    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/home-working-1440x900.png` });
  });

  test('nothing running: the middle says so and claims nothing else', async ({ page }) => {
    await openHomeWithActivity(page, { width: 1440, height: 900 }, { activity: [] });

    await expect(page.getByTestId('home-empty-idle')).toContainText(
      'Nothing is running right now.',
    );
    await expect(page.getByTestId('home-empty')).not.toContainText('The director is working');
    await expect(page.getByTestId('running-pill')).toHaveCount(0);
    await expect(page.getByText(/WORKING NOW · 0/)).toBeVisible();
    await expect(page.getByTestId('working-list')).toContainText('Nothing running.');
    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/home-working-idle-1440x900.png` });
  });

  test('the expectation is the stored-run sentence, or nothing at all', async ({ page }) => {
    const taskActivity = [
      {
        kind: 'task',
        id: 't1',
        label: 'Source sweep',
        detail: 'read 3 of 8 sources',
        state: 'running',
        started_at: SEVEN_MIN_AG,
        project_id: data.PROJECT_ID,
        project_title: data.project.title,
        task_id: 't1',
        progress: 0.4,
      },
    ];
    await openHomeWithActivity(
      page,
      { width: 1440, height: 900 },
      {
        activity: taskActivity,
        expectation: 'Research usually takes about 15 minutes.',
      },
    );
    await expect(page.getByTestId('home-expectation')).toContainText(
      'Research usually takes about 15 minutes.',
    );
    await page.screenshot({ path: `${SCREENSHOTS}/home-expectation-1440x900.png` });

    // No stored runs: no made-up number anywhere.
    const second = await page.context().newPage();
    await openHomeWithActivity(
      second,
      { width: 1440, height: 900 },
      {
        activity: taskActivity,
        expectation: null,
      },
    );
    await expect(second.getByTestId('home-expectation')).toHaveCount(0);
    await second.close();
  });
});
