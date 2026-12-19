/**
 * Research screen e2e (GET /api/projects/{id}/research and the no-video
 * review state). Mock fixtures only — shaped like the real DeepSeek/Qwen
 * lookup-table run but clearly labelled; no backend runs. Full-viewport
 * screenshots go to out/screens/, named with the project.
 */

import { expect, type Page, test } from '@playwright/test';

const SCREENSHOTS = 'out/screens';
const PROJECT = 'DeepSeek and Qwen lookup table explainer';
const PROJECT_ID = 'p1';
const NOW = '2026-12-17T09:00:00.000Z';
const DESKTOP = { width: 1440, height: 900 };
const PHONE = { width: 390, height: 844 };

const TREATMENT_TITLES = [
  'Pointer fan from canonical suffix to a packed memory wall',
  'Context valve after the lookup',
  'Prefetch clock runs ahead of the layer clock',
  'Four lookup-table species and a Qwen blank',
];

function researchFixture(state: 'full' | 'partial' | 'empty'): unknown {
  if (state === 'empty') {
    return {
      note: null,
      answer: null,
      mental_object: null,
      claims: [],
      sources: [],
      treatments: null,
      tasks: [],
      open_points: null,
    };
  }
  const full = {
    note: {
      text: 'What is actually in the lookup table? Do DeepSeek and Qwen do it the same way?',
      at: '2026-12-17T08:35:06.087Z',
    },
    answer:
      'DeepSeek’s Engram lookup is well grounded in the demo code; whether Qwen uses the same mechanism is still assumed.',
    mental_object: {
      summary: 'A lookup table is passive, addressable learned memory consulted beside the layers.',
      picture:
        'A tokenizer strip feeds a small address calculator; hash rays point into a packed row wall; retrieved strips weld into a memory column that meets the hidden state at a scalar gate.',
      mechanism: 'Compress token IDs, hash each suffix, fetch one row per head, gate, add.',
      maps_to: [
        'canonical token ID -> compressed address component',
        'packed table -> one matrix holding all per-head rows with offsets',
      ],
      breaks_at: [
        'a hash collision merges two different suffix addresses',
        'Qwen’s visible excerpt supplies no lookup layout',
      ],
      viewer_can_predict: ['the same trailing N-gram requests the same rows'],
    },
    claims: [
      {
        id: 'c1',
        text: 'Engram compresses raw token IDs into a smaller canonical ID space before hashing.',
        status: 'sourced',
        quote: 'Map every token id onto a smaller id space.',
        quote_verified: true,
        locator: 'line 18',
        source: {
          id: 's1',
          title: 'Conditional Memory via Scalable Lookup',
          url: 'https://arxiv.org/abs/2601.07372',
        },
        calculation: null,
        evidence: [],
        support_note: null,
      },
      {
        id: 'c2',
        text: 'Head width is 64 because 512 dimensions are split across 8 heads.',
        status: 'derived',
        quote: null,
        quote_verified: false,
        locator: 'calculation:calc-1',
        source: null,
        calculation: {
          unit: 'dims_per_head',
          claim: null,
          inputs: { n_embed_per_ngram: 512, n_head_per_ngram: 8 },
          result: 64.0,
          expression: 'n_embed_per_ngram / n_head_per_ngram',
        },
        evidence: [],
        support_note: null,
      },
      {
        id: 'c3',
        text: 'Qwen uses the same lookup mechanism as DeepSeek.',
        status: 'assumed',
        quote: null,
        quote_verified: false,
        locator: null,
        source: null,
        calculation: null,
        evidence: [],
        support_note: 'the cited passage does not show a useful part of this claim',
      },
      {
        id: 'c4',
        text: 'The lookup table is the whole story of Engram’s memory.',
        status: 'disputed',
        quote: 'The gate can suppress useful memory but cannot recover a wrong address.',
        quote_verified: true,
        locator: 'line 140',
        source: {
          id: 's2',
          title: 'deepseek-ai/Engram',
          url: 'https://github.com/deepseek-ai/Engram',
        },
        calculation: null,
        evidence: [],
        support_note: null,
      },
      {
        id: 'c5',
        text: 'DeepSeek compresses token IDs before hashing, while Qwen keeps the full hidden state.',
        status: 'sourced',
        quote: 'DeepSeek maps every token id onto a smaller id space.',
        quote_verified: true,
        locator: 'line 18',
        source: {
          id: 's1',
          title: 'Conditional Memory via Scalable Lookup',
          url: 'https://arxiv.org/abs/2601.07372',
        },
        calculation: null,
        // The comparison's second side, found by the support check.
        evidence: [
          {
            quote: 'Qwen3 keeps the full hidden state in attention.',
            source_id: 's2',
            source_title: 'deepseek-ai/Engram',
            url: 'https://github.com/deepseek-ai/Engram',
          },
        ],
        support_note: null,
      },
    ],
    sources: [
      {
        id: 's1',
        title: 'Conditional Memory via Scalable Lookup',
        url: 'https://arxiv.org/abs/2601.07372',
        retrieved_at: NOW,
      },
      {
        id: 's2',
        title: 'deepseek-ai/Engram',
        url: 'https://github.com/deepseek-ai/Engram',
        retrieved_at: NOW,
      },
      {
        id: 's3',
        title: 'engram_demo_v1.py',
        url: 'https://raw.githubusercontent.com/deepseek-ai/Engram/main/engram_demo_v1.py',
        retrieved_at: NOW,
      },
    ],
    treatments: TREATMENT_TITLES.map((title, index) => ({
      title,
      mental_model: `Model ${index + 1}`,
      what_moves_and_why: 'The pointer moves because the suffix changed.',
      spatial_representation: 'A fan of rays.',
      where_it_breaks: 'When the wall is full.',
      viewer_can_predict: 'Same suffix, same shelf.',
    })),
    tasks: [
      'DeepSeek lookup-table source and exact layout',
      'Qwen lookup-table source and exact layout',
      'Bare-term lookup check across model families',
      'Qwen lookup-table config and forward path',
      'DeepSeek Engram production config and precision',
      'Direct DeepSeek Engram versus Qwen lookup comparison',
    ].map((title, index) => ({
      id: `t${index}`,
      title,
      goal: title,
      state: 'done',
      progress: 1,
      result: 'done',
      reason: null,
      summary: `Found the ${title.toLowerCase()} notes.`,
      started_at: NOW,
      finished_at: NOW,
    })),
    open_points: [
      {
        prompt: 'Which scope should the first draft cover?',
        choices: [
          { id: 'lookup_first', label: 'Explain lookup tables first' },
          { id: 'compare', label: 'Compare DeepSeek and Qwen side by side' },
        ],
        assumption: 'Start a short video that explains lookup tables and compares the two models.',
      },
    ],
  };
  if (state === 'full') return full;
  // Partial: the director wrote some parts and stopped mid-run.
  return {
    ...full,
    note: null,
    answer: null,
    mental_object: null,
    treatments: null,
    open_points: null,
    claims: full.claims.slice(0, 1),
    sources: full.sources.slice(0, 2),
    tasks: [
      {
        id: 't0',
        title: 'DeepSeek lookup-table source and exact layout',
        goal: 'DeepSeek lookup-table source and exact layout',
        state: 'done',
        progress: 1,
        result: 'done',
        reason: null,
        summary: 'Found the DeepSeek lookup-table source and exact layout notes.',
        started_at: NOW,
        finished_at: NOW,
      },
      {
        id: 't-run',
        title: 'Qwen lookup-table source and exact layout',
        goal: 'Qwen lookup-table source and exact layout',
        state: 'running',
        progress: 0.4,
        result: 'running',
        reason: null,
        summary: null,
        started_at: NOW,
        finished_at: null,
      },
    ],
  };
}

