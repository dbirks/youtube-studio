/**
 * The single "what is running" list on Home (owner observation 2).
 *
 * The real backend sends it as `activity` on GET /api/home and /api/shell
 * (one computation in studio.core.services.shell), and the header pill, the
 * Working-now panel and the sidebar all count it. Fixtures written before
 * the field existed carry only `tasks`, so deriveActivity mirrors the old
 * task rows into the same shape as a fallback.
 */

import type { ActivityItem, Task } from '../../api/types';

export function deriveActivity(tasks: Task[]): ActivityItem[] {
  return tasks
    .filter((task) => task.state === 'queued' || task.state === 'running')
    .map((task) => ({
      kind: 'task' as const,
      id: task.id,
      label: task.title,
      detail: task.detail,
      state: task.state,
      started_at: task.started_at,
      project_id: task.project_id,
      project_title: null,
      task_id: task.id,
      progress: task.progress,
    }));
}

/** The activity list to show, preferring the backend's single source. */
export function activityFor(activity: ActivityItem[] | undefined, tasks: Task[]): ActivityItem[] {
  return activity ?? deriveActivity(tasks);
}
