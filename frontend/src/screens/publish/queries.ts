/**
 * Publish queries and mutations (docs/contracts/app.md).
 *
 * - GET  /api/revisions/{id}/publish      → PublishPage
 * - PUT  /api/revisions/{id}/publish      → PublishPage (changing fields
 *   clears the approval server-side)
 * - POST /api/revisions/{id}/approve      → PublishPage; 409 intent_changed
 *   when the digest sent is not the current one
 * - POST /api/revisions/{id}/publish/resume → PublishPage
 *
 * `publish.updated` events (docs/contracts/app.md "Events") invalidate the
 * page and the publishing list so both stay current while work runs.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect } from 'react';
import { apiGet, apiPost, apiRequest } from '../../api/client';
import { onStudioEvents } from '../../api/events';
import type { PublishFields, PublishPage } from './types';

export const publishQueryKeys = {
  page: (revisionId: string) => ['publish', revisionId] as const,
  publishing: () => ['publishing'] as const,
};

export function usePublishPage(revisionId: string | null) {
  return useQuery({
    queryKey: publishQueryKeys.page(revisionId ?? ''),
    queryFn: () => apiGet<PublishPage>(`/revisions/${revisionId ?? ''}/publish`),
    enabled: revisionId !== null && revisionId.length > 0,
    retry: false,
  });
}

/** PUT fields; the server answers with the page carrying the new digest. */
export function useSavePublishFields(revisionId: string) {
  return useMutation({
    mutationFn: (fields: PublishFields) =>
      apiRequest<PublishPage>(`/revisions/${revisionId}/publish`, {
        method: 'PUT',
        body: JSON.stringify({ fields }),
        headers: { 'Content-Type': 'application/json' },
      }),
  });
}

/** POST the on-screen digest; 409 intent_changed means "check it again". */
export function useApprovePublish(revisionId: string) {
  return useMutation({
    mutationFn: (intentDigest: string) =>
      apiPost<PublishPage>(`/revisions/${revisionId}/approve`, { intent_digest: intentDigest }),
  });
}

export function useResumePublish(revisionId: string) {
  return useMutation({
    mutationFn: () => apiPost<PublishPage>(`/revisions/${revisionId}/publish/resume`),
  });
}

/** Keep the page and the publishing list fresh on publish events. */
export function usePublishEvents(projectId: string | null): void {
  const queryClient = useQueryClient();
  useEffect(
    () =>
      onStudioEvents((event) => {
        if (event.name !== 'publish.updated') return;
        const matches =
          (projectId !== null && event.project_id === projectId) ||
          event.project_id === null ||
          event.project_id === undefined;
        if (!matches) return;
        void queryClient.invalidateQueries({ queryKey: ['publish'] });
        void queryClient.invalidateQueries({ queryKey: publishQueryKeys.publishing() });
      }),
    [queryClient, projectId],
  );
}
