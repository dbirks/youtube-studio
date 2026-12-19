/**
 * react-query data layer for the studio backend (docs/contracts/app.md).
 *
 * Every screen reads through these hooks; mutations post typed intents and
 * the server is authoritative (ADR 0005). Invalidations happen centrally in
 * api/events.ts when server-sent events arrive.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { ServerCapture } from '../capture/types';
import { ApiError, apiGet, apiPost, isNetworkFailure } from './client';
import type {
  Card,
  HomeResponse,
  MessagesResponse,
  Narration,
  NarrationTake,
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
  narration: (revisionId: string) => ['narration', revisionId] as const,
};

/* ---------- Offline-quiet querying ----------
 *
 * Going offline used to fire a burst of GET /api/home requests (the SSE
 * stream replays the event history and every event invalidates the home
 * query; while the browser is dropping the connection those refetches fail
 * instantly and stack up — 212 requests in 24 ms were observed). The query
 * layer now stays quiet without a network: while `navigator.onLine` is false
 * a query does not retry (and react-query's `online` network mode holds the
 * fetch itself), and a single refetch on reconnect brings it back — the same
 * shape as the capture uploader, which backs off exponentially and resumes on
 * the `online` event instead of hammering.
 */

/** True when the browser reports no network connection. */
export function isBrowserOffline(): boolean {
  return typeof navigator !== 'undefined' && navigator.onLine === false;
}

/** How many times a network failure is retried while online (backing off). */
const NETWORK_RETRY_MAX = 4;

/**
 * Retry policy: no retries at all while offline (the query resumes once on
 * reconnect), exponential backoff for network failures while online, and the
 * default single retry for ordinary server errors.
 */
export function offlineAwareRetry(failureCount: number, error: unknown): boolean {
  if (isBrowserOffline()) return false;
  if (isNetworkFailure(error)) return failureCount < NETWORK_RETRY_MAX;
  return failureCount < 1;
}

/**
 * Backoff between retries, mirroring the capture uploader's `backoffDelay`:
 * 500 ms doubling to a 15 s cap with equal jitter, so retries neither hammer
 * a struggling server nor synchronise across queries.
 */
export function offlineBackoffDelay(attempt: number, random: () => number = Math.random): number {
  const exponential = Math.min(15_000, 500 * 2 ** attempt);
  return Math.round(exponential / 2 + random() * (exponential / 2));
}

/**
 * Shared retry/refetch options for every read query: quiet while offline,
 * backing off like the uploader, and resuming with one refetch on reconnect.
 * Spread before a query's own options so a query can still override them
 * (for example a card uses `retry: false`).
 */
export const offlineQueryOptions = {
  retry: offlineAwareRetry,
  retryDelay: (attempt: number) => offlineBackoffDelay(attempt),
  refetchOnReconnect: true,
  networkMode: 'online' as const,
};

/* ---------- Queries ---------- */

export function useShell() {
  return useQuery({
    ...offlineQueryOptions,
    queryKey: queryKeys.shell,
    queryFn: () => apiGet<ShellResponse>('/shell'),
  });
}

export function useHome() {
  return useQuery({
    ...offlineQueryOptions,
    queryKey: queryKeys.home,
    queryFn: () => apiGet<HomeResponse>('/home'),
  });
}

export function useMessages(projectId?: string | null) {
  return useQuery({
    ...offlineQueryOptions,
    queryKey: queryKeys.messages(projectId),
    queryFn: () =>
      apiGet<MessagesResponse>('/messages', { query: { project_id: projectId ?? '' } }),
  });
}

export function useProject(projectId: string) {
  return useQuery({
    ...offlineQueryOptions,
    queryKey: queryKeys.project(projectId),
    queryFn: () => apiGet<ProjectResponse>(`/projects/${projectId}`),
    enabled: projectId.length > 0,
  });
}

