/**
 * Fixture data for the compare/versions/library specs, shaped exactly like
 * docs/contracts/app.md. Mock data, labelled in the e2e report only.
 *
 * One project with five ready revisions (including two branches), one
 * rendering and one failed revision. Two scene layouts exist so "Sync by
 * scene" has something to line up: scenesA (the standard four) and scenesB
 * (starts at 0 / 2000 / 3500 / 5200).
 */

import type {
  Candidate,
  Project,
  ProjectResponse,
  Revision,
  RevisionSummary,
  Scene,
  ShellResponse,
} from '../../src/api/types';
import type { LibraryResponse } from '../../src/screens/library/types';

export const PROJECT_ID = 'p1';
export const DURATION_MS = 6000;
const NOW = '2026-12-16T17:20:00Z';

/** Fixture states the specs drive; see mockApi.ts. */
export type FixtureState =
  'ready' | 'few' | 'combine-fail' | 'library-empty' | 'no-revisions' | 'down';

export const project: Project = {
  id: PROJECT_ID,
  slug: 'kv-cache-growth',
  title: 'KV cache growth',
  goal: 'Explain why the KV cache only grows during a request.',
  state: 'producing',
  status_line: '3 candidates finished 12 min ago.',
  needs_you: true,
  updated_at: NOW,
  suggested_revision_id: 'r3',
  suggestion: 'Start with “Growing shelf”, the one I’d watch first.',
};

/** The standard scene layout (revision r3 and most revisions). */
export const scenesA: Scene[] = [
  {
    id: 'a1',
    title: 'Remember every token',
    start_ms: 0,
    end_ms: 1400,
    showing: '',
    simplifies: '',
  },
  { id: 'a2', title: 'Rows stack up', start_ms: 1400, end_ms: 2600, showing: '', simplifies: '' },
  {
    id: 'a3',
    title: 'Nothing is removed',
    start_ms: 2600,
    end_ms: 4600,
    showing: '',
    simplifies: '',
  },
  { id: 'a4', title: 'A straight line', start_ms: 4600, end_ms: 6000, showing: '', simplifies: '' },
];

/** A shifted scene layout (revision r2): same order, different starts. */
export const scenesB: Scene[] = [
  {
    id: 'b1',
    title: 'Remember every token',
    start_ms: 0,
    end_ms: 2000,
    showing: '',
    simplifies: '',
  },
  { id: 'b2', title: 'Rows stack up', start_ms: 2000, end_ms: 3500, showing: '', simplifies: '' },
  {
    id: 'b3',
    title: 'Nothing is removed',
    start_ms: 3500,
    end_ms: 5200,
    showing: '',
    simplifies: '',
  },
  { id: 'b4', title: 'A straight line', start_ms: 5200, end_ms: 6000, showing: '', simplifies: '' },
];

function summary(
  id: string,
  candidateId: string,
  number: number,
  readyAt: string,
  extra: Partial<RevisionSummary> = {},
): RevisionSummary {
  return {
    id,
    candidate_id: candidateId,
    number,
    parent_ids: [],
    branch: false,
    state: 'ready',
    progress: null,
    detail: '',
    error: null,
    duration_ms: DURATION_MS,
    ready_at: readyAt,
    change_summary: '',
    cause_quote: null,
    approved_at: null,
    poster_url: null,
    ...extra,
  };
}

