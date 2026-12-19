import { defineConfig } from '@playwright/test';
import { ensureCaptureAudio } from './e2e/capture-audio';
import { BASE_URL, DESKTOP_VIEWPORT, PHONE_VIEWPORT } from './e2e/constants';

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
        testMatch: /capture-(recording|recovery|context|layout|offline)\.spec\.ts/,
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
    // another tree or an old build is never reused.
    command: 'pnpm build && pnpm exec vite preview --host 127.0.0.1 --port 4173 --strictPort',
    url: BASE_URL,
    reuseExistingServer: false,
    timeout: 180_000,
  },
});