function projectFixture(opts: { withCandidates: boolean }): unknown {
  return {
    project: {
      id: PROJECT_ID,
      slug: 'lookup-explainer',
      title: PROJECT,
      goal: 'Teach what is stored in lookup tables.',
      state: opts.withCandidates ? 'idle' : 'researching',
      status_line: opts.withCandidates
        ? 'Research brief and four treatments ready'
        : 'Researching: reading the Engram demo',
      needs_you: false,
      updated_at: NOW,
      suggested_revision_id: null,
      suggestion: null,
    },
    candidates: opts.withCandidates
      ? TREATMENT_TITLES.map((title, index) => ({
          id: `cand-${index}`,
          project_id: PROJECT_ID,
          title,
          idea: title,
          position: index,
          latest_ready_revision_id: null,
          // The second treatment is the one being made.
          revisions:
            index === 1
              ? [
                  {
                    id: 'rev-1',
                    candidate_id: 'cand-1',
                    number: 1,
                    parent_ids: [],
                    branch: false,
                    state: 'queued',
                    progress: 0,
                    detail: '',
                    error: null,
                    duration_ms: null,
                    poster_url: null,
                    ready_at: null,
                    change_summary: '',
                    cause_quote: null,
                    approved_at: null,
                  },
                ]
              : [],
        }))
      : [],
    tasks: [],
    cards: [],
    messages: [],
    research: [],
  };
}