export function useRevision(revisionId: string | null) {
  return useQuery({
    ...offlineQueryOptions,
    queryKey: queryKeys.revision(revisionId ?? ''),
    queryFn: () => apiGet<Revision>(`/revisions/${revisionId ?? ''}`),
    enabled: revisionId !== null && revisionId.length > 0,
  });
}

export function useCard(cardId: string) {
  return useQuery({
    ...offlineQueryOptions,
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

/**
 * Retry a voice note whose transcription failed: POST
 * /api/captures/{id}/retry answers 202 with the capture back to "queued"
 * (the note reads as pending again) and writes a durable job for the worker.
 * A 409 means the job is already queued, running or done: refetch so the
 * note shows its current state.
 */
export function useCaptureRetry() {
  const queryClient = useQueryClient();
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ['messages'] });
    void queryClient.invalidateQueries({ queryKey: queryKeys.home });
  };
  return useMutation({
    mutationFn: (captureId: string) => apiPost<ServerCapture>(`/captures/${captureId}/retry`),
    onSuccess: refresh,
    onError: refresh,
  });
}

/**
 * Stop a video that is being made: POST /api/revisions/{id}/stop answers 202
 * with the Revision and writes a durable job for the worker (the API process
 * does not run workflows). The revision keeps its in-progress state until the
 * cancel settles, then becomes failed with the plain "Stopped..." reason;
 * revision.updated events refetch the record. Pressing twice writes no
 * second job while one is still pending (server-side).
 */
export function useRevisionStop() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (revisionId: string) => apiPost<Revision>(`/revisions/${revisionId}/stop`),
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

/* ---------- Narration ---------- */

/**
 * The narration for a revision: segments with their takes and chosen take.
 * While any take is still being word-checked the query polls as a backstop;
 * the narration.updated event (api/events.ts) is the primary refetch trigger.
 */
export function useNarration(revisionId: string | null) {
  return useQuery({
    ...offlineQueryOptions,
    queryKey: queryKeys.narration(revisionId ?? ''),
    queryFn: () => apiGet<Narration>(`/revisions/${revisionId ?? ''}/narration`),
    enabled: revisionId !== null && revisionId !== '',
    refetchInterval: (query) => {
      if (isBrowserOffline()) return false;
      const narration = query.state.data;
      const checking =
        narration?.segments.some((segment) =>
          segment.takes.some((take) => take.state === 'checking'),
        ) ?? false;
      return checking ? 1_500 : false;
    },
  });
}

/** Bind a finalized narration capture to a segment (POST .../narration/takes). */
export function usePostNarrationTake() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (variables: { revisionId: string; captureId: string; segmentId: string }) =>
      apiPost<NarrationTake>(`/revisions/${variables.revisionId}/narration/takes`, {
        capture_id: variables.captureId,
        segment_id: variables.segmentId,
      }),
    onSuccess: (_take, variables) => {
      void queryClient.invalidateQueries({
        queryKey: queryKeys.narration(variables.revisionId),
      });
    },
  });
}

/** Choose a take for a segment, or null to return to synthetic (POST .../narration/choose). */
export function useChooseNarrationTake() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (variables: { revisionId: string; segmentId: string; takeId: string | null }) =>
      apiPost<Narration>(`/revisions/${variables.revisionId}/narration/choose`, {
        segment_id: variables.segmentId,
        take_id: variables.takeId,
      }),
    onSuccess: (narration, variables) => {
      queryClient.setQueryData(queryKeys.narration(variables.revisionId), narration);
    },
  });
}

/** Queue a rebuild with the chosen takes (POST .../narration/build, 202). */
export function useBuildNarration() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (revisionId: string) =>
      apiPost<RevisionSummary>(`/revisions/${revisionId}/narration/build`),
    onSuccess: (_revision, revisionId) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.narration(revisionId) });
      void queryClient.invalidateQueries({ queryKey: ['project'] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.home });
    },
  });
}
