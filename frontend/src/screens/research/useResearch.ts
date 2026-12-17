/**
 * The research page query: GET /api/projects/{id}/research.
 *
 * While the director researches, the page fills in from events: task,
 * project and message events for this project refetch the page, so parts
 * appear as the director writes them (docs/contracts/app.md "Events"). A slow
 * poll backstop covers dropped events while any task is still queued or
 * running; once every task has finished, events alone drive the page.
 */

import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect } from 'react';
import { apiGet } from '../../api/client';
import { onStudioEvents } from '../../api/events';
import type { StudioEvent } from '../../api/types';
import { isResearchActive, type ResearchPage } from './types';

export const researchKey = (projectId: string) => ['research', projectId] as const;

/** Event names that can change what the research page shows. */
const RESEARCH_EVENTS = new Set([
  'task.updated',
  'project.updated',
  'message.created',
  'message.updated',
]);

export function useResearch(projectId: string) {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: researchKey(projectId),
    queryFn: () => apiGet<ResearchPage>(`/projects/${projectId}/research`),
    enabled: projectId.length > 0,
    retry: false,
  });

  /* Event-driven fill-in: parts appear as the director writes them. */
  useEffect(() => {
    if (projectId.length === 0) return undefined;
    return onStudioEvents((event: StudioEvent) => {
      if (!RESEARCH_EVENTS.has(event.name)) return;
      if (event.project_id !== null && event.project_id !== projectId) return;
      void queryClient.invalidateQueries({ queryKey: researchKey(projectId) });
    });
  }, [queryClient, projectId]);

  /* Poll backstop while work is in flight (a dropped event must not freeze
     the page mid-run). */
  const active = query.data !== undefined && isResearchActive(query.data);
  useEffect(() => {
    if (!active) return undefined;
    const timer = setInterval(() => {
      void queryClient.invalidateQueries({ queryKey: researchKey(projectId) });
    }, 4000);
    return () => clearInterval(timer);
  }, [active, queryClient, projectId]);

  return query;
}
