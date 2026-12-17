/**
 * Shell data: running-task count, active projects and the Home badge.
 *
 * The backend is authoritative (ADR 0005); this hook reads GET /api/shell and
 * keeps it fresh when server-sent events arrive. It deliberately avoids
 * useQuery/useQueryClient so the shell renders (and stays testable) even
 * without a QueryClientProvider: when a client is present the fetched payload
 * is mirrored into its cache, and the shared event stream is started here
 * because the shell always mounts.
 */

import { QueryClientContext } from '@tanstack/react-query';
import { useContext, useEffect, useState } from 'react';
import { apiGet } from '../api/client';
import { onStudioEvents, startEventStream } from '../api/events';
import { queryKeys } from '../api/queries';
import type { ActivityItem, ShellResponse, StudioEvent } from '../api/types';

export interface RunningTask {
  id: string;
  goal: string;
  projectName: string;
  state: 'queued' | 'running' | 'stopped' | 'failed';
  /** 0–100 when the backend reports progress. */
  progress?: number;
}

export interface ActiveProject {
  id: string;
  name: string;
  /** One-line state, e.g. "4 candidates ready" or "A question for you". */
  state: string;
  /** True when the state needs David (badge + needs-you colour). */
  needsYou: boolean;
  /**
   * True when the project has (or is making) a finished video: state ready
   * or producing, or a suggested revision. The project link opens the
   * research page while this is false — there is nothing to review yet.
   */
  hasVideo: boolean;
}

export interface ShellData {
  runningTasks: RunningTask[];
  activeProjects: ActiveProject[];
  /** Count shown as the Home badge: items that need David. */
  needsYouCount: number;
  /**
   * The single "what is running" list (GET /api/shell `activity`). The
   * header pill, the Home panel and the sidebar all read this, so the three
   * counts cannot disagree (owner observation 2).
   */
  activity: ActivityItem[];
}

const EMPTY: ShellData = {
  runningTasks: [],
  activeProjects: [],
  needsYouCount: 0,
  activity: [],
};

/** Event names that can change the badge, the active project list or the
 * activity list (tasks, transcription and project phase all feed it). */
const SHELL_EVENTS = new Set([
  'task.updated',
  'project.updated',
  'message.created',
  'message.updated',
  'capture.updated',
]);

function toShellData(response: ShellResponse | null | undefined): ShellData {
  if (!response) return EMPTY;
  const activeProjects = (response.active_projects ?? []).map((project) => ({
    id: project.id,
    name: project.title,
    state: project.status_line,
    needsYou: project.needs_you,
    hasVideo:
      project.state === 'ready' ||
      project.state === 'producing' ||
      (project.suggested_revision_id !== null && project.suggested_revision_id !== undefined),
  }));
  // The backend reports the single activity list; fixtures written before
  // the field existed fall back to the bare task count.
  const activity = response.activity ?? [];
  const runningCount =
    response.activity !== undefined ? activity.length : Math.max(0, response.running_tasks ?? 0);
  const runningTasks: RunningTask[] =
    response.activity !== undefined
      ? activity.map((item) => ({
          id: item.id,
          goal: item.label,
          projectName: item.project_title ?? '',
          state: item.state === 'queued' ? ('queued' as const) : ('running' as const),
          progress: item.progress === null ? undefined : Math.round(item.progress * 100),
        }))
      : Array.from({ length: runningCount }, (_unused, index) => ({
          id: `shell-running-${index}`,
          goal: '',
          projectName: '',
          state: 'running' as const,
        }));
  return { runningTasks, activeProjects, needsYouCount: response.badge ?? 0, activity };
}

export function useShellData(): ShellData {
  const client = useContext(QueryClientContext);
  const [data, setData] = useState<ShellData>(EMPTY);

  useEffect(() => {
    let active = true;
    const apply = (response: ShellResponse | null): void => {
      if (!active) return;
      const next = toShellData(response);
      setData(next);
      if (client) client.setQueryData(queryKeys.shell, response);
    };

    const fetchShell = (): void => {
      apiGet<ShellResponse>('/shell')
        .then((response) => apply(response))
        .catch(() => apply(null));
    };

    fetchShell();
    if (client) startEventStream(client);

    const unsubscribe = onStudioEvents((event: StudioEvent) => {
      if (SHELL_EVENTS.has(event.name)) fetchShell();
    });
    return () => {
      active = false;
      unsubscribe();
    };
  }, [client]);

  return data;
}