/** c1 carries the version history the canvas shows: 1, 2, 2a, 2b, 3. */
export const candidates: Candidate[] = [
  {
    id: 'c1',
    project_id: PROJECT_ID,
    title: 'Growing shelf',
    // A full treatment idea: the mental-model paragraph is several
    // sentences, so the Compare card shows its first line only and the
    // rest stays behind hover/expand (ui-compare-publish2 item 1).
    idea:
      'Mental model: Picture a shelf where every spoken token adds one row, and the cost of recall is simply how long the shelf has grown. ' +
      'The librarian walks the shelf once and finds the phrase, so lookup never becomes a search. ' +
      'That is why the shelf only ever grows and never shrinks.\n' +
      'Spatial representation: A long lit shelf beside the model, each slot a token.\n' +
      'What moves and why: New tokens arrive at the end of the shelf.\n' +
      'Where it breaks: Very long shelves slow the walk.\n' +
      'Viewer can predict: More tokens, a longer shelf.',
    position: 1,
    latest_ready_revision_id: 'r3',
    revisions: [
      summary('r1', 'c1', 1, '2026-12-13T18:05:00Z', {
        change_summary: 'Director’s first exploration.',
      }),
      summary('r2', 'c1', 2, '2026-12-14T19:30:00Z', {
        change_summary: 'Labels moved onto the slabs.',
        cause_quote: 'Labels float too far away.',
        approved_at: '2026-12-14T19:40:00Z',
      }),
      summary('r2a', 'c1', 2, '2026-12-15T21:00:00Z', {
        branch: true,
        parent_ids: ['r2'],
        change_summary: 'Warmer palette for the stacked rows.',
        cause_quote: 'The slabs feel cold.',
      }),
      summary('r2b', 'c1', 2, '2026-12-15T22:12:00Z', {
        branch: true,
        parent_ids: ['r2'],
        change_summary: 'Visuals from Growing shelf, script from Bytes per token.',
        cause_quote: 'Combine these two.',
      }),
      summary('r3', 'c1', 3, '2026-12-16T17:08:00Z', {
        parent_ids: ['r1'],
        poster_url: '/api/media/poster-b-1.png',
        change_summary: 'Slowed scene 2 by 4 s; numbers switched to FP16 example.',
        cause_quote: 'Too fast when the rows stack.',
      }),
    ],
  },
  {
    id: 'c2',
    project_id: PROJECT_ID,
    title: 'Bytes per token',
    idea: 'Count the bytes.',
    position: 2,
    latest_ready_revision_id: 'r-c2-1',
    revisions: [
      summary('r-c2-1', 'c2', 1, '2026-12-15T16:20:00Z', {
        poster_url: '/api/media/poster-b-2.png',
        change_summary: 'Starts from the arithmetic, then builds the block.',
      }),
    ],
  },
  {
    id: 'c4',
    project_id: PROJECT_ID,
    title: 'Where memory goes',
    idea: 'Follow the bytes.',
    position: 4,
    latest_ready_revision_id: null,
    revisions: [
      summary('r-c4-1', 'c4', 1, '', {
        state: 'rendering',
        progress: 0.68,
        detail: 'rendering scene 3',
        duration_ms: null,
        ready_at: null,
      }),
    ],
  },
  {
    id: 'c5',
    project_id: PROJECT_ID,
    title: 'Sliding windows',
    idea: 'When rows do leave.',
    position: 5,
    latest_ready_revision_id: null,
    revisions: [
      summary('r-c5-1', 'c5', 1, '', {
        state: 'failed',
        error: 'Render failed: the sandbox ran out of memory at scene 2.',
        // A run note as the director stores it: prefix, quoted remarks and
        // a trailing comment. The Versions card quotes the owner's words
        // only, once (ui-compare-publish2 item 2).
        cause_quote:
          "Change requests: 'Make the window slide instead of cut.'; 'I can't see the join.'. The owner is talking about the whole video, not one spot.",
        duration_ms: null,
        ready_at: null,
      }),
    ],
  },
];

/** Full Revision records; r2/r2a/r2b use the shifted scene layout. */
export function revisionFor(id: string): Revision | null {
  const known = candidates.flatMap((candidate) => candidate.revisions);
  const found = known.find((revision) => revision.id === id);
  if (found === undefined || found.state !== 'ready') return null;
  const candidate = candidates.find((item) => item.id === found.candidate_id);
  const usesScenesB = found.id === 'r2' || found.id === 'r2a' || found.id === 'r2b';
  return {
    id: found.id,
    candidate_id: found.candidate_id,
    number: found.number,
    parent_ids: found.parent_ids,
    branch: found.branch,
    state: 'ready',
    progress: null,
    detail: '',
    error: null,
    duration_ms: DURATION_MS,
    ready_at: found.ready_at,
    change_summary: found.change_summary,
    cause_quote: found.cause_quote,
    approved_at: found.approved_at,
    title: candidate?.title ?? id,
    mental_object: {
      summary:
        found.id === 'r-c2-1'
          ? 'Starts from the arithmetic, then builds the block.'
          : 'A shelf with one row per token, repeated in every layer; it only grows during a request.',
      mechanism: 'Each decoded token writes one key and one value row into every layer’s cache.',
      picture: 'A shelf; each token adds one row to every layer at once.',
      maps_to: ['A shelf that only gets taller'],
      breaks_at: ['Paged allocators reserve fixed blocks, not single rows.'],
      viewer_can_predict: ['Adding a token makes the shelf taller, never shorter.'],
    },
    video_url: '/api/media/sample-b-6s.webm',
    poster_url: found.id === 'r3' ? '/api/media/poster-b-1.png' : '/api/media/poster-b-2.png',
    srt_url: '',
    vtt_url: '',
    script: [],
    scenes: usesScenesB ? scenesB : scenesA,
    cues: [],
    claims: [],
    remarks: [],
    voice: { model: 'kokoro', voice: 'af_heart' },
    checks: [],
    render_sha256: null,
  };
}

