import { execFileSync } from 'node:child_process';
import { defineConfig } from '@playwright/test';
import { ensureCaptureAudio } from './e2e/capture-audio';
import { DESKTOP_VIEWPORT, PHONE_VIEWPORT } from './e2e/constants';

/**
 * The preview port of this run. E2E_PORT wins; otherwise the config picks a
 * free port once (node net listen(0)) and exports it through the environment,
 * so the webServer and every spec agree on it — e2e/constants.ts reads
 * E2E_PORT when the workers load it. Two runs on one machine (two shells, two
 * checkouts) then never fight over a fixed 4173.
 */
function pickFreePort(): number {
  const script = [
    'const net = require("node:net");',
    'const server = net.createServer();',
    'server.listen(0, "127.0.0.1", () => {',
    '  const address = server.address();',
    '  server.close(() => process.stdout.write(String(address.port)));',
    '});',
  ].join('\n');
  const out = execFileSync('node', ['-e', script], { encoding: 'utf8', timeout: 15_000 });
  return Number(out.trim());
}

const envPort = Number(process.env.E2E_PORT);
const port = Number.isInteger(envPort) && envPort > 0 ? envPort : pickFreePort();
// The workers fork after the config loads, so they inherit the port.
process.env.E2E_PORT = String(port);
const BASE_URL = `http://127.0.0.1:${String(port)}`;

// Fake-audio fixtures for the capture projects (generated into out/ once).
// If ffmpeg is missing, the capture projects fail loudly at runtime while the
// rest of the suite still runs.
let captureAudio: { silence: string; speech: string } | null = null;
try {
  captureAudio = ensureCaptureAudio();
} catch {
  captureAudio = null;
}

const fakeAudioArgs = (file: string) => [
  '--use-fake-device-for-media-stream',
  '--use-fake-ui-for-media-stream',
  `--use-file-for-fake-audio-capture=${file}`,
  '--autoplay-policy=no-user-gesture-required',
];

const captureProjects = captureAudio
  ? [
      {
        name: 'capture-silence',
        testMatch: /capture-silence\.spec\.ts/,
        use: {
          viewport: DESKTOP_VIEWPORT,
          launchOptions: { args: fakeAudioArgs(captureAudio.silence) },
        },
      },
      {
        name: 'capture-speech',
        testMatch: /capture-(recording|recovery|context|layout|offline|discard)\.spec\.ts/,
        use: {
          viewport: DESKTOP_VIEWPORT,
          launchOptions: { args: fakeAudioArgs(captureAudio.speech) },
        },
      },
      {
        // Talk-while-you-watch on the real seeded server with a fake
        // microphone clip (handoff acceptance check 4).
        name: 'review-voice',
        testMatch: /review-voice\.spec\.ts/,
        use: {
          viewport: DESKTOP_VIEWPORT,
          launchOptions: { args: fakeAudioArgs(captureAudio.speech) },
        },
      },
    ]
  : [];

export default defineConfig({
  testDir: './e2e',
  fullyParallel: true,
  reporter: [['list']],
  // Per-run databases: created and migrated here before the workers fork,
  // dropped after the last one (e2e/real-db.ts).
  globalSetup: './e2e/global-setup.ts',
  globalTeardown: './e2e/global-teardown.ts',
  use: {
    baseURL: BASE_URL,
    viewport: DESKTOP_VIEWPORT,
  },
  projects: [
    {
      name: 'desktop',
      use: { viewport: DESKTOP_VIEWPORT },
      testIgnore: [/capture-/, /review-voice/],
    },
    {
      name: 'phone',
      use: { viewport: PHONE_VIEWPORT },
      testIgnore: [/capture-/, /review-voice/],
    },
    ...captureProjects,
  ],
  webServer: {
    // Build before previewing: the suite must never run against a stale
    // dist/ (a screens change once landed with three specs failing against
    // an old build). reuseExistingServer stays false so a server from
    // another tree or an old build is never reused; the port is this run's
    // own (E2E_PORT or a free port picked above), never a shared 4173.
    command: `pnpm build && pnpm exec vite preview --host 127.0.0.1 --port ${String(port)} --strictPort`,
    url: BASE_URL,
    reuseExistingServer: false,
    timeout: 180_000,
  },
});
