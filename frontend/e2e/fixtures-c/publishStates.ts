/**
 * Publish page fixtures per state (ready, test-mode, not-connected,
 * earlier-uploads, approved, complete, needs-attention, failed), shaped
 * like docs/contracts/app.md. Mock data, labelled in the e2e report only.
 */

import type { PublishPage } from '../../src/screens/publish/types';
import { computeDigest, NOW, REVISION_ID } from './data';

/** Fixture states the publish specs drive; see mockApi.ts. */
export type PublishFixtureState =
  | 'ready'
  | 'test-mode'
  | 'not-connected'
  | 'earlier-uploads'
  | 'approved'
  | 'complete'
  | 'needs-attention'
  | 'failed';

const CHECKS = [
  {
    code: 'cues',
    label: 'Captions verified against the audio',
    status: 'pass' as const,
    detail: '18 cues · 0 mismatches',
  },
  {
    // The raw token diff the backend stores (voice/verify.py WordDiff
    // .describe()); the card shows one plain sentence and keeps this behind
    // Details (ui-compare-publish2 item 3).
    code: 'words',
    label: 'Spoken words match the script',
    status: 'warn' as const,
    detail:
      "omitted: expected 'grams,' (201), heard '-' (None); substituted: expected 'chews' (105), heard 'chooses' (105); heard: 'Every token adds one row.'",
  },
  {
    code: 'claims',
    label: 'Claims',
    status: 'warn' as const,
    detail: '2 sourced · 1 assumed (example model)',
  },
  {
    code: 'synthetic',
    label: 'Synthetic content',
    status: 'pass' as const,
    detail: 'Narration is a synthetic voice: disclosed',
  },
];

export function publishPage(
  state: PublishFixtureState,
  fieldsOverride?: Partial<PublishPage['fields']>,
): PublishPage {
  const fields: PublishPage['fields'] = {
    title: 'Why the KV cache only grows',
    description:
      'Every token adds one row to the KV cache in every layer.\n\nSources: vLLM docs, GQA paper (links)',
    tags: ['llm', 'inference'],
    category_id: '28',
    language: 'en',
    channel_id: 'ch1',
    privacy: 'private',
    publish_at: null,
    playlist_ids: ['pl1'],
    contains_synthetic_media: true,
    ...fieldsOverride,
  };
  const base: PublishPage = {
    revision: {
      id: REVISION_ID,
      candidate_id: 'c1',
      number: 3,
      parent_ids: ['r2'],
      branch: false,
      state: 'ready',
      progress: null,
      detail: 'Render finished.',
      error: null,
      duration_ms: 52000,
      ready_at: NOW,
      change_summary: 'Tighter opening.',
      cause_quote: null,
      approved_at: null,
      title: 'Growing shelf · rev 3',
      video_url: '/api/media/sample-c',
      poster_url: '/api/media/poster-c-1',
      srt_url: '/api/media/sample-c.srt',
      render_sha256: '7f3a9c2be41d8f0a6b5c4d3e2f1a0b9c8d7e6f5a4b3c2d1e0f9a8b7c6d5e4f3a',
    },
    fields,
    final_description: `${fields.description}\n\n— Growing shelf, explained simply —`,
    intent_digest: computeDigest(fields),
    checks: CHECKS,
    problems: [],
    channel: { id: 'ch1', title: 'Growing shelf', connected: true, test_mode: false },
    playlists: [
      { id: 'pl1', title: 'LLM inference' },
      { id: 'pl2', title: 'Memory and caching' },
    ],
    approval: null,
    earlier_uploads: [],
    operation: null,
    approval_cleared: false,
  };

  switch (state) {
    case 'test-mode':
      return {
        ...base,
        channel: { id: 'ch1', title: 'Growing shelf (test)', connected: true, test_mode: true },
      };
    case 'not-connected':
      // No channel, so the page carries no playlists either: the Playlists
      // field says so plainly (ui-compare-publish2 item 3).
      return { ...base, channel: null, playlists: [] };
    case 'earlier-uploads':
      return {
        ...base,
        earlier_uploads: [
          {
            title: 'Why the KV cache only grows',
            youtube_url: 'https://youtube.com/watch?v=abc123',
            at: '2026-12-14T09:00:00Z',
          },
        ],
      };
    case 'approved':
      return {
        ...base,
        approval: { approved_at: NOW, intent_digest: base.intent_digest, current: true },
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
    case 'complete':
      return {
        ...base,
        approval: { approved_at: NOW, intent_digest: base.intent_digest, current: true },
        operation: {
          state: 'complete',
          progress: 1,
          unfinished_step: null,
          error: null,
          youtube_url: 'https://youtube.com/watch?v=done01',
          can_resume: false,
          warning: null,
          will_retry: false,
          retry_at: null,
        },
      };
    case 'needs-attention':
      return {
        ...base,
        approval: { approved_at: NOW, intent_digest: base.intent_digest, current: true },
        operation: {
          state: 'needs_attention',
          progress: 0.6,
          unfinished_step: 'captions',
          error: 'YouTube rejected the caption track encoding.',
          youtube_url: null,
          can_resume: true,
          warning: null,
          will_retry: false,
          retry_at: null,
        },
      };
    case 'failed':
      return {
        ...base,
        approval: { approved_at: NOW, intent_digest: base.intent_digest, current: true },
        operation: {
          state: 'failed',
          progress: 0.2,
          unfinished_step: 'upload',
          error: 'The upload session expired.',
          youtube_url: null,
          can_resume: true,
          warning: null,
          will_retry: false,
          retry_at: null,
        },
      };
    default:
      return base;
  }
}
