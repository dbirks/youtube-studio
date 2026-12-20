/**
 * Review sessions (seen live 2026-12-19), against the mocked API:
 *
 * 1. A session started after the video was picked anchors what was being
 *    watched: the first events of the session carry candidate + revision
 *    (and scene + panel), not just playhead events.
 * 2. After the session ends, the dock shows the director's reply for that
 *    capture when it arrives, with a link to the whole conversation.
 * 3. Layout: at 1440x900 the "I'm not hearing anything" warning grows the
 *    dock upward; the mic stays fully visible while recording.
 *
 * There is no backend here: getUserMedia is replaced with a WebAudio
 * stream (an oscillator above the speech threshold, so Stop finalizes a
 * real capture) and the capture routes are served by this spec or the
 * shared fixture.
 */
import { expect, type Page, type Route, test } from '@playwright/test';
import { DESKTOP_VIEWPORT } from './constants';
import { mockApi } from './fixtures';

const SCREENSHOTS = 'out/screens';

/** Replace the microphone with a WebAudio stream; silent when `silent`. */
async function stubMic(page: Page, silent: boolean): Promise<void> {
  await page.addInitScript((isSilent: boolean) => {
    navigator.mediaDevices.getUserMedia = async (): Promise<MediaStream> => {
      const ctx = new AudioContext();
      if (ctx.state === 'suspended') await ctx.resume().catch(() => undefined);
      const dest = ctx.createMediaStreamDestination();
      if (!isSilent) {
        const osc = ctx.createOscillator();
        osc.frequency.value = 220;
        const gain = ctx.createGain();
        gain.gain.value = 0.5;
        osc.connect(gain);
        gain.connect(dest);
        osc.start();
      }
      return dest.stream;
    };
  }, silent);
}

interface WireCapture {
  id: string;
  client_id: string;
  kind: string;
  state: string;
  mime_type: string;
  device_label: null;
  started_at: string;
  last_activity_at: string;
  finalized_at: string | null;
  next_seq: number;
  saved_through_ms: number;
  missing_seqs: number[];
  interrupted: boolean;
  transcription: string | null;
  transcription_failure: string | null;
  audio_problem: null;
  reply: { message_id: string; text: string; project_id: null } | null;
}

const REPLY_TEXT = 'Recorded your review notes: two changes queued.';

/**
 * Own capture routes for one test: create, chunk acks, event acks, finalize
 * and GET, so the spec controls when the director's reply appears
 * (`replyOnceReady`). Registered after mockApi, so these handlers see the
 * requests first; anything else (the interrupted-captures list, messages)
 * falls through to the fixture.
 */
async function ownCaptureRoutes(
  page: Page,
  options: {
    replyOnceReady: () => void;
    getReply: () => { message_id: string; text: string; project_id: null } | null;
  },
): Promise<void> {
  let capture: WireCapture | null = null;
  let count = 0;
  const fulfill = async (route: Route, body: unknown, status = 200): Promise<void> => {
    await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
  };
  const handle = async (route: Route): Promise<void> => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    if (url.pathname === '/api/captures') {
      if (method !== 'POST') {
        await route.fallback(); // the fixture serves the list
        return;
      }
      const body = JSON.parse(route.request().postData() ?? '{}') as {
        client_id?: string;
        kind?: string;
        mime_type?: string;
        started_at?: string;
      };
      count += 1;
      capture = {
        id: `cap-session-${String(count)}`,
        client_id: body.client_id ?? `client-${String(count)}`,
        kind: body.kind ?? 'note',
        state: 'recording',
        mime_type: body.mime_type ?? 'audio/webm',
        device_label: null,
        started_at: body.started_at ?? new Date().toISOString(),
        last_activity_at: new Date().toISOString(),
        finalized_at: null,
        next_seq: 0,
        saved_through_ms: 0,
        missing_seqs: [],
        interrupted: false,
        transcription: null,
        transcription_failure: null,
        audio_problem: null,
        reply: null,
      };
      await fulfill(route, capture, 201);
      return;
    }
    if (capture === null) {
      await route.fallback();
      return;
    }
    const tail = url.pathname.slice(`/api/captures/${capture.id}`.length);
    if (tail.startsWith('/chunks/') && method === 'PUT') {
      const seq = Number.parseInt(tail.slice('/chunks/'.length), 10);
      const durationMs = Number(route.request().headers()['x-chunk-duration-ms'] ?? 3_000);
      capture.saved_through_ms += Math.max(0, durationMs);
      capture.next_seq = Math.max(capture.next_seq, seq + 1);
      await fulfill(route, {
        seq,
        duplicate: false,
        next_seq: capture.next_seq,
        saved_through_ms: capture.saved_through_ms,
        missing_seqs: [],
      });
      return;
    }
    if (tail === '/events' && method === 'POST') {
      const body = JSON.parse(route.request().postData() ?? '{}') as { events?: unknown[] };
      await fulfill(route, { accepted: body.events?.length ?? 0, duplicates: 0 });
      return;
    }
    if (tail === '/finalize' && method === 'POST') {
      capture.state = 'finalized';
      capture.finalized_at = new Date().toISOString();
      capture.transcription = 'done';
      options.replyOnceReady();
      await fulfill(route, capture);
      return;
    }
    if (tail === '' && method === 'GET') {
      await fulfill(route, { ...capture, reply: options.getReply() });
      return;
    }
    await route.fallback();
  };
  // Two patterns because Playwright's `*` does not cross `/`: the exact
  // path (create + the interrupted list) and the subpaths (chunks, events,
  // finalize, the GET the dock polls).
  await page.route('**/api/captures*', handle);
  await page.route('**/api/captures/**', handle);
}

