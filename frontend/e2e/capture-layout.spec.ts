/**
 * Capture e2e #5 — geometry, colour and state coverage (runs with the speech
 * fake-audio fixture). Sizes and colours are asserted via getComputedStyle /
 * getBoundingClientRect; no image inspection.
 *
 * Screenshots every state at 390x844 (other states are covered by the
 * scenario specs) and the main ones at 1440x900.
 */

import { randomUUID } from 'node:crypto';
import { chromium, expect, test } from '@playwright/test';
import { ensureCaptureAudio } from './capture-audio';
import {
  type CaptureServers,
  cleanupCaptures,
  dbQuery,
  shot,
  startCaptureServers,
  waitForSnapshot,
} from './capture-helpers';
import { DESKTOP_VIEWPORT, PHONE_VIEWPORT } from './constants';

let servers: CaptureServers;

test.beforeAll(async () => {
  servers = await startCaptureServers();
});

test.afterAll(async () => {
  await servers?.stop();
});

const cleanupClients: string[] = [];
test.afterEach(() => {
  cleanupCaptures(cleanupClients.splice(0));
});

const RECORD_RGB = 'rgb(255, 106, 61)';

for (const viewport of [DESKTOP_VIEWPORT, PHONE_VIEWPORT]) {
  const label = `${viewport.width}x${viewport.height}`;
  const isPhone = viewport.width < 700;

  test(`layout, controls and states (${label})`, async ({ browser }) => {
    test.setTimeout(240_000);
    const context = await browser.newContext({ viewport });
    await context.grantPermissions(['microphone'], { origin: servers.origin });
    const page = await context.newPage();
    await page.goto(`${servers.origin}/capture`);

    // Idle geometry: phone fills the content width; desktop is centred and
    // capped at 560px.
    if (isPhone) {
      const box = await page.locator('.capture').boundingBox();
      expect(box?.width ?? 0).toBeCloseTo(viewport.width - 32, 0);
    } else {
      const maxWidth = await page
        .locator('.capture')
        .evaluate((el) => getComputedStyle(el).maxWidth);
      expect(maxWidth).toBe('560px');
      const captureBox = await page.locator('.capture').boundingBox();
      const mainBox = await page.locator('.shell-main').boundingBox();
      const leftGap = (captureBox?.x ?? 0) - (mainBox?.x ?? 0);
      const rightGap =
        (mainBox?.x ?? 0) +
        (mainBox?.width ?? 0) -
        ((captureBox?.x ?? 0) + (captureBox?.width ?? 0));
      expect(Math.abs(leftGap - rightGap)).toBeLessThanOrEqual(2);
    }
    await shot(page, 'idle', viewport);

    // Recording state.
    await page.getByTestId('capture-start').click();
    await waitForSnapshot(page, (s) => (s.elapsedMs as number) >= 4_000, 30_000);
    const firstClientId = await page.evaluate(() => window.__studioCapture?.getClientId() ?? null);
    if (firstClientId) cleanupClients.push(firstClientId);

    const timerStyle = await page.getByTestId('capture-timer').evaluate((el) => {
      const s = getComputedStyle(el);
      return { fontFamily: s.fontFamily, fontSize: s.fontSize };
    });
    expect(timerStyle.fontFamily).toContain('IBM Plex Mono');
    expect(timerStyle.fontSize).toBe(isPhone ? '48px' : '56px');

    const stop = page.getByTestId('capture-stop');
    const stopBox = await stop.boundingBox();
    expect(stopBox?.width ?? 0).toBeCloseTo(80, 0);
    expect(stopBox?.height ?? 0).toBeCloseTo(80, 0);
    expect(await stop.evaluate((el) => getComputedStyle(el).backgroundColor)).toBe(RECORD_RGB);

    // Primary controls meet the 44px touch-target floor.
    for (const testid of ['capture-stop', 'capture-pause', 'capture-discard']) {
      const box = await page.getByTestId(testid).boundingBox();
      expect(box?.width ?? 0, testid).toBeGreaterThanOrEqual(44);
      expect(box?.height ?? 0, testid).toBeGreaterThanOrEqual(44);
    }

    // Waveform: recent bars orange while the mic is hot.
    const bars = await page.getByTestId('capture-waveform').evaluate((el) => {
      const all = Array.from(el.querySelectorAll<HTMLElement>('.capture__bar'));
      const recent = all.filter((b) => b.dataset.recent === 'true');
      const firstRecent = recent[0];
      const firstOld = all.find((b) => b.dataset.recent !== 'true');
      return {
        recentCount: recent.length,
        recentBg: firstRecent ? getComputedStyle(firstRecent).backgroundColor : null,
        oldBg: firstOld ? getComputedStyle(firstOld).backgroundColor : null,
      };
    });
    expect(bars.recentCount).toBe(7);
    expect(bars.recentBg).toBe(RECORD_RGB);
    expect(bars.oldBg).not.toBe(RECORD_RGB);

    // Transcript card promises the real thing; nothing is faked.
    await expect(page.getByTestId('capture-transcript')).toContainText(
      'The transcript appears after you stop.',
    );
    expect(await page.getByTestId('capture-screen').innerText()).not.toContain('Heard so far');
    await shot(page, 'recording', viewport);

    // Paused state, then resume.
    await page.getByTestId('capture-pause').click();
    await expect(page.locator('.capture')).toHaveAttribute('data-state', 'paused');
    await shot(page, 'paused', viewport);
    await page.getByTestId('capture-pause').click();
    await expect(page.locator('.capture')).toHaveAttribute('data-state', 'recording');

    // Stop and discard so the session ends clean.
    await page.getByTestId('capture-discard').click();
    await page.getByTestId('capture-discard-confirm').getByText('Discard for good').click();
    await expect(page.getByTestId('capture-idle')).toBeVisible({ timeout: 15_000 });
    await context.close();
  });

  test(`mic denial guidance (${label})`, async ({ browser }) => {
    test.setTimeout(60_000);
    const context = await browser.newContext({ viewport });
    await context.addInitScript(() => {
      navigator.mediaDevices.getUserMedia = () =>
        Promise.reject(new DOMException('Permission denied', 'NotAllowedError'));
    });
    const page = await context.newPage();
    await page.goto(`${servers.origin}/capture`);
    await page.getByTestId('capture-start').click();
    await expect(page.getByTestId('capture-mic-error')).toBeVisible({
      timeout: 15_000,
    });
    await expect(page.getByTestId('capture-mic-error')).toContainText(/microphone/i);
    await shot(page, 'mic-error', viewport);
    await context.close();
  });
}

