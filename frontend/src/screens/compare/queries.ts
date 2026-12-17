/**
 * Compare queries (docs/contracts/app.md).
 *
 * POST /api/projects/{id}/combine { visuals_revision_id,
 * script_revision_id, note? } answers 202 with a RevisionSummary: a new
 * revision that takes the visuals from one revision and the explanation and
 * script from the other. Both originals are never changed.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { apiPost } from '../../api/client';
import { queryKeys } from '../../api/queries';
import type { RevisionSummary } from '../../api/types';

export interface CombineArgs {
  visuals_revision_id: string;
  script_revision_id: string;
}

export function useCombine(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (args: CombineArgs) =>
      apiPost<RevisionSummary>(`/projects/${projectId}/combine`, args),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.project(projectId) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.home });
    },
  });
}
