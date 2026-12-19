/**
 * Research-page usage review (the pages David sees while the studio
 * researches): task findings read as one plain sentence with the whole
 * finding behind "Show all"; the owner's whole note, folded; "STILL OPEN"
 * holds only real questions and the assumptions live under "WHAT I ASSUME
 * FOR NOW"; the wide screen puts the claims and sources beside the story;
 * /projects/<id> with no page opens the page that fits the state.
 *
 * SAMPLE data throughout — the Markdown findings are shaped like the wall
 * the owner reported, not a real research result. Screenshots go to
 * out/screens (full viewport, both sizes).
 */

import { expect, type Page, test } from '@playwright/test';

const SHOTS = 'out/screens';
const PROJECT_ID = 'p1';
const PROJECT = 'Qwen3 quant explainer';
const NOW = '2026-12-17T09:00:00.000Z';
const DESKTOP = { width: 1440, height: 900 };
const PHONE = { width: 390, height: 844 };

/* SAMPLE finding: the wall of raw Markdown the owner reported. */
const SAMPLE_SUMMARY = [
  '## Final summary',
  '',
  '### Dated release inventory',
  '',
  '**Newest official release: Qwen3-30B-A3B-Instruct-2507 (July 2025).** It is the current instruct flagship of the Qwen3 line, and the inventory below lists every release the official repos show.',
  '',
  '### HF community quants',
  '',
  'HF community quants: unsloth, AtomicChat, Bartowski, and mradermacher.',
  '',
  '- 4-bit quants fit a 24 GB card.',
  '- 8-bit quants need 48 GB.',
  '',
  'The Qwen technical report does not describe the lookup layout, so that side stays assumed.',
].join('\n');

/* SAMPLE owner note: the whole transcript, not its first line. Long enough
   to fold after about five lines in the reading column. */
const SAMPLE_NOTE =
  "I'd like a short video that makes it click for me. What is actually in the " +
  'lookup table? Do DeepSeek and Qwen do it the same way? Where does the lookup ' +
  'happen inside each model? And how big is the table in practice — does it fit ' +
  'on one GPU? Keep it under two minutes. Show the memory numbers side by side ' +
  'so the trade-off is obvious, and end on what the viewer should be able to ' +
  'predict next time they meet a quant.';

function researchFixture(opts: { withOpenPoints: boolean }): unknown {
  return {
    note: { text: SAMPLE_NOTE, at: '2026-12-17T08:35:06.087Z' },
    answer: 'Filed: a research run on the Qwen3 quants is started.',
    mental_object: {
      summary: 'A quant is a smaller copy of the weights that trades precision for memory.',
      picture: 'One weight strip shrinks into a packed shelf of bytes per row.',
      mechanism: 'Group the weights, pick bits per group, pack rows.',
      maps_to: ['weight group -> shelf of packed bytes'],
      breaks_at: ['Outlier rows lose more than the average row.'],
      viewer_can_predict: ['4-bit halves the memory again after 8-bit.'],
    },
    claims: [
      {
        id: 'c1',
        text: 'Qwen3-30B-A3B-Instruct-2507 is the newest official release.',
        status: 'sourced',
        quote: 'Qwen3-30B-A3B-Instruct-2507',
        quote_verified: true,
        locator: 'release list',
        source: {
          id: 's1',
          title: 'QwenLM/Qwen3',
          url: 'https://github.com/QwenLM/Qwen3',
          retrieved_at: NOW,
        },
        calculation: null,
      },
      {
        id: 'c2',
        text: 'The Qwen side uses the same lookup layout.',
        status: 'assumed',
        quote: null,
        quote_verified: false,
        locator: null,
        source: null,
        calculation: null,
      },
    ],
    sources: [
      {
        id: 's1',
        title: 'QwenLM/Qwen3',
        url: 'https://github.com/QwenLM/Qwen3',
        retrieved_at: NOW,
      },
      {
        id: 's2',
        title: 'unsloth team quants',
        url: 'https://huggingface.co/unsloth',
        retrieved_at: NOW,
      },
    ],
    treatments: [
      {
        title: 'A weight strip shrinks onto a shelf',
        mental_model: 'Quantisation as packing.',
        what_moves_and_why: 'The shelf narrows because the bits per weight drop.',
        spatial_representation: 'One strip packing into rows.',
        where_it_breaks: 'Outlier rows.',
        viewer_can_predict: 'Memory drops with the bit width.',
      },
    ],
    tasks: [
      {
        id: 't1',
        title: 'Inventory the official releases',
        goal: 'Find the newest official release.',
        state: 'done',
        progress: 1,
        result: 'done',
        reason: null,
        summary: SAMPLE_SUMMARY,
        started_at: NOW,
        finished_at: NOW,
      },
      {
        id: 't2',
        title: 'Check the Qwen config',
        goal: 'Read the Qwen config for the lookup layout.',
        state: 'failed',
        progress: 0.4,
        result: 'partial',
        reason: 'The search timed out before the release inventory was checked.',
        summary: 'The Qwen config spec was found. It names 48 experts with 8 active.',
        started_at: NOW,
        finished_at: NOW,
      },
      {
        id: 't3',
        title: 'Verify the claim about the report',
        goal: 'Check the technical report for the layout.',
        state: 'failed',
        progress: 0,
        result: 'failed',
        reason: 'The page behind the claim no longer exists.',
        summary: null,
        started_at: NOW,
        finished_at: NOW,
      },
      {
        id: 't4',
        title: 'Compare the community quants',
        goal: 'Compare unsloth and AtomicChat builds.',
        state: 'running',
        progress: 0.3,
        result: 'running',
        reason: null,
        summary: null,
        started_at: NOW,
        finished_at: null,
      },
    ],
    open_points: opts.withOpenPoints
      ? [
          {
            prompt: 'Which quant should the video use as the example?',
            choices: [
              { id: 'unsloth', label: 'The unsloth 4-bit build' },
              { id: 'official', label: 'The official release' },
            ],
            assumption: 'Start with the unsloth 4-bit build.',
          },
        ]
      : [],
    assumptions: opts.withOpenPoints
      ? [
          'Start with the lookup-table mechanism DeepSeek shows.',
          'Treat the Qwen side as assumed until its config is found.',
        ]
      : [],
  };
}