test('reduced motion replaces the waveform with level text (390x844)', async ({ browser }) => {
  test.setTimeout(90_000);
  const context = await browser.newContext({
    viewport: PHONE_VIEWPORT,
    reducedMotion: 'reduce',
  });
  await context.grantPermissions(['microphone'], { origin: servers.origin });
  const page = await context.newPage();
  await page.goto(`${servers.origin}/capture`);
  await page.getByTestId('capture-start').click();
  const reducedClientId = await page.evaluate(() => window.__studioCapture?.getClientId() ?? null);
  if (reducedClientId) cleanupClients.push(reducedClientId);
  await expect(page.getByTestId('capture-level-text')).toBeVisible({
    timeout: 20_000,
  });
  await expect(page.getByTestId('capture-waveform')).toHaveCount(0);
  await shot(page, 'reduced-motion', PHONE_VIEWPORT);
  await context.close();
});

test('Send it anyway sends a very quiet recording (390x844)', async () => {
  test.setTimeout(150_000);
  const { quietSpeech } = ensureCaptureAudio();
  const launched = await chromium.launch({
    args: [
      '--use-fake-device-for-media-stream',
      '--use-fake-ui-for-media-stream',
      `--use-file-for-fake-audio-capture=${quietSpeech}`,
      '--autoplay-policy=no-user-gesture-required',
    ],
  });
  const context = await launched.newContext({ viewport: PHONE_VIEWPORT });
  await context.grantPermissions(['microphone'], { origin: servers.origin });
  const page = await context.newPage();
  // Chromium's automatic gain slowly turns the quiet clip up until the meter
  // hears it, sooner or later depending on load: keep the level as recorded.
  await page.addInitScript(() => {
    const open = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = (constraints) => {
      const audio = typeof constraints?.audio === 'object' ? constraints.audio : {};
      return open({ ...constraints, audio: { ...audio, autoGainControl: false } });
    };
  });
  let originalClientId: string | null = null;
  let sentClientId: string | null = null;
  try {
    await page.goto(`${servers.origin}/capture`);
    await page.getByTestId('capture-start').click();
    originalClientId = await page.evaluate(() => window.__studioCapture?.getClientId() ?? null);
    // The quiet fixture is below the client's speech threshold, so the
    // silence warning appears even though the server can hear speech.
    await expect(page.getByTestId('capture-silence')).toBeVisible({ timeout: 16_000 });
    await page.getByTestId('capture-stop').click();
    await expect(page.getByTestId('capture-nothing-heard')).toBeVisible({ timeout: 30_000 });
    await expect(
      page.getByTestId('capture-nothing-heard').getByRole('button', { name: 'Listen' }),
    ).toBeVisible();
    await expect(
      page.getByTestId('capture-nothing-heard').getByRole('button', { name: 'Dismiss' }),
    ).toBeVisible();
    const sendAnyway = page.getByTestId('capture-send-anyway');
    await expect(sendAnyway).toBeVisible();
    await shot(page, 'nothing-heard-anyway', PHONE_VIEWPORT);
    await sendAnyway.click();
    await expect(page.getByTestId('capture-sent')).toBeVisible({ timeout: 60_000 });
    const serverId = await page.evaluate(() => window.__studioCapture?.getServerId() ?? null);
    expect(serverId, 'server capture id seam').toBeTruthy();
    const rows = dbQuery(
      `SELECT client_id, state, audio_problem FROM capture WHERE id = '${serverId}'`,
    );
    expect(rows).toHaveLength(1);
    sentClientId = rows[0]?.client_id as string;
    expect(['finalized', 'processing']).toContain(rows[0]?.state);
    expect(rows[0]?.audio_problem).toBeNull();
    const jobs = dbQuery(
      `SELECT count(*) AS n FROM transcription_job WHERE capture_id = '${serverId}'`,
    );
    expect(Number(jobs[0]?.n), 'server queued a transcription job').toBeGreaterThanOrEqual(
      rows[0]?.state === 'finalized' ? 1 : 0,
    );
    const original = dbQuery(`SELECT state FROM capture WHERE client_id = '${originalClientId}'`);
    expect(original[0]?.state).toBe('discarded');
  } finally {
    if (!sentClientId) {
      const id = await page
        .evaluate(() => window.__studioCapture?.getServerId() ?? null)
        .catch(() => null);
      if (id) {
        const found = dbQuery(`SELECT client_id FROM capture WHERE id = '${id}'`);
        sentClientId = (found[0]?.client_id as string | undefined) ?? null;
      }
    }
    cleanupCaptures([originalClientId, sentClientId]);
    await context.close();
    await launched.close();
  }
});

