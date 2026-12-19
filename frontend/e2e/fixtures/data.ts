/**
 * Route fixtures shaped exactly like docs/contracts/app.md. The data is mock
 * (labelled in the e2e report, never in the running app): one project, five
 * candidates (three ready, one rendering, one failed), one full revision on a
 * 6 s time scale that matches the generated sample MP4.
 */

import type {
  Candidate,
  Card,
  Claim,
  Cue,
  HomeResponse,
  Message,
  Project,
  ProjectResponse,
  Revision,
  RevisionSummary,
  Scene,
  ScriptLine,
  ShellResponse,
  Task,
} from '../../src/api/types';

export const PROJECT_ID = 'p1';
export const DURATION_MS = 6000;

const NOW = '2026-12-16T17:20:00Z';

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

export const scenes: Scene[] = [
  {
    id: 's1',
    title: 'Remember every token',
    start_ms: 0,
    end_ms: 1400,
    showing: 'A token arrives and one row is written.',
    simplifies: 'One row stands for every layer at once.',
  },
  {
    id: 's2',
    title: 'Rows stack up',
    start_ms: 1400,
    end_ms: 2600,
    showing: 'Six columns of slabs, one per token; the newest is highlighted.',
    simplifies:
      'One slab stands for a row in every layer. Real allocators reserve 16-token blocks, so memory steps up.',
  },
  {
    id: 's3',
    title: 'Nothing is removed',
    start_ms: 2600,
    end_ms: 4600,
    showing: 'The shelf grows; nothing leaves during a request.',
    simplifies: 'Sliding-window layers are left out.',
  },
  {
    id: 's4',
    title: 'A straight line',
    start_ms: 4600,
    end_ms: 6000,
    showing: 'Cost plotted against context length is a straight line.',
    simplifies: 'The line ignores block rounding.',
  },
];

export const script: ScriptLine[] = [
  {
    id: 'l1',
    written: 'Every token you add, one row.',
    spoken: 'Every token you add one row.',
    start_ms: 0,
    end_ms: 900,
    scene_id: 's1',
    claim_ids: ['cl1'],
  },
  {
    id: 'l2',
    written: 'Each layer keeps a key and a value.',
    spoken: 'Each layer keeps a key and a value.',
    start_ms: 900,
    end_ms: 1400,
    scene_id: 's1',
    claim_ids: ['cl1'],
  },
  {
    id: 'l3',
    written: 'So each new token adds one row to the cache.',
    spoken: 'So each new token adds one row to the cache.',
    start_ms: 1400,
    end_ms: 2100,
    scene_id: 's2',
    claim_ids: ['cl2'],
  },
  {
    id: 'l4',
    written: 'Nothing removes a row during a request.',
    spoken: 'Nothing removes a row during a request.',
    start_ms: 2100,
    end_ms: 2600,
    scene_id: 's2',
    claim_ids: ['cl2'],
  },
  {
    id: 'l5',
    written: 'Memory grows in a straight line with context length.',
    spoken: 'Memory grows in a straight line with context length.',
    start_ms: 2600,
    end_ms: 3600,
    scene_id: 's3',
    claim_ids: ['cl1', 'cl3'],
  },
  {
    id: 'l6',
    written: 'Paged allocators reserve blocks of 16 tokens.',
    spoken: 'Paged allocators reserve blocks of 16 tokens.',
    start_ms: 3600,
    end_ms: 4600,
    scene_id: 's3',
    claim_ids: ['cl3'],
  },
  {
    id: 'l7',
    written: 'So the cost is predictable, and the picture is honest.',
    spoken: 'So the cost is predictable, and the picture is honest.',
    start_ms: 4600,
    end_ms: 6000,
    scene_id: 's4',
    claim_ids: ['cl3'],
  },
];

export const cues: Cue[] = [
  { start_ms: 0, end_ms: 1400, text: 'Every token you add one row.' },
  { start_ms: 1400, end_ms: 2600, text: 'So each new token adds one row to the cache.' },
  { start_ms: 2600, end_ms: 4600, text: 'Memory grows in a straight line with context length.' },
  { start_ms: 4600, end_ms: 6000, text: 'So the cost is predictable, and the picture is honest.' },
];

