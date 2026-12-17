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
import type {
  GuidanceResponse,
  SettingResponse,
  SettingSectionName,
  VoicesResponse,
} from './types';

export const settingsQueryKeys = {
  section: (section: string) => ['settings', section] as const,
  guidance: () => ['guidance'] as const,
};

export const voicesQueryKeys = {
  list: () => ['voices', 'list'] as const,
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

/** GET /api/voices: the models and voices the inference server offers. */
export function useVoices() {
  return useQuery({
    queryKey: voicesQueryKeys.list(),
    queryFn: () => apiGet<VoicesResponse>('/voices'),
    retry: false,
  });
}

/** POST /api/voices/default: only a listed voice can become the default. */
export function useMakeDefaultVoice() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (voice: { model: string; voice: string }) =>
      apiPost<SettingResponse>('/voices/default', voice),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: voicesQueryKeys.list() });
      void queryClient.invalidateQueries({
        queryKey: settingsQueryKeys.section('voices'),
      });
    },
  });
}

/** Sample playback URL; the server synthesizes once and stores it. */
export function voiceSampleUrl(model: string, voice: string): string {
  const params = new URLSearchParams({ model, voice });
  return `/api/voices/sample?${params.toString()}`;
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