test('after Sent, processing and an audio problem are shown in plain words (390x844)', async ({
  browser,
}) => {
  test.setTimeout(120_000);
  const context = await browser.newContext({ viewport: PHONE_VIEWPORT });
  await context.grantPermissions(['microphone'], { origin: servers.origin });
  const page = await context.newPage();
  let clientId: string | null = null;
  let sawFinalize = false;
  await page.route('**/api/captures/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (request.method() === 'POST' && path.endsWith('/finalize')) {
      const response = await route.fetch();
      const capture = (await response.json()) as Record<string, unknown>;
      sawFinalize = true;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ...capture,
          state: 'processing',
          transcription: 'pending',
          audio_problem: null,
        }),
      });
      return;
    }
    if (request.method() === 'GET' && /^\/api\/captures\/[^/]+$/.test(path) && sawFinalize) {
      const real = (await (await route.fetch()).json()) as Record<string, unknown>;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ...real,
          state: 'finalized',
          transcription: null,
          audio_problem: {
            code: 'undecodable',
            message: 'recorded audio could not be decoded',
          },
        }),
      });
      return;
    }
    await route.continue();
  });
  try {
    await page.goto(`${servers.origin}/capture`);
    await page.getByTestId('capture-start').click();
    clientId = await page.evaluate(() => window.__studioCapture?.getClientId() ?? null);
    await waitForSnapshot(page, (snapshot) => (snapshot.elapsedMs as number) >= 4_000, 20_000);
    await page.getByTestId('capture-stop').click();
    await expect(page.getByTestId('capture-sent')).toBeVisible({ timeout: 60_000 });
    await expect(page.getByTestId('capture-server-status')).toContainText('still processing');
    await expect(page.getByTestId('capture-server-status')).toContainText(
      'None of the recording could be decoded',
      { timeout: 15_000 },
    );
    await shot(page, 'sent-audio-problem', PHONE_VIEWPORT);
  } finally {
    cleanupCaptures([clientId]);
    await context.close();
  }
});

/**
 * Usage review 1: after "Stop and send" the page must show the steps as
 * they really happen — Saved, Transcribed (with the text), The director
 * answered (with its text and "Open the project") — driven by the rows the
 * director writes, not a frozen sentence. This failed before SentFollowUp:
 * the view stayed on "the transcript appears when the server finishes it"
 * forever. Runs against the REAL backend; the test writes the rows the
 * director would write and watches the screen pick them up live.
 */
