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
import { useContext, useEffect, useRef, useState } from 'react';
import { apiGet } from '../api/client';
import { onStudioEvents, startEventStream } from '../api/events';
import { queryKeys } from '../api/queries';
import type {
  ActivityItem,
  Candidate,
  ProjectResponse,
  RevisionSummary,
  ShellResponse,
  StudioEvent,
} from '../api/types';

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
   * counts cannot disagree (usage review 2).
   */
  activity: ActivityItem[];
}

/**
 * How a project's videos count for the owner's one-line state. A video is
 * ready when its candidate has a watchable (ready) revision — the one the
 * Review screen shows — else the candidate's newest revision says failed or
 * is still being made (review-truth item 1: a revision the owner stopped
 * while an older revision of the same video is ready must not read as a
 * failed video).
 */
export interface VideoCounts {
  ready: number;
  failed: number;
  inProgress: number;
}

export function countVideos(candidates: Candidate[] | undefined): VideoCounts {
  const counts: VideoCounts = { ready: 0, failed: 0, inProgress: 0 };
  if (candidates === undefined) return counts;
  for (const candidate of candidates) {
    const latestReady = candidate.latest_ready_revision_id;
    if (latestReady !== null && latestReady !== undefined) {
      counts.ready += 1;
      continue;
    }
    let newest: RevisionSummary | null = null;
    for (const revision of candidate.revisions) {
      if (newest === null || revision.number > newest.number) newest = revision;
    }
    if (newest === null) continue;
    if (newest.state === 'ready') counts.ready += 1;
    else if (newest.state === 'failed') counts.failed += 1;
    // Every other revision state (queued, scripting, voicing, animating,
    // rendering, checking) is work still in progress.
    else counts.inProgress += 1;
  }
  return counts;
}

/**
 * The plain count line, in the backend's voice (the status line's format in
 * production/creative/db.py) extended with the in-progress count. Null when
 * there is no video row to count: the stored status line then stands.
 */
export function videoCountLine(counts: VideoCounts): string | null {
  const { ready, failed, inProgress } = counts;
  if (ready + failed + inProgress === 0) return null;
  const plural = (n: number): string => (n === 1 ? 'video' : 'videos');
  const parts: string[] = [];
  if (ready === 0) {
    if (failed > 0) parts.push(`${failed} failed`);
    if (inProgress > 0) parts.push(`${inProgress} in progress`);
    return `No videos ready, ${parts.join(', ')}`;
  }
  parts.push(`${ready} ${plural(ready)} ready`);
  if (failed > 0) parts.push(`${failed} failed`);
  if (inProgress > 0) parts.push(`${inProgress} in progress`);
  return parts.join(', ');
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
  /* The owner's video count per project, computed from the project's own
     candidate rows (review-truth item 1). The stored status line counts the
     latest revision per candidate, so a video the owner stopped while an
     older revision of it is ready still reads as failed here. The sidebar
     recomputes the line from GET /api/projects/<id>; the stored line stands
     until the count arrives and whenever it cannot be computed. */
  const [videoLines, setVideoLines] = useState<Record<string, string>>({});
  const countRequests = useRef(0);
  const latestCountRequest = useRef(new Map<string, number>());

  useEffect(() => {
    let active = true;

    /* One fresh count per active project per shell fetch; a newer request
       always wins, so a slow reply never overwrites a fresher one. */
    const refreshCounts = (projects: ActiveProject[]): void => {
      for (const project of projects) {
        countRequests.current += 1;
        const requestId = countRequests.current;
        latestCountRequest.current.set(project.id, requestId);
        apiGet<ProjectResponse>(`/projects/${project.id}`)
          .then((detail) => {
            if (!active || latestCountRequest.current.get(project.id) !== requestId) return;
            const line = videoCountLine(countVideos(detail.candidates));
            if (line === null) return;
            setVideoLines((previous) => ({ ...previous, [project.id]: line }));
          })
          .catch(() => {
            /* The stored status line stands when the detail cannot be read. */
          });
      }
    };

    const apply = (response: ShellResponse | null): void => {
      if (!active) return;
      const next = toShellData(response);
      setData(next);
      if (client) client.setQueryData(queryKeys.shell, response);
      refreshCounts(next.activeProjects);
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

  /* The sidebar reads the owner's count when it is known; the activity list
     still wins over it in SideMenu while work runs. */
  const activeProjects = data.activeProjects.map((project) => {
    const line = videoLines[project.id];
    return line === undefined ? project : { ...project, state: line };
  });
  return { ...data, activeProjects };
}