async function mockResearchApi(
  page: Page,
  researchState: 'full' | 'partial' | 'empty' | 'down' | 'slow',
  opts: { withCandidates?: boolean } = {},
): Promise<void> {
  const withCandidates = opts.withCandidates ?? true;
  await page.route('**/api/shell', (route) =>
    route.fulfill({
      status: 200,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        badge: 0,
        // No finished video: the project link must open the research page.
        active_projects: [
          {
            id: PROJECT_ID,
            slug: 'lookup-explainer',
            title: PROJECT,
            goal: '',
            state: 'idle',
            status_line: 'Research brief and four treatments ready',
            needs_you: false,
            updated_at: NOW,
            suggested_revision_id: null,
            suggestion: null,
          },
        ],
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
  /* The shell opens one EventSource against /api/events?after=seq; answer
     it with a valid but immediately finished stream (the same the shared
     fixture serves) so the page never reaches the preview proxy's :8000
     backend (research-human.spec.ts does the same). */
  await page.route('**/api/events**', (route) =>
    route.fulfill({
      status: 200,
      headers: { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' },
      body: ': ok\n\n',
    }),
  );
  await page.route(`**/api/projects/${PROJECT_ID}/research`, async (route) => {
    if (researchState === 'down') {
      await route.fulfill({
        status: 500,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ error: { code: 'internal', message: 'boom' } }),
      });
      return;
    }
    if (researchState === 'slow') {
      await new Promise((resolve) => setTimeout(resolve, 1200));
    }
    await route.fulfill({
      status: 200,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(researchFixture(researchState === 'slow' ? 'full' : researchState)),
    });
  });
  await page.route(`**/api/projects/${PROJECT_ID}`, (route) =>
    route.fulfill({
      status: 200,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(projectFixture({ withCandidates })),
    }),
  );
  await page.route('**/api/captures**', (route) =>
    route.fulfill({
      status: 201,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        id: 'cap-1',
        client_id: 'client-1',
        kind: 'note',
        state: 'recording',
      }),
    }),
  );
}

async function openResearch(
  page: Page,
  viewport: { width: number; height: number },
  researchState: 'full' | 'partial' | 'empty' | 'down' | 'slow' = 'full',
  opts: { withCandidates?: boolean } = {},
): Promise<void> {
  await page.setViewportSize(viewport);
  await mockResearchApi(page, researchState, opts);
  await page.goto(`/projects/${PROJECT_ID}/research`);
  await page.evaluate(() => document.fonts.ready);
}

async function expectNoHorizontalScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, 'horizontal overflow').toBeLessThanOrEqual(1);
}