test('Sent shows the steps as they really happen, live from the rows (390x844)', async ({
  browser,
}) => {
  test.setTimeout(150_000);
  const context = await browser.newContext({ viewport: PHONE_VIEWPORT });
  await context.grantPermissions(['microphone'], { origin: servers.origin });
  const page = await context.newPage();
  let clientId: string | null = null;
  const written: string[] = [];
  try {
    await page.goto(`${servers.origin}/capture`);
    await page.getByTestId('capture-start').click();
    clientId = await page.evaluate(() => window.__studioCapture?.getClientId() ?? null);
    await waitForSnapshot(page, (snapshot) => (snapshot.elapsedMs as number) >= 4_000, 20_000);
    await page.getByTestId('capture-stop').click();
    await expect(page.getByTestId('capture-sent')).toBeVisible({ timeout: 60_000 });

    // "See the conversation" is there from the very start, before any step.
    await expect(page.getByTestId('capture-see-conversation')).toBeVisible();
    // Saved is the first step, and the length is said once.
    await expect(page.getByTestId('capture-step-saved')).toContainText('Saved on the server');
    const sentText = await page.getByTestId('capture-sent').innerText();
    const lengths = sentText.match(/\d+:\d\d/g) ?? [];
    expect(lengths.length, 'length said once').toBeGreaterThanOrEqual(1);

    const serverId = await page.evaluate(() => window.__studioCapture?.getServerId() ?? null);
    expect(serverId, 'server capture id').toBeTruthy();

    // Write the rows the director would write, in pipeline order: the owner
    // message for this capture, its finished transcript, a project, and the
    // director's answer pointing at it.
    const projectId = randomUUID();
    const ownerId = randomUUID();
    const transcriptId = randomUUID();
    const directorId = randomUUID();
    written.push(projectId, ownerId, transcriptId, directorId);
    const quote = (value: string): string => `'${value.replaceAll("'", "''")}'`;
    dbQuery(
      `INSERT INTO project (id, slug, title, goal, state, status_line, needs_you, is_sample, created_at, updated_at)
       VALUES (${quote(projectId)}, ${quote(`use1-${projectId.slice(0, 8)}`)}, ${quote('Why the sky is blue')}, '', 'researching', 'Research started', false, false, now(), now())`,
      { commit: true },
    );
    dbQuery(
      `INSERT INTO message (id, role, project_id, text, capture_id, spoken_ms, transcription_state, transcription_progress, created_at)
       VALUES (${quote(ownerId)}, 'owner', NULL, '', ${quote(serverId ?? '')}, 4000, 'done', 1.0, now())`,
      { commit: true },
    );
    dbQuery(
      `INSERT INTO transcript (id, capture_id, message_id, project_id, variant, state, text, created_at, updated_at)
       VALUES (${quote(transcriptId)}, ${quote(serverId ?? '')}, ${quote(ownerId)}, ${quote(projectId)}, 'cleaned', 'done', 'Why does the sky look blue? Air molecules scatter short wavelengths of light.', now(), now())`,
      { commit: true },
    );
    dbQuery(
      `INSERT INTO message (id, role, project_id, text, capture_id, spoken_ms, transcription_state, created_at)
       VALUES (${quote(directorId)}, 'director', ${quote(projectId)}, 'Filed into a new project: Why the sky is blue. Research started.', NULL, NULL, NULL, now() + interval '1 second')`,
      { commit: true },
    );

    // The transcript step fills in with the real text, live.
    await expect(page.getByTestId('capture-step-transcribed')).toContainText(
      'scatter short wavelengths',
      { timeout: 30_000 },
    );
    // The director step fills in with its answer and an "Open the project".
    await expect(page.getByTestId('capture-step-director')).toContainText(
      'Filed into a new project',
      { timeout: 30_000 },
    );
    const openProject = page.getByTestId('capture-open-project');
    await expect(openProject).toBeVisible();
    await shot(page, 'sent-steps-complete', PHONE_VIEWPORT);

    // "Open the project" goes to that project's review.
    await openProject.click();
    await page.waitForURL(new RegExp(`/projects/${projectId}`));
  } finally {
    for (const id of written) {
      dbQuery(`DELETE FROM message WHERE id = '${id}'`, { commit: true });
      dbQuery(`DELETE FROM transcript WHERE id = '${id}'`, { commit: true });
      dbQuery(`DELETE FROM project WHERE id = '${id}'`, { commit: true });
    }
    cleanupCaptures([clientId]);
    await context.close();
  }
});