function projectFixture(state: string, suggestedRevisionId: string | null): unknown {
  return {
    project: {
      id: PROJECT_ID,
      slug: 'qwen3-quant-explainer',
      title: PROJECT,
      goal: 'Make the quant trade-off click.',
      state,
      status_line: state === 'ready' ? 'One candidate ready' : 'Researching: reading the repos',
      needs_you: false,
      updated_at: NOW,
      suggested_revision_id: suggestedRevisionId,
      suggestion: null,
    },
    candidates: [],
    tasks: [],
    cards: [],
    messages: [],
    research: [],
  };
}

async function mockApi(page: Page, opts: { withOpenPoints?: boolean } = {}): Promise<void> {
  const withOpenPoints = opts.withOpenPoints ?? true;
  /* Guard registered FIRST: Playwright checks the most recently registered
     route first, so every handler below answers its route and anything
     else fails the test loudly instead of reaching a backend that is not
     running (GitHub CI: ECONNREFUSED 127.0.0.1:8000 via the preview
     proxy). */
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    throw new Error(
      `UNMOCKED API route in research-human.spec.ts: no handler for ` +
        `${route.request().method()} ${path}.`,
    );
  });
  await page.route('**/api/shell', (route) =>
    route.fulfill({
      status: 200,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        badge: 0,
        active_projects: [],
        running_tasks: 0,
        activity: [],
      }),
    }),
  );
  await page.route('**/api/messages**', (route) =>
    route.fulfill({
      status: 200,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ messages: [], has_more: false }),
    }),
  );
  /* The shell opens one EventSource against /api/events?after=seq; the
     fixture answers it with a valid but immediately finished stream (the
     same the shared fixture serves), so the page never reaches the
     preview proxy's :8000 backend. */
  await page.route('**/api/events**', (route) =>
    route.fulfill({
      status: 200,
      headers: { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' },
      body: ': ok\n\n',
    }),
  );
  await page.route(`**/api/projects/${PROJECT_ID}/research`, (route) =>
    route.fulfill({
      status: 200,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(researchFixture({ withOpenPoints })),
    }),
  );
  await page.route(`**/api/projects/${PROJECT_ID}`, (route) =>
    route.fulfill({
      status: 200,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(projectFixture('researching', null)),
    }),
  );
  await page.route('**/api/captures**', (route) =>
    route.fulfill({
      status: 201,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: 'cap-1', client_id: 'c', kind: 'note', state: 'recording' }),
    }),
  );
}

async function openResearch(
  page: Page,
  viewport: { width: number; height: number },
): Promise<void> {
  await page.setViewportSize(viewport);
  await mockApi(page);
  await page.goto(`/projects/${PROJECT_ID}/research`);
  await page.evaluate(() => document.fonts.ready);
  await expect(page.getByTestId('research')).toBeVisible();
}

async function expectNoHorizontalScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, 'horizontal overflow').toBeLessThanOrEqual(1);
}

