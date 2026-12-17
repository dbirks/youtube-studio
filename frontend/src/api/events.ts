/**
 * Server-sent events (docs/contracts/app.md "Events").
 *
 * One EventSource, reconnecting with `?after={lastSeq}` so no event is missed
 * across a drop. Each event invalidates only the query keys it can change;
 * screens refetch and the backend stays authoritative.
 *
 * The stream is started once per page (from useShellData, which the shell
 * always mounts) and stops when its caller stops. In environments without
 * EventSource (unit tests) the stream is skipped and the listener bus still
 * works for direct notifications.
 */

import type { QueryClient } from '@tanstack/react-query';
import { queryKeys } from './queries';
import type { StudioEvent, StudioEventName } from './types';

const LAST_SEQ_STORAGE_KEY = 'studio.lastEventSeq';
const MAX_BACKOFF_MS = 15_000;

type Listener = (event: StudioEvent) => void;

const listeners = new Set<Listener>();

/** Subscribe to every decoded studio event. Returns an unsubscribe. */
export function onStudioEvents(listener: Listener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function notify(event: StudioEvent): void {
  for (const listener of [...listeners]) {
    listener(event);
  }
}

/**
 * Invalidate exactly what an event can change. Prefix keys (['messages'],
 * ['project']) match every id under them; id-bearing keys match one query.
 */
export function invalidateForEvent(queryClient: QueryClient, event: StudioEvent): void {
  const projectId = event.project_id ?? null;
  switch (event.name) {
    case 'message.created':
    case 'message.updated':
      void queryClient.invalidateQueries({ queryKey: ['messages'] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.home });
      break;
    case 'project.updated':
      void queryClient.invalidateQueries({ queryKey: queryKeys.home });
      void queryClient.invalidateQueries({ queryKey: queryKeys.shell });
      if (projectId) void queryClient.invalidateQueries({ queryKey: queryKeys.project(projectId) });
      break;
    case 'task.updated':
      void queryClient.invalidateQueries({ queryKey: queryKeys.home });
      void queryClient.invalidateQueries({ queryKey: queryKeys.shell });
      if (projectId) void queryClient.invalidateQueries({ queryKey: queryKeys.project(projectId) });
      break;
    case 'revision.updated':
      void queryClient.invalidateQueries({ queryKey: queryKeys.home });
      if (event.id) void queryClient.invalidateQueries({ queryKey: queryKeys.revision(event.id) });
      if (projectId) void queryClient.invalidateQueries({ queryKey: queryKeys.project(projectId) });
      break;
    case 'card.updated':
      void queryClient.invalidateQueries({ queryKey: queryKeys.home });
      void queryClient.invalidateQueries({ queryKey: ['messages'] });
      if (event.id) void queryClient.invalidateQueries({ queryKey: queryKeys.card(event.id) });
      if (projectId) void queryClient.invalidateQueries({ queryKey: queryKeys.project(projectId) });
      break;
    case 'capture.updated':
      void queryClient.invalidateQueries({ queryKey: queryKeys.home });
      void queryClient.invalidateQueries({ queryKey: ['messages'] });
      break;
    case 'publish.updated':
      if (projectId) void queryClient.invalidateQueries({ queryKey: queryKeys.project(projectId) });
      break;
    case 'narration.updated':
      // A take was posted, checked or chosen; the narration screen refetches.
      void queryClient.invalidateQueries({ queryKey: ['narration'] });
      if (projectId) void queryClient.invalidateQueries({ queryKey: queryKeys.project(projectId) });
      break;
  }
}

/* ---------- Event stream singleton ---------- */

let streamStop: (() => void) | null = null;

function readLastSeq(): number {
  try {
    const raw = window.sessionStorage.getItem(LAST_SEQ_STORAGE_KEY);
    const parsed = raw === null ? 0 : Number.parseInt(raw, 10);
    return Number.isFinite(parsed) && parsed > 0 ? parsed : 0;
  } catch {
    return 0;
  }
}

function writeLastSeq(seq: number): void {
  try {
    window.sessionStorage.setItem(LAST_SEQ_STORAGE_KEY, String(seq));
  } catch {
    // Private mode or no storage: reconnects still resume from memory.
  }
}

interface EventEnvelope {
  type?: string;
  name?: string;
  value?: { seq?: unknown; project_id?: unknown; id?: unknown };
}

function decodeEvent(data: string): StudioEvent | null {
  let parsed: EventEnvelope;
  try {
    parsed = JSON.parse(data) as EventEnvelope;
  } catch {
    return null;
  }
  if (parsed.type !== 'CUSTOM' || typeof parsed.name !== 'string') return null;
  const value = parsed.value ?? {};
  if (typeof value.seq !== 'number') return null;
  const known: StudioEventName[] = [
    'message.created',
    'message.updated',
    'project.updated',
    'task.updated',
    'revision.updated',
    'card.updated',
    'capture.updated',
    'publish.updated',
    'narration.updated',
  ];
  if (!known.includes(parsed.name as StudioEventName)) return null;
  return {
    seq: value.seq,
    name: parsed.name as StudioEventName,
    project_id: typeof value.project_id === 'string' ? value.project_id : null,
    id: typeof value.id === 'string' ? value.id : undefined,
  };
}

/**
 * Start the shared event stream against `queryClient`. Returns a stop
 * function; calling start twice returns the same handle. Safe to call in
 * environments without EventSource (returns a no-op stop).
 */
export function startEventStream(queryClient: QueryClient): () => void {
  if (streamStop) return streamStop;
  if (typeof window === 'undefined' || typeof window.EventSource !== 'function') {
    return () => {};
  }

  let lastSeq = readLastSeq();
  let attempts = 0;
  let source: EventSource | null = null;
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  let stopped = false;

  const connect = (): void => {
    if (stopped) return;
    const url = `/api/events?after=${lastSeq}`;
    const eventSource = new window.EventSource(url);
    source = eventSource;
    eventSource.onopen = () => {
      attempts = 0;
    };
    eventSource.onmessage = (message: MessageEvent<string>) => {
      const event = decodeEvent(message.data);
      if (!event) return;
      lastSeq = Math.max(lastSeq, event.seq);
      writeLastSeq(lastSeq);
      invalidateForEvent(queryClient, event);
      notify(event);
    };
    eventSource.onerror = () => {
      eventSource.close();
      if (source === eventSource) source = null;
      if (stopped) return;
      // Manual reconnect so the next connection carries ?after={lastSeq}.
      const delay = Math.min(1000 * 2 ** attempts, MAX_BACKOFF_MS);
      attempts += 1;
      reconnectTimer = setTimeout(connect, delay);
    };
  };

  connect();

  streamStop = () => {
    stopped = true;
    if (reconnectTimer !== null) clearTimeout(reconnectTimer);
    source?.close();
    source = null;
    streamStop = null;
  };
  return streamStop;
}

/** Test seam: drop the singleton so a fresh stream can be started. */
export function stopEventStreamForTest(): void {
  streamStop?.();
}