export const claims: Claim[] = [
  {
    id: 'cl1',
    text: 'One K and one V row per token per layer.',
    status: 'sourced',
    quote: 'Each token allocates one key and one value per layer.',
    quote_verified: true,
    locator: 'Block size',
    source: {
      id: 'src1',
      title: 'vLLM docs',
      url: 'https://example.test/vllm',
      retrieved_at: '2026-12-16T00:00:00Z',
    },
  },
  {
    id: 'cl2',
    text: 'Example model: 32 layers, 8 KV heads, FP16.',
    status: 'assumed',
    quote: null,
    quote_verified: false,
    locator: null,
    source: null,
  },
  {
    id: 'cl3',
    text: 'Bytes per token = 2 × layers × KV heads × head dim × dtype size.',
    status: 'measured',
    quote: 'Measured on the example model: 131072 bytes per token.',
    quote_verified: true,
    locator: 'Measurement',
    source: {
      id: 'src2',
      title: 'Local benchmark',
      url: 'https://example.test/bench',
      retrieved_at: '2026-12-15T00:00:00Z',
    },
  },
];

export const revisionReady: Revision = {
  id: 'r3',
  candidate_id: 'c1',
  number: 3,
  parent_ids: ['r1'],
  branch: false,
  state: 'ready',
  progress: null,
  detail: '',
  error: null,
  duration_ms: DURATION_MS,
  ready_at: '2026-12-16T17:08:00Z',
  change_summary: 'FP8 numbers, clearer second scene.',
  cause_quote: 'Use FP8 for the KV numbers.',
  approved_at: null,
  title: 'Growing shelf',
  mental_object: {
    summary:
      'A shelf with one row per token, repeated in every layer; it only grows during a request.',
    mechanism: 'Each decoded token writes one key and one value row into every layer’s cache.',
    picture: 'A shelf; each token adds one row to every layer at once.',
    maps_to: ['A shelf that only gets taller'],
    breaks_at: [
      'Paged allocators reserve fixed blocks, not single rows.',
      'Sliding-window layers do drop old rows.',
    ],
    viewer_can_predict: ['Adding a token makes the shelf taller, never shorter.'],
  },
  video_url: '/api/media/sample.webm',
  poster_url: '/api/media/poster-1.png',
  srt_url: '/api/media/sample.srt',
  vtt_url: '/api/media/captions.vtt',
  script,
  scenes,
  cues,
  claims,
  remarks: [
    {
      id: 'rm1',
      revision_id: 'r3',
      at_ms: 1000,
      text: 'This part was too fast; slow it down.',
      short: 'Too fast',
      panel: 'now',
      capture_id: 'cap1',
    },
    {
      id: 'rm2',
      revision_id: 'r3',
      at_ms: 3800,
      text: 'Is the block size 16 tokens or 8?',
      short: 'Wrong block size?',
      panel: 'now',
      capture_id: 'cap1',
    },
  ],
  voice: { model: 'kokoro', voice: 'af_heart' },
  checks: [
    { code: 'hash', label: 'Render hash matches', status: 'pass', detail: 'sha256 verified' },
    { code: 'resolution', label: '1080x1920', status: 'pass', detail: '9:16 portrait' },
    { code: 'cues', label: 'Captions inside duration', status: 'pass', detail: '4 cues' },
  ],
  render_sha256: 'a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4a5b6c7d8e9f0a1b2',
};

export function readySummary(
  id: string,
  candidateId: string,
  number: number,
  durationMs: number,
  readyAt: string,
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
    duration_ms: durationMs,
    ready_at: readyAt,
    change_summary: '',
    cause_quote: null,
    approved_at: null,
    poster_url: '/api/media/poster-1.png',
  };
}

