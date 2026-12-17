/**
 * react-query data layer for the studio backend (docs/contracts/app.md).
 *
 * Every screen reads through these hooks; mutations post typed intents and
 * the server is authoritative (ADR 0005). Invalidations happen centrally in
 * api/events.ts when server-sent events arrive.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ApiError, apiGet, apiPost } from './client';
import type {
  Card,
  HomeResponse,
  MessagesResponse,
  ProjectResponse,
  Revision,
  RevisionSummary,
  ShellResponse,
  Task,
} from './types';

export const queryKeys = {
  shell: ['shell'] as const,
  home: ['home'] as const,
  messages: (projectId?: string | null) => ['messages', projectId ?? null] as const,
  project: (projectId: string) => ['project', projectId] as const,
  revision: (revisionId: string) => ['revision', revisionId] as const,
  card: (cardId: string) => ['card', cardId] as const,
};

/* ---------- Queries ---------- */

export function useShell() {
  return useQuery({
    queryKey: queryKeys.shell,
    queryFn: () => apiGet<ShellResponse>('/shell'),
  });
}

export function useHome() {
  return useQuery({
    queryKey: queryKeys.home,
    queryFn: () => apiGet<HomeResponse>('/home'),
  });
}

export function useMessages(projectId?: string | null) {
  return useQuery({
    queryKey: queryKeys.messages(projectId),
    queryFn: () =>
      apiGet<MessagesResponse>('/messages', { query: { project_id: projectId ?? '' } }),
  });
}

export function useProject(projectId: string) {
  return useQuery({
    queryKey: queryKeys.project(projectId),
    queryFn: () => apiGet<ProjectResponse>(`/projects/${projectId}`),
    enabled: projectId.length > 0,
  });
}

export function useRevision(revisionId: string | null) {
  return useQuery({
    queryKey: queryKeys.revision(revisionId ?? ''),
    queryFn: () => apiGet<Revision>(`/revisions/${revisionId ?? ''}`),
    enabled: revisionId !== null && revisionId.length > 0,
  });
}

export function useCard(cardId: string) {
  return useQuery({
    queryKey: queryKeys.card(cardId),
    queryFn: () => apiGet<Card>(`/cards/${cardId}`),
    enabled: cardId.length > 0,
    retry: false,
  });
}

/* ---------- Mutations ---------- */

export interface CardActionArgs {
  cardId: string;
  intent: string;
  args?: Record<string, unknown>;
}

/**
 * POST /api/cards/{id}/actions {intent, args}. The server checks the intent
 * against the card's kind and state; a mismatch is a 409 `stale_card`, which
 * callers surface and recover from by refetching the card.
 */
export function useCardAction() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ cardId, intent, args }: CardActionArgs) =>
      apiPost<Card>(`/cards/${cardId}/actions`, { intent, ...(args ? { args } : {}) }),
    onSuccess: (card) => {
      queryClient.setQueryData(queryKeys.card(card.id), card);
      void queryClient.invalidateQueries({ queryKey: queryKeys.home });
      void queryClient.invalidateQueries({ queryKey: ['messages'] });
    },
    onError: (_error, variables) => {
      // A 409 stale_card means the server moved on: refetch the card so the
      // UI shows its current state (CardView also renders the notice).
      void queryClient.invalidateQueries({ queryKey: queryKeys.card(variables.cardId) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.home });
      void queryClient.invalidateQueries({ queryKey: ['messages'] });
    },
  });
}

export function useTaskStop() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (taskId: string) => apiPost<Task>(`/tasks/${taskId}/stop`),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.home });
      void queryClient.invalidateQueries({ queryKey: ['project'] });
    },
  });
}

export function useTaskRetry() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (taskId: string) => apiPost<Task>(`/tasks/${taskId}/retry`),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.home });
      void queryClient.invalidateQueries({ queryKey: ['project'] });
    },
  });
}

/**
 * Retry a failed revision: POST /api/revisions/{id}/retry (contract v1,
 * 2026-12-16) answers 202 with a RevisionSummary that continues from the
 * saved work. The full record is refetched so the review screen never holds
 * a summary where a Revision belongs.
 */
export function useRevisionRetry() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (revisionId: string) => apiPost<RevisionSummary>(`/revisions/${revisionId}/retry`),
    onSuccess: (_revision, revisionId) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.revision(revisionId) });
      void queryClient.invalidateQueries({ queryKey: ['project'] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.home });
    },
  });
}

/** True when an error from a card action means the card moved on. */
export function isStaleCardError(error: unknown): boolean {
  return error instanceof ApiError && error.code === 'stale_card' && error.status === 409;
}
