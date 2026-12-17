/**
 * Publishing queries (docs/contracts/app.md, GET /api/publishing).
 * `publish.updated` events refresh the list so uploads move through their
 * states while the page is open.
 */

import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect } from 'react';
import { apiGet } from '../../api/client';
import { onStudioEvents } from '../../api/events';
import type { PublishingResponse } from './types';

export const publishingQueryKeys = {
  list: () => ['publishing'] as const,
};

export function usePublishing() {
  return useQuery({
    queryKey: publishingQueryKeys.list(),
    queryFn: () => apiGet<PublishingResponse>('/publishing'),
    retry: false,
  });
}

export function usePublishingEvents(): void {
  const queryClient = useQueryClient();
  useEffect(
    () =>
      onStudioEvents((event) => {
        if (event.name !== 'publish.updated') return;
        void queryClient.invalidateQueries({ queryKey: publishingQueryKeys.list() });
      }),
    [queryClient],
  );
}
