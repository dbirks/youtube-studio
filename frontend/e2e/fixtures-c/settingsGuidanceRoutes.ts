/**
 * Settings and guidance route handlers for the e2e fixture (kept out of
 * mockApi.ts so each file stays reviewable). GET/PUT /api/settings/{section}
 * and GET /api/guidance plus the four proposal actions, mutating the
 * in-memory stores exactly like the server would.
 */

import type { Request, Route } from '@playwright/test';
import type { GuidanceResponse } from '../../src/screens/settings/types';
import type { FixtureRequestsC, MockOptionsC } from './mockApi';
import { error, json } from './routeUtils';
import { guidanceResponse, settingResponse } from './settingsData';

export interface SettingsGuidanceContext {
  options: MockOptionsC;
  requests: FixtureRequestsC;
  settingsStore: Map<string, unknown>;
  /** Boxed so the handler can replace the store like the server does. */
  guidanceBox: { current: GuidanceResponse };
}

/** Returns true when the request was handled. */
export async function handleSettingsAndGuidance(
  ctx: SettingsGuidanceContext,
  route: Route,
  request: Request,
  path: string,
  method: string,
): Promise<boolean> {
  const { options, requests, settingsStore, guidanceBox } = ctx;

  const settingsMatch = /^\/api\/settings\/([^/]+)$/.exec(path);
  if (settingsMatch !== null) {
    const section = settingsMatch[1] ?? '';
    if (options.settingsState === 'down') {
      await error(route, 'internal', 'The studio server is down.', 500);
      return true;
    }
    if (options.settingsState === 'error') {
      await error(route, 'bad_request', 'The section could not be read.', 400);
      return true;
    }
    if (method === 'GET') {
      const stored = settingsStore.get(section);
      await json(route, stored ?? settingResponse(section));
      return true;
    }
    if (method === 'PUT') {
      const body = (request.postDataJSON() ?? {}) as { data?: Record<string, unknown> };
      const data = body.data ?? {};
      requests.settingsPut.push({ section, data });
      const base = (settingsStore.get(section) ?? settingResponse(section)) as {
        data: Record<string, unknown>;
      };
      const merged = {
        ...(settingsStore.get(section) ?? settingResponse(section)),
        data: { ...base.data, ...data },
        updated_at: '2026-12-16T17:20:00Z',
      };
      settingsStore.set(section, merged);
      await json(route, merged);
      return true;
    }
    return false;
  }

  if (path === '/api/guidance' && method === 'GET') {
    if (options.guidanceState === 'down') {
      await error(route, 'internal', 'The studio server is down.', 500);
      return true;
    }
    if (options.guidanceState === 'error') {
      await error(route, 'bad_request', 'Guidance could not be read.', 400);
      return true;
    }
    await json(route, guidanceBox.current);
    return true;
  }

  const guidanceAction =
    /^\/api\/guidance\/proposals\/([^/]+)\/(accept|reject|edit|project_only)$/.exec(path);
  if (guidanceAction !== null && method === 'POST') {
    const id = guidanceAction[1] ?? '';
    const action = guidanceAction[2] ?? '';
    requests.guidance.push({ id, action });
    const body = (request.postDataJSON() ?? {}) as {
      title?: string;
      diff_text?: string;
      proposed_content?: Record<string, unknown>;
    };
    guidanceBox.current = {
      ...guidanceBox.current,
      proposals: guidanceBox.current.proposals.map((proposal) => {
        if (proposal.id !== id) return proposal;
        const state =
          action === 'accept' ? 'accepted' : action === 'reject' ? 'rejected' : 'project_only';
        return {
          ...proposal,
          ...(action === 'edit'
            ? {
                title: body.title ?? proposal.title,
                diff_text: body.diff_text ?? proposal.diff_text,
                proposed_content: body.proposed_content ?? proposal.proposed_content,
                state: 'accepted',
              }
            : { state }),
          resolved_at: '2026-12-16T17:20:00Z',
        };
      }),
    };
    await json(route, { proposal: null, version: null });
    return true;
  }

  return false;
}

/** Seed the guidance box the way mockApiC starts. */
export function initialGuidanceBox(): { current: GuidanceResponse } {
  return { current: guidanceResponse() };
}