export const candidates: Candidate[] = [
  {
    id: 'c1',
    project_id: PROJECT_ID,
    title: 'Growing shelf',
    idea: 'A shelf that only grows.',
    position: 1,
    latest_ready_revision_id: 'r3',
    revisions: [
      readySummary('r1', 'c1', 1, 41000, '2026-12-16T16:00:00Z'),
      readySummary('r2', 'c1', 2, 50000, '2026-12-16T16:40:00Z'),
      readySummary('r3', 'c1', 3, DURATION_MS, '2026-12-16T17:08:00Z'),
    ],
  },
  {
    id: 'c2',
    project_id: PROJECT_ID,
    title: 'Bytes per token',
    idea: 'Count the bytes.',
    position: 2,
    latest_ready_revision_id: 'r-c2-1',
    revisions: [readySummary('r-c2-1', 'c2', 1, 24000, '2026-12-16T16:20:00Z')],
  },
  {
    id: 'c3',
    project_id: PROJECT_ID,
    title: 'Prefill vs decode',
    idea: 'Two speeds, one cache.',
    position: 3,
    latest_ready_revision_id: 'r-c3-1',
    revisions: [readySummary('r-c3-1', 'c3', 1, 68000, '2026-12-16T16:50:00Z')],
  },
  {
    id: 'c4',
    project_id: PROJECT_ID,
    title: 'Where memory goes',
    idea: 'Follow the bytes.',
    position: 4,
    latest_ready_revision_id: null,
    revisions: [
      {
        id: 'r-c4-1',
        candidate_id: 'c4',
        number: 1,
        parent_ids: [],
        branch: false,
        state: 'rendering',
        progress: 0.68,
        detail: 'rendering scene 3',
        error: null,
        duration_ms: null,
        ready_at: null,
        change_summary: '',
        cause_quote: null,
        approved_at: null,
        poster_url: null,
      },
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
      {
        id: 'r-c5-1',
        candidate_id: 'c5',
        number: 1,
        parent_ids: [],
        branch: false,
        state: 'failed',
        progress: null,
        detail: '',
        error: 'Render failed: the sandbox ran out of memory at scene 2.',
        duration_ms: null,
        ready_at: null,
        change_summary: '',
        cause_quote: null,
        approved_at: null,
        poster_url: null,
      },
    ],
  },
];

/** Full Revision records for every revision id the review screen can fetch. */
export function revisionFor(id: string): Revision | null {
  if (id === 'r3') return revisionReady;
  if (id === 'r-c2-1') {
    return {
      ...revisionReady,
      id,
      candidate_id: 'c2',
      number: 1,
      title: 'Bytes per token',
      duration_ms: 24000,
      poster_url: '/api/media/poster-2.png',
    };
  }
  if (id === 'r-c3-1') {
    return {
      ...revisionReady,
      id,
      candidate_id: 'c3',
      number: 1,
      title: 'Prefill vs decode',
      duration_ms: 68000,
      poster_url: '/api/media/poster-2.png',
    };
  }
  if (id === 'r-c4-1') {
    return {
      ...revisionReady,
      id,
      candidate_id: 'c4',
      number: 1,
      title: 'Where memory goes',
      state: 'rendering',
      progress: 0.68,
      detail: 'rendering scene 3',
      duration_ms: null,
      ready_at: null,
      video_url: '',
      poster_url: '',
      vtt_url: '',
    };
  }
  if (id === 'r-c5-1') {
    return {
      ...revisionReady,
      id,
      candidate_id: 'c5',
      number: 1,
      title: 'Sliding windows',
      state: 'failed',
      progress: null,
      detail: '',
      error: 'Render failed: the sandbox ran out of memory at scene 2.',
      duration_ms: null,
      ready_at: null,
      video_url: '',
      poster_url: '',
      vtt_url: '',
    };
  }
  return null;
}

export const tasks: Task[] = [
  {
    id: 't1',
    run_id: 'run1',
    project_id: PROJECT_ID,
    parent_id: null,
    title: 'Render “Where memory goes”',
    goal: 'Render the fourth candidate.',
    capabilities: ['render.preview'],
    state: 'running',
    progress: 0.68,
    detail: 'captions next',
    error: null,
    started_at: NOW,
    finished_at: null,
  },
  {
    id: 't2',
    run_id: 'run2',
    project_id: null,
    parent_id: null,
    title: 'Source sweep',
    goal: 'Read the paged-attention sources.',
    capabilities: ['web.search', 'web.fetch'],
    state: 'running',
    progress: 0.55,
    detail: 'read 6 of 11 sources',
    error: null,
    started_at: NOW,
    finished_at: null,
  },
  {
    id: 't3',
    run_id: 'run3',
    project_id: null,
    parent_id: null,
    title: 'Counterexample hunt',
    goal: 'Find a case where rows are removed.',
    capabilities: ['web.search'],
    state: 'failed',
    progress: null,
    detail: '',
    error: 'Model endpoint timed out twice; partial notes kept.',
    started_at: NOW,
    finished_at: NOW,
  },
  {
    id: 't4',
    run_id: 'run4',
    project_id: null,
    parent_id: null,
    title: 'Scene sketch',
    goal: 'Sketch the sliding-window scene.',
    capabilities: ['scene.write'],
    state: 'queued',
    progress: null,
    detail: 'GPU busy',
    error: null,
    started_at: null,
    finished_at: null,
  },
];

