import { defineConfig } from '@playwright/test';
import { BASE_URL, DESKTOP_VIEWPORT, PHONE_VIEWPORT } from './e2e/constants';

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
    },
    {
      name: 'phone',
      use: { viewport: PHONE_VIEWPORT },
    },
  ],
  webServer: {
    command: 'pnpm exec vite preview --host 127.0.0.1 --port 4173 --strictPort',
    url: BASE_URL,
    reuseExistingServer: true,
    timeout: 60_000,
  },
});
