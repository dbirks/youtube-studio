/**
 * Publish route handlers for the e2e fixture (kept out of mockApi.ts so
 * each file stays reviewable): GET/PUT the publish page, approve (with the
 * 409 intent_changed conflict), resume and export. The stores are boxed so
 * the handlers mutate them like the server does.
 */

import type { Request, Route } from '@playwright/test';
import type { PublishFields } from '../../src/screens/publish/types';
import { computeDigest } from './data';
import type { FixtureRequestsC, MockOptionsC } from './mockApi';
import type { publishPage } from './publishStates';
import { error, json, sleep } from './routeUtils';

/** Publish GET/PUT, approve, resume and export. True when handled. */
export async function handlePublishRoutes(
  route: Route,
  request: Request,
  path: string,
  method: string,
  options: MockOptionsC,
  requests: FixtureRequestsC,
  publishBox: { current: ReturnType<typeof publishPage> },
  conflict: { used: boolean },
  /** True when this PUT should answer 500 (drives the failed-save state). */
  shouldFailSave: () => boolean,
): Promise<boolean> {
  const store = publishBox.current;

  const publishMatch = /^\/api\/revisions\/([^/]+)\/publish$/.exec(path);
  if (publishMatch !== null) {
    if (method === 'GET') {
      if (options.publishError === true) {
        await error(route, 'bad_request', 'This revision cannot be opened for publishing.', 400);
        return true;
      }
      if (options.publishDown === true) {
        await error(route, 'internal', 'The studio server is down.', 500);
        return true;
      }
      if (options.publishDelayMs !== undefined && options.publishDelayMs > 0) {
        await sleep(options.publishDelayMs);
      }
      await json(route, store);
      return true;
    }
    if (method === 'PUT') {
      const body = (request.postDataJSON() ?? {}) as { fields?: PublishFields };
      const fields = body.fields ?? store.fields;
      requests.put.push(fields);
      if (shouldFailSave()) {
        await error(route, 'internal', 'The studio server could not save the fields.', 500);
        return true;
      }
      if (options.saveDelayMs !== undefined && options.saveDelayMs > 0) {
        await sleep(options.saveDelayMs);
      }
      // A PUT that changes the digest clears the approval (contract).
      const digest = computeDigest(fields);
      publishBox.current = {
        ...store,
        fields,
        intent_digest: digest,
        approval: null,
        approval_cleared: store.approval !== null && store.approval.current === true,
        final_description: `${fields.description}\n\n— Growing shelf, explained simply —`,
      };
      await json(route, publishBox.current);
      return true;
    }
    return false;
  }

  const approveMatch = /^\/api\/revisions\/([^/]+)\/approve$/.exec(path);
  if (approveMatch !== null && method === 'POST') {
    const body = (request.postDataJSON() ?? {}) as { intent_digest?: string };
    requests.approve.push(body.intent_digest ?? '');
    if (options.approveDelayMs !== undefined && options.approveDelayMs > 0) {
      await sleep(options.approveDelayMs);
    }
    if (options.approveConflict === true && !conflict.used) {
      conflict.used = true;
      await error(route, 'intent_changed', 'The intent digest is not current.', 409);
      return true;
    }
    publishBox.current = {
      ...store,
      approval: {
        approved_at: '2026-12-16T17:20:00Z',
        intent_digest: body.intent_digest ?? '',
        current: true,
      },
      operation: {
        state: 'uploading',
        progress: 0.4,
        unfinished_step: 'upload',
        error: null,
        youtube_url: null,
        can_resume: false,
        warning: null,
        will_retry: false,
        retry_at: null,
      },
    };
    await json(route, publishBox.current);
    return true;
  }

  const resumeMatch = /^\/api\/revisions\/([^/]+)\/publish\/resume$/.exec(path);
  if (resumeMatch !== null && method === 'POST') {
    requests.resume += 1;
    publishBox.current = {
      ...store,
      operation:
        store.operation === null
          ? null
          : {
              ...store.operation,
              state: 'uploading',
              progress: 0.45,
              unfinished_step: 'upload',
              can_resume: false,
              error: null,
            },
    };
    await json(route, publishBox.current);
    return true;
  }

  const exportMatch = /^\/api\/revisions\/([^/]+)\/export$/.exec(path);
  if (exportMatch !== null && method === 'GET') {
    await route.fulfill({
      status: 200,
      headers: { 'Content-Type': 'application/zip', 'Content-Disposition': 'attachment' },
      body: 'PK-mock-export',
    });
    return true;
  }

  return false;
}
