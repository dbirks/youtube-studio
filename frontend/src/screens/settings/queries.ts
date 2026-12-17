/**
 * Settings queries and mutations (docs/contracts/app.md).
 *
 * - GET/PUT /api/settings/{section} — secrets only ever arrive as
 *   { configured: boolean }; the PUT body carries { data } only.
 * - GET /api/guidance and the four proposal actions
 *   (accept | reject | edit | project_only), which answer with the updated
 *   proposal and the version it became.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiGet, apiPost, apiRequest } from '../../api/client';
import type { GuidanceResponse, SettingResponse, SettingSectionName } from './types';

export const settingsQueryKeys = {
  section: (section: string) => ['settings', section] as const,
  guidance: () => ['guidance'] as const,
};

export function useSetting(section: SettingSectionName | null) {
  return useQuery({
    queryKey: settingsQueryKeys.section(section ?? ''),
    queryFn: () => apiGet<SettingResponse>(`/settings/${section ?? ''}`),
    enabled: section !== null,
    retry: false,
  });
}

export function useSaveSetting(section: SettingSectionName) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (data: Record<string, unknown>) =>
      apiRequest<SettingResponse>(`/settings/${section}`, {
        method: 'PUT',
        body: JSON.stringify({ data }),
        headers: { 'Content-Type': 'application/json' },
      }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: settingsQueryKeys.section(section) });
    },
  });
}

export function useGuidance() {
  return useQuery({
    queryKey: settingsQueryKeys.guidance(),
    queryFn: () => apiGet<GuidanceResponse>('/guidance'),
    retry: false,
  });
}

function useGuidanceAction(action: 'accept' | 'reject' | 'project_only') {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (proposalId: string) => apiPost(`/guidance/proposals/${proposalId}/${action}`),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: settingsQueryKeys.guidance() });
    },
  });
}

export function useAcceptProposal() {
  return useGuidanceAction('accept');
}

export function useRejectProposal() {
  return useGuidanceAction('reject');
}

export function useProjectOnlyProposal() {
  return useGuidanceAction('project_only');
}

export function useEditProposal() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: {
      proposalId: string;
      title: string;
      diff_text: string;
      proposed_content: Record<string, unknown>;
    }) =>
      apiPost(`/guidance/proposals/${body.proposalId}/edit`, {
        title: body.title,
        diff_text: body.diff_text,
        proposed_content: body.proposed_content,
        apply: true,
      }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: settingsQueryKeys.guidance() });
    },
  });
}