/** The reading column must stay at or under 72 characters wide. */
async function expectReadingColumnWithin72Ch(page: Page): Promise<void> {
  const within = await page.evaluate(() => {
    const probe = document.createElement('span');
    probe.style.display = 'inline-block';
    probe.style.width = '1ch';
    document.body.appendChild(probe);
    const ch = probe.getBoundingClientRect().width;
    probe.remove();
    const column = document.querySelector('.research__reading');
    if (column === null || ch <= 0) return false;
    return column.getBoundingClientRect().width <= 72 * ch + 1;
  });
  expect(within, 'reading column exceeds 72ch').toBe(true);
}
test.describe('research: the page the director found', () => {
  test('sections appear in reading order with marks, quote and new-tab links', async ({ page }) => {
    await openResearch(page, DESKTOP);
    await expect(page.getByTestId('research')).toBeVisible();

    // Reading order of the story: what you asked, the picture, where it
    // stops being true, what to predict, the treatments, open points,
    // assumptions (none in this fixture), tasks. The claims and the sources
    // are the reference panel beside the story on a wide screen.
    const order = [
      'research-ask',
      'research-picture',
      'research-breaks',
      'research-predict',
      'research-treatments',
      'research-open-points',
      'research-tasks',
    ];
    const tops: number[] = [];
    for (const testId of order) {
      const box = await page.getByTestId(testId).boundingBox();
      expect(box, `${testId} visible`).not.toBeNull();
      tops.push(box?.y ?? 0);
    }
    expect(tops).toEqual([...tops].sort((a, b) => a - b));

    // The reference panel: claims and sources beside the story (usage
    // review: the right half of a wide screen was empty).
    const aside = page.getByTestId('research-aside');
    await expect(aside).toBeVisible();
    const readingBox = await page.getByTestId('research-tasks').boundingBox();
    const asideBox = await aside.boundingBox();
    expect(readingBox, 'story has a box').not.toBeNull();
    expect(asideBox, 'panel has a box').not.toBeNull();
    expect(
      (asideBox?.x ?? 0) >= (readingBox?.x ?? 0) + (readingBox?.width ?? 0),
      'the reference panel sits to the right of the story',
    ).toBe(true);

    await expect(page.getByTestId('research-ask')).toContainText(
      'What is actually in the lookup table?',
    );
    await expect(page.getByTestId('research-picture')).toContainText(
      'hash rays point into a packed row wall',
    );
    await expect(page.getByTestId('research-breaks')).toContainText('hash collision');
    await expect(page.getByTestId('research-predict')).toContainText('same trailing N-gram');
    await expect(page.getByTestId('research-treatments').getByTestId('treatment')).toHaveCount(4);
    await expect(page.getByTestId('being-made')).toHaveCount(1);
    await expect(page.getByTestId('research-tasks').getByTestId('research-task')).toHaveCount(6);
    await expect(page.getByTestId('research-claims').getByTestId('claim')).toHaveCount(5);
    await expect(page.getByTestId('research-sources').getByTestId('source-link')).toHaveCount(3);
    await expectReadingColumnWithin72Ch(page);

    // Claims: the mark opens the quote and the source link (new tab, no referrer).
    const sourcedClaim = page.getByTestId('claim').filter({ hasText: 'compresses raw token IDs' });
    await sourcedClaim.getByRole('button').click();
    await expect(sourcedClaim).toContainText('Map every token id onto a smaller id space.');
    const claimLink = sourcedClaim.getByRole('link');
    await expect(claimLink).toHaveAttribute('href', 'https://arxiv.org/abs/2601.07372');
    await expect(claimLink).toHaveAttribute('target', '_blank');
    await expect(claimLink).toHaveAttribute('rel', 'noreferrer');
    // The worked-out claim shows its calculation; the source link opens too.
    const measuredClaim = page.getByTestId('claim').filter({ hasText: 'Head width is 64' });
    await measuredClaim.getByRole('button').click();
    await expect(measuredClaim).toContainText(
      'n_embed_per_ngram / n_head_per_ngram = 64 dims_per_head',
    );

    // Assumed claims are visibly different from sourced ones.
    const assumed = page
      .getByTestId('claim')
      .filter({ hasText: 'Qwen uses the same lookup mechanism' });
    await expect(assumed).toContainText('assumed');
    const assumedBg = await assumed.evaluate((el) => getComputedStyle(el).backgroundColor);
    const sourcedBg = await sourcedClaim.evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(assumedBg).not.toBe(sourcedBg);

    const sourceLink = page.getByTestId('source-link').first();
    await expect(sourceLink).toHaveAttribute('target', '_blank');
    await expect(sourceLink).toHaveAttribute('rel', 'noreferrer');

    // "More like this": one voice button per treatment; with no microphone in
    // headless Chromium the click surfaces the capture error instead of a
    // silent failure.
    await expect(page.getByTestId('more-like-this')).toHaveCount(4);
    await page.getByTestId('more-like-this').first().click();
    // The shared capture snapshot shows the failure on every treatment's
    // button; one visible error is enough.
    await expect(page.getByTestId('voice-error').first()).toBeVisible({ timeout: 8000 });

    // The project link opened research because there is no finished video.
    const sideLink = page.locator('.side-project');
    await expect(sideLink).toHaveAttribute('href', `/projects/${PROJECT_ID}/research`);

    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/research-lookup-explainer-full-desktop.png` });
  });

  test('loading, empty, failed and partial states', async ({ page }) => {
    await openResearch(page, DESKTOP, 'slow');
    await expect(page.getByTestId('research-loading')).toBeVisible();
    await expect(page.getByTestId('research')).toBeVisible({ timeout: 8000 });

    await openResearch(page, DESKTOP, 'empty');
    await expect(page.getByTestId('research-empty')).toBeVisible();
    await expect(page.getByTestId('research-claims')).toHaveCount(0);
    await page.screenshot({ path: `${SCREENSHOTS}/research-lookup-explainer-empty-desktop.png` });

    await openResearch(page, DESKTOP, 'down');
    await expect(page.getByTestId('research-error')).toBeVisible();
    await expect(page.getByTestId('research-error')).toContainText('Can’t reach the studio server');
    await page.getByRole('button', { name: 'Retry' }).click();
    await expect(page.getByTestId('research-error')).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOTS}/research-lookup-explainer-failed-desktop.png` });

    await openResearch(page, DESKTOP, 'partial');
    await expect(page.getByTestId('research-ask')).toHaveCount(0);
    await expect(page.getByTestId('research-picture')).toHaveCount(0);
    await expect(page.getByTestId('research-treatments')).toHaveCount(0);
    await expect(page.getByTestId('research-open-points')).toHaveCount(0);
    await expect(page.getByTestId('research-tasks').getByTestId('research-task')).toHaveCount(2);
    await expect(page.getByTestId('research-tasks')).toContainText('running');
    await expect(page.getByTestId('research-claims').getByTestId('claim')).toHaveCount(1);
    await expect(page.getByTestId('research')).not.toContainText('undefined');
    await page.screenshot({ path: `${SCREENSHOTS}/research-lookup-explainer-partial-desktop.png` });
  });

  test('evidence: a comparison shows both quotes and an assumed claim says why', async ({
    page,
  }) => {
    await openResearch(page, DESKTOP);
    await expect(page.getByTestId('research')).toBeVisible();

    // The comparison claim shows both sides, each quote with its own source
    // link (new tab, no referrer): the proof of one side no longer hides the
    // other.
    const compared = page.getByTestId('claim').filter({ hasText: 'while Qwen keeps' });
    await compared.getByRole('button').click();
    const quotes = compared.getByTestId('claim-quote');
    await expect(quotes).toHaveCount(2);
    await expect(quotes.nth(0)).toContainText(
      'DeepSeek maps every token id onto a smaller id space.',
    );
    await expect(quotes.nth(1)).toContainText('Qwen3 keeps the full hidden state in attention.');
    const links = compared.getByRole('link');
    await expect(links).toHaveCount(2);
    await expect(links.nth(0)).toHaveAttribute('href', 'https://arxiv.org/abs/2601.07372');
    await expect(links.nth(0)).toHaveAttribute('target', '_blank');
    await expect(links.nth(0)).toHaveAttribute('rel', 'noreferrer');
    await expect(links.nth(1)).toHaveAttribute('href', 'https://github.com/deepseek-ai/Engram');

    // The demoted claim says why in one quiet line, in reader words.
    const assumed = page
      .getByTestId('claim')
      .filter({ hasText: 'Qwen uses the same lookup mechanism' });
    await expect(assumed.getByTestId('claim-support-note')).toHaveText(
      'No source found that shows this.',
    );
    await expectNoHorizontalScroll(page);

    // Phone at 390 px: the same quotes and note, no sideways scrolling.
    await openResearch(page, PHONE);
    await expect(page.getByTestId('research')).toBeVisible();
    const phoneCompared = page.getByTestId('claim').filter({ hasText: 'while Qwen keeps' });
    await phoneCompared.getByRole('button').click();
    await expect(phoneCompared.getByTestId('claim-quote')).toHaveCount(2);
    await expect(
      page
        .getByTestId('claim')
        .filter({ hasText: 'Qwen uses the same lookup mechanism' })
        .getByTestId('claim-support-note'),
    ).toHaveText('No source found that shows this.');
    await expectNoHorizontalScroll(page);
    await page.screenshot({
      path: `${SCREENSHOTS}/research-lookup-explainer-evidence-phone.png`,
    });
  });

  test('phone: full page has no horizontal scroll and 44px touch targets', async ({ page }) => {
    await openResearch(page, PHONE);
    await expect(page.getByTestId('research')).toBeVisible();
    await expectNoHorizontalScroll(page);
    const claimButton = page.getByTestId('claim').first().getByRole('button');
    expect((await claimButton.boundingBox())?.height).toBeGreaterThanOrEqual(44);
    const moreLike = page.getByTestId('more-like-this').first();
    expect((await moreLike.boundingBox())?.height).toBeGreaterThanOrEqual(44);
    const sourceLink = page.getByTestId('source-link').first();
    expect((await sourceLink.boundingBox())?.height).toBeGreaterThanOrEqual(44);
    await page.screenshot({ path: `${SCREENSHOTS}/research-lookup-explainer-full-phone.png` });
  });

  test('phone: very long unbroken text wraps without horizontal overflow at 390 px', async ({
    page,
  }) => {
    await page.setViewportSize(PHONE);
    await mockResearchApi(page, 'full');
    const longToken = 'A'.repeat(40);
    const longBody = 'Long note explaining KV cache block paging across attention layers. '.repeat(
      20,
    );
    await page.route(`**/api/projects/${PROJECT_ID}/research`, async (route) => {
      const base = researchFixture('full') as Record<string, unknown>;
      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...base,
          note: { text: longBody, at: NOW },
          answer: longBody,
          treatments: [
            {
              title: `Growing shelf — ${longToken} Understanding KV cache`,
              mental_model: longBody,
              what_moves_and_why: longBody,
              spatial_representation: longBody,
              where_it_breaks: longBody,
              viewer_can_predict: longBody,
            },
          ],
          claims: [
            {
              id: 'c-long',
              text: `${longToken} ${longBody}`,
              status: 'sourced',
              quote: `${longToken} quote`,
              quote_verified: true,
              locator: 'line 18',
              source: { id: 's1', title: 'vLLM docs', url: 'https://docs.vllm.ai/' },
              calculation: null,
              evidence: [],
              support_note: null,
            },
          ],
        }),
      });
    });
    await page.goto(`/projects/${PROJECT_ID}/research`);
    await page.evaluate(() => document.fonts.ready);
    await expect(page.getByTestId('research')).toBeVisible();
    await expectNoHorizontalScroll(page);
  });
});

