/**
 * Shell data: running tasks, active projects and the Home badge.
 *
 * The backend is authoritative (ADR 0005); this hook is the seam where the
 * real data will come from. For the foundation it returns an empty state —
 * no mock projects are invented.
 */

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
}

export interface ShellData {
  runningTasks: RunningTask[];
  activeProjects: ActiveProject[];
  /** Count shown as the Home badge: items that need David. */
  needsYouCount: number;
}

const EMPTY: ShellData = {
  runningTasks: [],
  activeProjects: [],
  needsYouCount: 0,
};

export function useShellData(): ShellData {
  return EMPTY;
}