test.describe('research: what each task found reads at a glance', () => {
  test('desktop: one plain sentence, the whole finding on Show all', async ({ page }) => {
    await openResearch(page, DESKTOP);

    // The first task: the first real sentence, plain, no Markdown signs.
    const first = page.getByTestId('research-task').first();
    await expect(first.getByTestId('task-preview')).toHaveText(
      'Newest official release: Qwen3-30B-A3B-Instruct-2507 (July 2025).',
    );
    await expect(page.getByTestId('research-tasks')).not.toContainText('## Final summary');

    // "Show all" renders the whole finding: headings, bold, lists.
    await first.getByTestId('task-show-all').click();
    const full = first.getByTestId('task-full');
    await expect(full).toBeVisible();
    await expect(full.locator('h4').first()).toHaveText('Final summary');
    await expect(full.locator('strong').first()).toContainText('Newest official release');
    await expect(full.locator('ul li')).toHaveCount(2);
    await expect(full).not.toContainText('##');
    await page.screenshot({ path: `${SHOTS}/human-research-showall-desktop.png` });

    // A partial task: what it found plus one sentence on what is missing.
    const partial = page.getByTestId('research-task').nth(1);
    await expect(partial.getByTestId('task-preview')).toHaveText('The Qwen config spec was found.');
    await expect(partial.getByTestId('task-reason')).toHaveText(
      'The search timed out before the release inventory was checked.',
    );

    // A failed task without a note: one sentence, what went wrong.
    const failed = page.getByTestId('research-task').nth(2);
    await expect(failed.getByTestId('task-reason')).toHaveText(
      'The page behind the claim no longer exists.',
    );

    await expectNoHorizontalScroll(page);
  });

  test('the owner’s whole note, folded after about five lines', async ({ page }) => {
    await openResearch(page, DESKTOP);
    const note = page.getByTestId('research-note');
    await expect(note).toContainText("I'd like a short video");
    // Folded: five lines at most until "Show all".
    const foldedHeight = await note.evaluate((el) => el.getBoundingClientRect().height);
    expect(foldedHeight, 'the folded note is about five lines').toBeLessThan(160);
    await page.getByTestId('note-toggle').click();
    await expect(note).toContainText('does it fit on one GPU?');
    const openHeight = await note.evaluate((el) => el.getBoundingClientRect().height);
    expect(openHeight, 'the whole note shows').toBeGreaterThan(foldedHeight);
    await page.screenshot({ path: `${SHOTS}/human-research-note-open-desktop.png` });
  });

  test('STILL OPEN holds only real questions; assumptions have their own heading', async ({
    page,
  }) => {
    await openResearch(page, DESKTOP);
    const open = page.getByTestId('research-open-points');
    await expect(open).toContainText('Which quant should the video use as the example?');
    // A work instruction is not an open question.
    await expect(page.getByTestId('research')).not.toContainText('Explain in plain language');
    const assumptions = page.getByTestId('research-assumptions');
    await expect(assumptions).toContainText('WHAT I ASSUME FOR NOW');
    await expect(assumptions).toContainText('Treat the Qwen side as assumed');

    // With no open questions and no assumptions, neither section shows.
    await mockApi(page, { withOpenPoints: false });
    await page.reload();
    await page.evaluate(() => document.fonts.ready);
    await expect(page.getByTestId('research-open-points')).toHaveCount(0);
    await expect(page.getByTestId('research-assumptions')).toHaveCount(0);
  });

  test('wide screen: the claims and sources fill the room beside the story', async ({ page }) => {
    await openResearch(page, DESKTOP);
    const aside = page.getByTestId('research-aside');
    await expect(aside).toBeVisible();
    await expect(aside.getByTestId('claim')).toHaveCount(2);
    await expect(aside.getByTestId('source-link')).toHaveCount(2);
    const reading = await page.getByTestId('research-tasks').boundingBox();
    const asideBox = await aside.boundingBox();
    expect(reading, 'story has a box').not.toBeNull();
    expect(asideBox, 'panel has a box').not.toBeNull();
    expect((asideBox?.x ?? 0) >= (reading?.x ?? 0) + (reading?.width ?? 0) - 1).toBe(true);
    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SHOTS}/human-research-desktop-1440x900.png` });
  });

  test('phone: single column, no horizontal scroll', async ({ page }) => {
    await openResearch(page, PHONE);
    await expect(page.getByTestId('research-aside')).toBeVisible();
    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SHOTS}/human-research-phone-390x844.png` });
  });
});

test.describe('/projects/<id> with no page', () => {
  test('opens the research page while there is nothing to review', async ({ page }) => {
    await page.setViewportSize(DESKTOP);
    await mockApi(page);
    await page.route(`**/api/projects/${PROJECT_ID}`, (route) =>
      route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(projectFixture('researching', null)),
      }),
    );
    await page.goto(`/projects/${PROJECT_ID}`);
    await page.waitForURL(`**/projects/${PROJECT_ID}/research`);
    await expect(page.getByTestId('research')).toBeVisible();
  });

  test('opens the review page once there is a video to review', async ({ page }) => {
    await page.setViewportSize(DESKTOP);
    await mockApi(page);
    await page.route(`**/api/projects/${PROJECT_ID}`, (route) =>
      route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(projectFixture('ready', 'rev-1')),
      }),
    );
    await page.goto(`/projects/${PROJECT_ID}`);
    await page.waitForURL(`**/projects/${PROJECT_ID}/review`);
  });
});
