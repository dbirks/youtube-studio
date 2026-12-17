/**
 * Versions queries (docs/contracts/app.md).
 *
 * POST /api/revisions/{id}/restore { as: "revision" | "branch" } answers 201
 * with a RevisionSummary that shares the same files; nothing is overwritten.
 * After a restore the project refetch brings the new revision into the list.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { apiPost } from '../../api/client';
import { queryKeys } from '../../api/queries';
import type { RevisionSummary } from '../../api/types';

export interface RestoreArgs {
  revisionId: string;
  as: 'revision' | 'branch';
}

export function useRestoreRevision(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ revisionId, as }: RestoreArgs) =>
      apiPost<RevisionSummary>(`/revisions/${revisionId}/restore`, { as }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.project(projectId) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.home });
    },
  });
}