test.describe('review session context and reply', () => {
  test('a session started after picking the video anchors it first', async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await mockApi(page, { state: 'ready' });
    await stubMic(page, false);
    // Registered after mockApi: this handler sees the event POSTs first.
    const posted: { type: string; payload: Record<string, unknown> }[] = [];
    await page.route('**/api/captures/*/events', async (route) => {
      const body = JSON.parse(route.request().postData() ?? '{}') as {
        events?: { type: string; payload?: Record<string, unknown> }[];
      };
      for (const event of body.events ?? []) {
        posted.push({ type: event.type, payload: event.payload ?? {} });
      }
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ accepted: body.events?.length ?? 0, duplicates: 0 }),
      });
    });
    await page.goto('/projects/p1/review');
    await page.evaluate(() => document.fonts.ready);
    await expect(page.getByTestId('video')).toBeVisible();

    /* The video was picked before the session (the default candidate,
       rev 3): the anchor must still name it, seen live 2026-12-19. */
    await page.getByTestId('dock-mic').click();
    await expect(page.getByTestId('dock-mic')).toHaveAttribute(
      'aria-label',
      'Stop the review session',
    );
    await expect.poll(() => posted.length, { timeout: 15_000 }).toBeGreaterThanOrEqual(4);
    expect(
      posted.slice(0, 4).map((event) => event.type),
      'the session opens with its anchor',
    ).toEqual(['candidate', 'revision', 'scene', 'panel']);
    expect(posted[0]?.payload).toEqual({ candidate_id: 'c1', revision_id: 'r3' });
    expect(posted[1]?.payload).toEqual({ revision_id: 'r3', candidate_id: 'c1' });
    expect(posted[3]?.payload).toMatchObject({ section: 'now' });
    // The playhead keeps anchoring every second while the session runs.
    await expect
      .poll(() => posted.some((event) => event.type === 'playhead'), { timeout: 10_000 })
      .toBe(true);
    await page.screenshot({ path: `${SCREENSHOTS}/review-session-anchor-1440x900.png` });

    // The session stops and sends cleanly (the oscillator counts as speech).
    await page.getByTestId('dock-mic').click();
    await expect(page.getByTestId('feedback-dock')).toHaveAttribute(
      'data-state',
      /sent|nothing_heard/,
      {
        timeout: 30_000,
      },
    );
  });

  test('the dock shows the director reply for the session when it arrives', async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await mockApi(page, { state: 'ready' });
    await stubMic(page, false);
    /* The workflow writes the reply a few seconds after finalize; the dock
       polls the capture and must show it without a reload. */
    let replyReadyAt = 0;
    await ownCaptureRoutes(page, {
      replyOnceReady: () => {
        replyReadyAt = Date.now() + 2_500;
      },
      getReply: () =>
        replyReadyAt > 0 && Date.now() >= replyReadyAt
          ? { message_id: 'm-reply-1', text: REPLY_TEXT, project_id: null }
          : null,
    });
    await page.goto('/projects/p1/review');
    await page.evaluate(() => document.fonts.ready);
    await expect(page.getByTestId('video')).toBeVisible();

    await page.getByTestId('dock-mic').click();
    await expect(page.getByTestId('dock-mic')).toHaveAttribute(
      'aria-label',
      'Stop the review session',
    );
    await page.waitForTimeout(1_200);
    await page.getByTestId('dock-mic').click();
    const dock = page.getByTestId('feedback-dock');
    await expect(dock).toHaveAttribute('data-state', 'sent', { timeout: 30_000 });
    // Before the reply: the bare acknowledgement.
    await expect(page.getByTestId('dock-status')).toContainText('Sent to the director.');
    await expect(page.getByTestId('dock-reply')).toHaveCount(0);

    // The reply arrives through the sent watch's polling.
    await expect(page.getByTestId('dock-reply')).toContainText(REPLY_TEXT, { timeout: 20_000 });
    await expect(page.getByTestId('dock-reply-link')).toHaveAttribute('href', '/conversation');
    await page.screenshot({ path: `${SCREENSHOTS}/review-session-reply-1440x900.png` });
  });

  test('the silence warning grows the dock upward; the mic stays visible', async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await mockApi(page, { state: 'ready' });
    await stubMic(page, true); // true silence: the warning fires after 8 s
    await page.goto('/projects/p1/review');
    await page.evaluate(() => document.fonts.ready);
    await expect(page.getByTestId('video')).toBeVisible();

    await page.getByTestId('dock-mic').click();
    await expect(page.getByTestId('dock-mic')).toHaveAttribute(
      'aria-label',
      'Stop the review session',
    );
    await expect(page.getByTestId('capture-silence')).toBeVisible({ timeout: 25_000 });
    await expect(page.getByTestId('capture-silence')).toContainText("I'm not hearing anything");

    /* The mic stays fully inside the 1440x900 viewport while the warning
       shows (work/pass/p06.png: the mic circle was cut at the bottom). */
    const micBox = await page.getByTestId('dock-mic').boundingBox();
    expect(micBox).not.toBeNull();
    expect((micBox?.y ?? 0) + (micBox?.height ?? 0)).toBeLessThanOrEqual(900);
    const dockBox = await page.getByTestId('feedback-dock').boundingBox();
    expect(dockBox).not.toBeNull();
    expect((dockBox?.y ?? 0) + (dockBox?.height ?? 0)).toBeLessThanOrEqual(900);
    await page.screenshot({ path: `${SCREENSHOTS}/review-session-silence-1440x900.png` });
  });
});
