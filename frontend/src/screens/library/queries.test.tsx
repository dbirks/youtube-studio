/**
 * Unit tests for the library query hook: the search is debounced by the
 * screen, and a query change must cancel the previous in-flight request
 * (its AbortSignal fires), so a slow old answer can never replace a new one.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useLibrary } from './queries';

/** Set per test; the module-level wrapper reads it (biome: no component
 *  factories inside functions). */
let testClient: QueryClient;

function Wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={testClient}>{children}</QueryClientProvider>;
}

function newClient(): QueryClient {
  return new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
}

describe('useLibrary', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('cancels the in-flight request when the query changes', async () => {
    const aborted: (string | null)[] = [];
    vi.stubGlobal(
      'fetch',
      (url: string, init?: RequestInit) =>
        new Promise((_resolve, reject) => {
          const q = new URL(url).searchParams.get('q');
          const signal = init?.signal;
          if (signal !== undefined && signal !== null) {
            signal.addEventListener('abort', () => {
              aborted.push(q);
              reject(new DOMException('The operation was aborted.', 'AbortError'));
            });
          }
          // Otherwise the promise never settles: a slow server.
        }),
    );
    testClient = newClient();
    const { rerender } = renderHook(({ q }) => useLibrary(q, 'all'), {
      initialProps: { q: 'page' },
      wrapper: Wrapper,
    });

    // Let the first request go out (it stays in flight forever).
    await vi.waitFor(() => {
      const cache = testClient.getQueryCache().find({ queryKey: ['library', 'page', 'all'] });
      expect(cache?.state.fetchStatus).toBe('fetching');
    });

    rerender({ q: 'paged' });

    // The old request's signal must abort; the new query starts fetching.
    await vi.waitFor(() => expect(aborted).toContain('page'));
    await vi.waitFor(() => {
      const cache = testClient.getQueryCache().find({ queryKey: ['library', 'paged', 'all'] });
      expect(cache?.state.fetchStatus).toBe('fetching');
    });
  });

  it('returns the response for the current query', async () => {
    const body = { projects: [], hits: [] };
    vi.stubGlobal(
      'fetch',
      async () =>
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
    );
    testClient = newClient();
    const { result } = renderHook(() => useLibrary('paged', 'all'), {
      wrapper: Wrapper,
    });
    await vi.waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual(body);
  });
});
