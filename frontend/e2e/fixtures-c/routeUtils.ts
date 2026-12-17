/** Shared route-response helpers for the e2e fixtures. */

import type { Route } from '@playwright/test';

export const sleep = (ms: number): Promise<void> =>
  new Promise((resolveSleep) => setTimeout(resolveSleep, ms));

export function json(route: Route, body: unknown, status = 200): Promise<void> {
  return route.fulfill({
    status,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export function error(route: Route, code: string, message: string, status: number): Promise<void> {
  return json(route, { error: { code, message } }, status);
}
