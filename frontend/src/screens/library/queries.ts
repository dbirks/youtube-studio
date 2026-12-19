/**
 * Library queries (docs/contracts/app.md, GET /api/library?q=&filter=).
 *
 * The screen debounces the search input (250 ms). When the debounced query
 * changes, the previous in-flight request is cancelled explicitly: queryFn
 * receives an AbortSignal (passed through to fetch) and this hook cancels
 * the superseded query key, so a slow old answer can never arrive after —
 * or instead of — the new one.
 */

import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef } from 'react';
import { apiGet } from '../../api/client';
import { offlineQueryOptions } from '../../api/queries';
import type { LibraryFilter, LibraryResponse } from './types';

export const queryKeys = {
  library: (q: string, filter: LibraryFilter) => ['library', q, filter] as const,
};

export function useLibrary(q: string, filter: LibraryFilter) {
  const queryClient = useQueryClient();
  const previousRef = useRef<{ q: string; filter: LibraryFilter } | null>(null);

  const query = useQuery({
    ...offlineQueryOptions,
    queryKey: queryKeys.library(q, filter),
    queryFn: ({ signal }) => apiGet<LibraryResponse>('/library', { query: { q, filter }, signal }),
    // Keep the previous results while the new query loads: the search box
    // stays on screen and types continuously instead of flashing a loading
    // state between keystroke bursts. Only the very first load is pending.
    placeholderData: keepPreviousData,
    retry: false,
  });

  // Cancel the superseded request whenever the query changes. Only the
  // previous key's in-flight request aborts; the new one is untouched.
  useEffect(() => {
    const previous = previousRef.current;
    if (previous !== null && (previous.q !== q || previous.filter !== filter)) {
      void queryClient.cancelQueries({ queryKey: queryKeys.library(previous.q, previous.filter) });
    }
    previousRef.current = { q, filter };
  }, [q, filter, queryClient]);

  return query;
}
