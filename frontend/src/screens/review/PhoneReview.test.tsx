import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { describe, expect, it, vi } from 'vitest';
import type { Candidate, Revision } from '../../api/types';
import type { CaptureController, CaptureSnapshot } from '../../capture/controller';
import { PhoneReview } from './PhoneReview';
import type { PanelSection, ReviewModel } from './useReview';

const revision: Revision = {
  id: 'r1',
  candidate_id: 'c1',
  number: 1,
  parent_ids: [],
  branch: false,
  state: 'ready',
  progress: null,
  detail: '',
  error: null,
  duration_ms: 6000,
  ready_at: '2026-12-16T17:00:00Z',
  change_summary: '',
  cause_quote: null,
  approved_at: null,
  poster_url: null,
  title: 'Growing shelf',
  mental_object: {
    summary: 'A shelf with one row per token.',
    mechanism: '',
    picture: '',
    maps_to: [],
    breaks_at: ['Paged blocks round up to 16 tokens.'],
    viewer_can_predict: [],
  },
  video_url: '/api/media/sample.webm',
  srt_url: null,
  vtt_url: null,
  script: [
    {
      id: 'l1',
      written: 'Every token adds one row.',
      spoken: 'Every token adds one row.',
      start_ms: 0,
      end_ms: 2000,
      scene_id: 's1',
      claim_ids: ['cl1'],
    },
  ],
  scenes: [
    {
      id: 's1',
      title: 'Remember every token',
      start_ms: 0,
      end_ms: 6000,
      showing: 'A shelf.',
      simplifies: 'One row per layer.',
    },
  ],
  cues: [],
  claims: [
    {
      id: 'cl1',
      text: 'One K and V row per token per layer.',
      status: 'sourced',
      quote: null,
      quote_verified: false,
      locator: null,
      source: null,
    },
  ],
  remarks: [],
  voice: { model: 'kokoro', voice: 'af_heart' },
  checks: [],
  render_sha256: null,
};

function Harness({
  snapshot: snapshotOverride,
  candidates,
  sheetExpanded: sheetExpandedInitial = true,
}: {
  snapshot?: Partial<CaptureSnapshot>;
  candidates?: Candidate[];
  sheetExpanded?: boolean;
} = {}) {
  const [panelSection, setPanelSection] = useState<PanelSection>('now');
  const [sheetExpanded, setSheetExpanded] = useState(sheetExpandedInitial);
  const model = {
    projectQuery: {
      data: {
        cards: [],
        messages: [
          {
            id: 'm1',
            role: 'director',
            project_id: 'p1',
            text: 'Re-rendered.',
            capture_id: null,
            spoken_ms: null,
            transcription: null,
            cards: [],
            created_at: '',
          },
        ],
      },
    },
    project: null,
    candidates: candidates ?? [],
    candidate: (candidates ?? [])[0] ?? null,
    candidateId: 'c1',
    revisionSummary: null,
    revision,
    revisionQuery: {},
    durationMs: 6000,
    timeMs: 0,
    setTimeMs: vi.fn(),
    playing: false,
    setPlaying: vi.fn(),
    activeScene: revision.scenes[0] ?? null,
    activeLine: revision.script[0] ?? null,
    openRemarkId: null,
    setOpenRemarkId: vi.fn(),
    panelSection,
    setPanelSection,
    sheetExpanded,
    setSheetExpanded,
    selectCandidate: vi.fn(),
    selectNeighbor: vi.fn(),
  } as unknown as ReviewModel;

  const controller = {
    getSnapshot: () => ({}),
  } as unknown as CaptureController;
  const snapshot = {
    state: 'idle',
    elapsedMs: 0,
    savedThroughMs: 0,
    error: null,
    notice: null,
    gap: null,
    suspendedNotice: false,
    recovery: [],
    ...snapshotOverride,
  } as unknown as CaptureSnapshot;

  return (
    <PhoneReview
      model={model}
      videoRef={{ current: null }}
      onTimeChange={vi.fn()}
      onPlayStateChange={vi.fn()}
      onTogglePlay={vi.fn()}
      controller={controller}
      snapshot={snapshot}
      recording={false}
      onTalkToggle={vi.fn()}
    />
  );
}

