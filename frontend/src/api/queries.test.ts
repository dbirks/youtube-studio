import { afterEach, describe, expect, it } from 'vitest';
import { ApiError } from './client';
import {
  isBrowserOffline,
  offlineAwareRetry,
  offlineBackoffDelay,
  offlineQueryOptions,
} from './queries';

/**
 * The query layer stays quiet without a network (ui-compare2 item 1): while
 * `navigator.onLine` is false a query does not retry, and it backs off like
 * the capture uploader instead of hammering. These tests pin that behaviour.
 */

/** jsdom reports online by default; flip it for the offline cases. */
function setOnline(value: boolean): void {
  Object.defineProperty(navigator, 'onLine', { configurable: true, value });
}

afterEach(() => {
  setOnline(true);
});

function networkFailure(): ApiError {
  return new ApiError('network_error', 'The request never reached the server.', 0);
}

function serverError(): ApiError {
  return new ApiError('internal', 'The server answered 500.', 500);
}

describe('isBrowserOffline', () => {
  it('is true only when the browser reports no connection', () => {
    setOnline(true);
    expect(isBrowserOffline()).toBe(false);
    setOnline(false);
    expect(isBrowserOffline()).toBe(true);
  });
});

describe('offlineAwareRetry', () => {
  it('never retries while offline, whatever the error', () => {
    setOnline(false);
    expect(offlineAwareRetry(0, networkFailure())).toBe(false);
    expect(offlineAwareRetry(3, networkFailure())).toBe(false);
    expect(offlineAwareRetry(0, serverError())).toBe(false);
  });

  it('backs off over several attempts for network failures while online', () => {
    setOnline(true);
    expect(offlineAwareRetry(0, networkFailure())).toBe(true);
    expect(offlineAwareRetry(1, networkFailure())).toBe(true);
    expect(offlineAwareRetry(3, networkFailure())).toBe(true);
    // Bounded: after the cap the query gives up until the next trigger.
    expect(offlineAwareRetry(4, networkFailure())).toBe(false);
  });

  it('retries an ordinary server error only once while online', () => {
    setOnline(true);
    expect(offlineAwareRetry(0, serverError())).toBe(true);
    expect(offlineAwareRetry(1, serverError())).toBe(false);
  });
});

describe('offlineBackoffDelay', () => {
  it('doubles from 500 ms with equal jitter, mirroring the uploader', () => {
    // random() === 0 yields the floor (half the exponential), 1 the ceiling.
    expect(offlineBackoffDelay(0, () => 0)).toBe(250);
    expect(offlineBackoffDelay(0, () => 1)).toBe(500);
    expect(offlineBackoffDelay(1, () => 0)).toBe(500);
    expect(offlineBackoffDelay(1, () => 1)).toBe(1000);
    expect(offlineBackoffDelay(2, () => 0.5)).toBe(1500);
  });

  it('caps at 15 s no matter how many attempts have failed', () => {
    expect(offlineBackoffDelay(10, () => 1)).toBe(15_000);
    expect(offlineBackoffDelay(50, () => 1)).toBe(15_000);
  });
});

describe('offlineQueryOptions', () => {
  it('holds fetches while offline and resumes once on reconnect', () => {
    expect(offlineQueryOptions.networkMode).toBe('online');
    expect(offlineQueryOptions.refetchOnReconnect).toBe(true);
    expect(offlineQueryOptions.retry).toBe(offlineAwareRetry);
  });
});