export const questionCard: Card = {
  id: 'q1',
  kind: 'question',
  version: 1,
  project_id: PROJECT_ID,
  state: 'open',
  payload: {
    prompt: 'For the example, INT4 weight-only or W8A8? They teach different things.',
    choices: [
      { id: 'int4', label: 'INT4 weight-only' },
      { id: 'w8a8', label: 'W8A8' },
      { id: 'both', label: 'Make both' },
    ],
    assumption_so_far: 'I started research with INT4 weight-only.',
    project: 'Quantization',
    blocking: false,
  },
  answer: null,
  created_at: NOW,
};

export const ideaCard: Card = {
  id: 'i1',
  kind: 'idea',
  version: 1,
  project_id: null,
  state: 'open',
  payload: {
    title: null,
    summary:
      'Why a long prompt delays the first token: prefill is one big parallel pass, decode is many small ones. Research brief is drafted.',
    source: 'Dec 12 note',
    brief_ref: 'brief-1',
  },
  answer: null,
  created_at: NOW,
};

/** Fails runtime validation on purpose: choices are not objects. */
export const invalidCard: Card = {
  id: 'q-broken',
  kind: 'question',
  version: 1,
  project_id: PROJECT_ID,
  state: 'open',
  payload: { prompt: 'Comparison of the two scene orders is ready.', choices: ['no', 'objects'] },
  answer: null,
  created_at: NOW,
};

export const messages: Message[] = [
  {
    id: 'm1',
    role: 'owner',
    project_id: null,
    text: '…why the cache never shrinks at the end of a turn. Also check how vLLM pages it.',
    capture_id: 'cap0',
    spoken_ms: 761000,
    transcription: { state: 'done', progress: 1, failure: null },
    cards: [],
    created_at: '2026-12-16T17:18:00Z',
  },
  {
    id: 'm2',
    role: 'director',
    project_id: PROJECT_ID,
    text: 'Filed into two places: a question on KV cache growth, and a new project, Speculative decoding. Research started.',
    capture_id: 'cap0',
    spoken_ms: null,
    transcription: null,
    cards: [questionCard],
    created_at: '2026-12-16T17:19:00Z',
  },
  {
    id: 'm3',
    role: 'owner',
    project_id: null,
    text: 'Use FP8 for the KV numbers.',
    capture_id: 'cap1',
    spoken_ms: 6000,
    transcription: { state: 'running', progress: 0.62, failure: null },
    cards: [],
    created_at: '2026-12-16T17:19:30Z',
  },
];

export function shellResponse(
  runningTasks: number,
  badge: number,
  activeProjects: Project[] = [project],
): ShellResponse {
  return { badge, active_projects: activeProjects, running_tasks: runningTasks };
}

export function homeResponse(state: 'ready' | 'partial' | 'failed' | 'empty'): HomeResponse {
  if (state === 'empty') {
    return { ready: null, questions: [], ideas: [], messages: [], tasks: [], banners: [] };
  }
  const readyCandidates =
    state === 'ready'
      ? candidates.slice(0, 3)
      : state === 'partial'
        ? candidates.slice(0, 4)
        : candidates;
  return {
    ready: { project, candidates: readyCandidates },
    questions: [questionCard],
    ideas: [ideaCard],
    messages,
    tasks: state === 'ready' ? tasks.slice(0, 2) : tasks,
    banners:
      state === 'ready'
        ? [{ code: 'sample_data', text: 'Sample projects are shown for preview.' }]
        : [
            {
              code: 'model_endpoint_down',
              text: 'The model endpoint timed out twice. Capture still works and queues.',
            },
          ],
  };
}

export function projectResponse(state: 'ready' | 'partial' | 'failed' | 'empty'): ProjectResponse {
  return {
    project,
    candidates,
    tasks: state === 'failed' ? tasks : tasks.slice(0, 2),
    cards: [questionCard, ideaCard, invalidCard],
    messages,
    research: [],
  };
}

export const CAPTION_VTT = `WEBVTT

00:00:00.000 --> 00:00:01.400
Every token you add one row.

00:00:01.400 --> 00:00:02.600
So each new token adds one row to the cache.

00:00:02.600 --> 00:00:04.600
Memory grows in a straight line with context length.

00:00:04.600 --> 00:00:06.000
So the cost is predictable, and the picture is honest.
`;

/* Posters are real frames of the sample video (e2e/fixtures/video.ts). */