test.describe('review without a video', () => {
  test('desktop: one sentence, a research link, and no Compare/Narrate/Publish', async ({
    page,
  }) => {
    await page.setViewportSize(DESKTOP);
    await mockResearchApi(page, 'full', { withCandidates: false });
    await page.goto(`/projects/${PROJECT_ID}/review`);
    await page.evaluate(() => document.fonts.ready);
    await expect(page.getByTestId('review-no-video')).toBeVisible();
    await expect(page.getByTestId('review-no-video')).toContainText(
      'Researching: reading the Engram demo',
    );
    await expect(page.getByTestId('review-research-link')).toHaveAttribute(
      'href',
      `/projects/${PROJECT_ID}/research`,
    );
    // Nothing to compare, narrate or publish yet: those buttons are not shown.
    await expect(page.getByRole('button', { name: 'Compare' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Narrate' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: /Publish/ })).toHaveCount(0);
    // Versions stays: browsing history needs no finished video.
    await expect(page.getByRole('link', { name: 'Versions' })).toBeVisible();
    // The task list used to appear twice; it is gone from this state.
    await expect(page.getByTestId('review').getByText('· Finished')).toHaveCount(0);
    await page.screenshot({ path: `${SCREENSHOTS}/review-no-video-desktop.png` });

    // The link opens the research page.
    await page.getByTestId('review-research-link').click();
    await expect(page.getByTestId('research')).toBeVisible();
  });

  test('phone: the sentence and the research link replace "Nothing to review yet"', async ({
    page,
  }) => {
    await page.setViewportSize(PHONE);
    await mockResearchApi(page, 'full', { withCandidates: false });
    await page.goto(`/projects/${PROJECT_ID}/review`);
    await page.evaluate(() => document.fonts.ready);
    await expect(page.getByTestId('phone-review-no-video')).toBeVisible();
    await expect(page.getByTestId('phone-review-no-video')).toContainText('Researching');
    const link = page.getByTestId('phone-review-research-link');
    await expect(link).toHaveAttribute('href', `/projects/${PROJECT_ID}/research`);
    await expect(page.getByText('Nothing to review yet.')).toHaveCount(0);
    await expectNoHorizontalScroll(page);
    await page.screenshot({ path: `${SCREENSHOTS}/review-no-video-phone.png` });
  });
});