describe('PhoneReview panel tabs', () => {
  it('switches sheet content when tapping Model, Claims, Script, and Director', () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/projects/p1/review']}>
          <Routes>
            <Route path="/projects/:projectId/review" element={<Harness />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(screen.getByTestId('phone-panel-now')).toBeTruthy();

    fireEvent.click(screen.getByRole('tab', { name: 'Model' }));
    expect(screen.getByTestId('phone-panel-model')).toBeTruthy();
    expect(screen.getByText('A shelf with one row per token.')).toBeTruthy();

    fireEvent.click(screen.getByRole('tab', { name: 'Claims' }));
    expect(screen.getByTestId('phone-panel-claims')).toBeTruthy();
    expect(screen.getByText('One K and V row per token per layer.')).toBeTruthy();

    fireEvent.click(screen.getByRole('tab', { name: 'Script' }));
    expect(screen.getByTestId('phone-panel-script')).toBeTruthy();
    expect(screen.getByText('Every token adds one row.')).toBeTruthy();

    fireEvent.click(screen.getByRole('tab', { name: 'Director' }));
    expect(screen.getByTestId('phone-panel-director')).toBeTruthy();
    expect(screen.getByText('Re-rendered.')).toBeTruthy();
  });

  it('shows the sent line in the sheet once a remark is sent (small-ui-left item 4)', () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/projects/p1/review']}>
          <Routes>
            <Route
              path="/projects/:projectId/review"
              element={
                <Harness
                  snapshot={{
                    state: 'sent',
                    serverStatus: {
                      state: 'finalized',
                      audioProblem: null,
                      transcription: 'done',
                      transcriptionFailure: null,
                      reply: null,
                    },
                  }}
                />
              }
            />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const status = screen.getByTestId('phone-dock-status');
    expect(status.textContent).toContain('Sent to the director.');
    expect(screen.queryByTestId('phone-dock-reply-link')).toBeNull();
  });

  it('shows the director reply and the conversation link in the sheet', () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/projects/p1/review']}>
          <Routes>
            <Route
              path="/projects/:projectId/review"
              element={
                <Harness
                  snapshot={{
                    state: 'sent',
                    serverStatus: {
                      state: 'finalized',
                      audioProblem: null,
                      transcription: 'done',
                      transcriptionFailure: null,
                      reply: {
                        message_id: 'm2',
                        text: 'Recorded your review notes: two changes queued.',
                        project_id: null,
                      },
                    },
                  }}
                />
              }
            />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const status = screen.getByTestId('phone-dock-status');
    expect(screen.getByTestId('phone-dock-reply').textContent).toContain(
      'Recorded your review notes: two changes queued.',
    );
    expect(status.textContent).not.toContain('Sent to the director.');
    const link = screen.getByTestId('phone-dock-reply-link');
    expect(link.getAttribute('href')).toBe('/conversation');
  });
});

describe('PhoneReview first-visit hint (screen 23)', () => {
  const twoCandidates: Candidate[] = [
    {
      id: 'c1',
      project_id: 'p1',
      title: 'Growing shelf',
      idea: '',
      position: 1,
      latest_ready_revision_id: 'r1',
      revisions: [],
    },
    {
      id: 'c2',
      project_id: 'p1',
      title: 'Bytes per token',
      idea: '',
      position: 2,
      latest_ready_revision_id: 'r2',
      revisions: [],
    },
  ];

  function renderHint(candidates: Candidate[] = twoCandidates) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/projects/p1/review']}>
          <Routes>
            <Route
              path="/projects/:projectId/review"
              element={<Harness candidates={candidates} sheetExpanded={false} />}
            />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it('shows the hint once on a first visit and remembers the dismissal', () => {
    window.localStorage.clear();
    renderHint();
    const hint = screen.getByTestId('phone-review-hint');
    expect(hint.textContent).toContain('Swipe sideways or tap a thumbnail');

    // Tapping a thumbnail dismisses it and remembers.
    const thumbs = screen.getAllByTestId('phone-video-thumb');
    expect(thumbs.length).toBe(2);
    fireEvent.click(thumbs[1] as HTMLElement);
    expect(screen.queryByTestId('phone-review-hint')).toBeNull();
    expect(window.localStorage.getItem('studio:phone-review-hint:seen')).toBe('1');

    // A later visit stays quiet.
    renderHint();
    expect(screen.queryByTestId('phone-review-hint')).toBeNull();
    window.localStorage.clear();
  });

  it('stays quiet for a project with a single video', () => {
    window.localStorage.clear();
    renderHint([twoCandidates[0] as Candidate]);
    expect(screen.queryByTestId('phone-review-hint')).toBeNull();
    window.localStorage.clear();
  });
});
