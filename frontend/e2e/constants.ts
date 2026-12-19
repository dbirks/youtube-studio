/**
 * Base URL of this run's preview server. playwright.config.ts resolves the
 * port — E2E_PORT when set, otherwise a free port picked once per run with
 * node net listen(0) — and exports it through the environment before the
 * workers fork, so every spec of the run agrees on it. The fallback only
 * applies when the constants are loaded outside a Playwright run.
 */
export const BASE_URL = `http://127.0.0.1:${process.env.E2E_PORT ?? '4173'}`;

export const DESKTOP_VIEWPORT = { width: 1440, height: 900 };
export const PHONE_VIEWPORT = { width: 390, height: 844 };

export const ROUTES = [
  '/',
  '/capture',
  '/projects/p1/review',
  '/projects/p1/compare',
  '/projects/p1/versions',
  '/projects/p1/narrate',
  '/projects/p1/publish',
  '/library',
  '/publishing',
  '/settings',
  '/settings/guidance',
  '/conversation',
] as const;

export const NOT_FOUND_ROUTE = '/definitely-not-a-route';