/* ---------- Library ---------- */

export const libraryResponse: LibraryResponse = {
  projects: [
    {
      id: PROJECT_ID,
      title: 'KV cache growth',
      meta: '4 candidates · 3 revisions',
      poster_url: '/api/media/poster-b-1.png',
      action_label: 'Review',
      action_href: `/projects/${PROJECT_ID}/review`,
      action_external: false,
      category: 'draft',
    },
    {
      id: 'p2',
      title: 'What GQA actually shares',
      meta: 'published Nov 21 · LLM inference',
      poster_url: '/api/media/poster-b-2.png',
      action_label: 'On YouTube ↗',
      action_href: 'https://example.test/watch-gqa',
      action_external: true,
      category: 'published',
    },
    {
      id: 'p3',
      title: 'Prefill is one big pass',
      meta: 'published Nov 30 · LLM inference',
      poster_url: '/api/media/poster-b-1.png',
      action_label: 'On YouTube ↗',
      action_href: 'https://example.test/watch-prefill',
      action_external: true,
      category: 'published',
    },
    {
      id: 'p4',
      title: 'Paged attention, drawn',
      meta: 'research only · never published',
      poster_url: null,
      action_label: 'Research',
      action_href: '/projects/p4/review',
      action_external: false,
      category: 'research',
    },
  ],
  hits: [
    {
      kind: 'research',
      project_id: 'p4',
      title: 'Paged attention, drawn',
      before: '…vLLM allocates the cache in ',
      match: 'paged',
      after: ' blocks of 16 tokens by default…',
      where: '',
    },
    {
      kind: 'voice_note',
      project_id: PROJECT_ID,
      title: 'KV cache growth',
      before: '…check how vLLM ',
      match: 'pages',
      after: ' it, I think the blocks are sixteen tokens?',
      where: 'Dec 16',
    },
    {
      kind: 'script',
      project_id: PROJECT_ID,
      title: 'KV cache growth',
      before: '“Real allocators reserve ',
      match: 'blocks',
      after: '” (scene 3, 0:31)',
      where: 'rev 3',
      revision_id: 'r3',
      candidate_id: 'c1',
      at_ms: 31000,
    },
    {
      kind: 'claim',
      project_id: PROJECT_ID,
      title: 'KV cache growth',
      before: '…vLLM ',
      match: 'pages',
      after: ' the cache in blocks of 16 tokens by default.',
      where: '',
    },
  ],
  /* One chip per playlist, named after it (handoff 07); p2/p3 carry the
   * "LLM inference" playlist in their meta line. */
  playlists: ['LLM inference'],
};

/** Only queries containing "page" return hits (fixtures keep it simple). */
export function libraryFor(q: string, filter: string): LibraryResponse {
  const hasPage = q.toLowerCase().includes('page');
  const categoryFilter =
    filter === 'published'
      ? 'published'
      : filter === 'drafts'
        ? 'draft'
        : filter === 'research'
          ? 'research'
          : null;
  let projects = libraryResponse.projects.filter(
    (item) => categoryFilter === null || item.category === categoryFilter,
  );
  if (filter.startsWith('playlist:')) {
    const name = filter.slice('playlist:'.length);
    projects = projects.filter((item) => item.meta.includes(name));
  }
  return {
    projects: hasPage || q === '' ? projects : [],
    hits: hasPage ? libraryResponse.hits : [],
    playlists: libraryResponse.playlists,
  };
}

/* ---------- Shell and project responses ---------- */

export function shellResponse(state: FixtureState): ShellResponse {
  const running = state === 'down' || state === 'no-revisions' ? 0 : 2;
  return {
    badge: running,
    active_projects: state === 'down' ? [] : [project],
    running_tasks: running,
  };
}

export function projectResponse(state: FixtureState): ProjectResponse {
  if (state === 'no-revisions') {
    return { project, candidates: [], tasks: [], cards: [], messages: [], research: [] };
  }
  if (state === 'few') {
    // Only one ready revision: Compare must say so and link to Review.
    const first = candidates[0];
    const few: Candidate[] =
      first === undefined
        ? []
        : [
            {
              ...first,
              latest_ready_revision_id: 'r3',
              revisions: first.revisions.filter((revision) => revision.id === 'r3'),
            },
          ];
    return { project, candidates: few, tasks: [], cards: [], messages: [], research: [] };
  }
  return { project, candidates, tasks: [], cards: [], messages: [], research: [] };
}
