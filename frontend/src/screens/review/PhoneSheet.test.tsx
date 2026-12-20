/**
 * PhoneSheet: the snap logic (two positions, flick vs nearest) and the
 * sheet's behaviour — tap toggle, pointer drag, thumbnail ring and pick,
 * the talking row (handoff 20–23, round 5).
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { Candidate, Revision } from '../../api/types';
import type { CaptureController, CaptureSnapshot } from '../../capture/controller';
import {
  centeredScrollDelta,
  clampSheetHeight,
  FLICK_VELOCITY_PX_MS,
  PhoneSheet,
  resolveSheetSnap,
  scrollPlayingThumbIntoView,
} from './PhoneSheet';
import type { ReviewModel } from './useReview';

const SMALL = 240;
const TALL = 480;

const revision: Revision = {
  id: 'r1',
  candidate_id: 'c1',
  number: 3,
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
    breaks_at: [],
    viewer_can_predict: [],
  },
  video_url: '/api/media/sample.webm',
  srt_url: null,
  vtt_url: null,
  script: [],
  scenes: [
    {
      id: 's1',
      title: 'Remember every token',
      start_ms: 0,
      end_ms: 6000,
      showing: '',
      simplifies: '',
    },
  ],
  cues: [],
  claims: [],
  remarks: [],
  voice: { model: 'kokoro', voice: 'af_heart' },
  checks: [],
  render_sha256: null,
};

function readyCandidate(id: string, title: string, position: number): Candidate {
  return {
    id,
    project_id: 'p1',
    title,
    idea: '',
    position,
    latest_ready_revision_id: `${id}-r1`,
    revisions: [],
  };
}

interface HarnessOptions {
  expanded?: boolean;
  recording?: boolean;
  candidates?: Candidate[];
  candidateId?: string;
  onPickVideo?: (id: string) => void;
  setSheetExpanded?: (expanded: boolean) => void;
  snapshot?: Partial<CaptureSnapshot>;
}

function Harness({
  expanded = false,
  recording = false,
  candidates = [readyCandidate('c1', 'Growing shelf', 1)],
  candidateId = 'c1',
  onPickVideo = vi.fn(),
  setSheetExpanded = vi.fn(),
  snapshot = {},
}: HarnessOptions = {}) {
  const model = {
    projectQuery: { data: { cards: [], messages: [] } },
    project: null,
    candidates,
    candidate: candidates.find((item) => item.id === candidateId) ?? null,
    candidateId,
    selectCandidate: vi.fn(),
    selectNeighbor: vi.fn(),
    revisionId: 'r1',
    revisionQuery: {},
    revision,
    durationMs: 6000,
    timeMs: 0,
    setTimeMs: vi.fn(),
    playing: false,
    setPlaying: vi.fn(),
    panelSection: 'now',
    setPanelSection: vi.fn(),
    sheetExpanded: expanded,
    setSheetExpanded,
    openRemarkId: null,
    setOpenRemarkId: vi.fn(),
    activeScene: revision.scenes[0] ?? null,
    activeLine: null,
  } as unknown as ReviewModel;

  const controller = {
    getSnapshot: () => ({ state: recording ? 'recording' : 'idle' }),
    pause: vi.fn(),
    resume: vi.fn(),
  } as unknown as CaptureController;
  const fullSnapshot = {
    state: 'idle',
    elapsedMs: 0,
    savedThroughMs: 0,
    level: 0,
    micOk: false,
    error: null,
    notice: null,
    gap: null,
    suspendedNotice: false,
    recovery: [],
    ...snapshot,
  } as unknown as CaptureSnapshot;

  render(
    <PhoneSheet
      model={model}
      recording={recording}
      snapshot={fullSnapshot}
      controller={controller}
      showPlayer
      onTogglePlay={vi.fn()}
      onSeek={vi.fn()}
      onTalkToggle={vi.fn()}
      onPickVideo={onPickVideo}
    />,
  );
  return { controller, setSheetExpanded, onPickVideo };
}

describe('resolveSheetSnap (two positions, flick vs nearest)', () => {
  it('a quick flick up moves to tall even from the bottom', () => {
    expect(resolveSheetSnap(SMALL, SMALL, TALL, FLICK_VELOCITY_PX_MS)).toBe('tall');
    expect(resolveSheetSnap(SMALL, SMALL, TALL, 1.2)).toBe('tall');
  });

  it('a quick flick down moves to small even from the top', () => {
    expect(resolveSheetSnap(TALL, SMALL, TALL, -FLICK_VELOCITY_PX_MS)).toBe('small');
    expect(resolveSheetSnap(TALL, SMALL, TALL, -1.2)).toBe('small');
  });

  it('a slow drag snaps to the nearer position; a tie stays small', () => {
    expect(resolveSheetSnap(SMALL + 10, SMALL, TALL, 0)).toBe('small');
    expect(resolveSheetSnap(SMALL + 100, SMALL, TALL, 0)).toBe('small'); // 100 <= 140
    expect(resolveSheetSnap(SMALL + 141, SMALL, TALL, 0)).toBe('tall');
    expect(resolveSheetSnap(SMALL + (TALL - SMALL) / 2, SMALL, TALL, 0)).toBe('small');
  });

  it('slow drags with tiny velocity keep snapping by distance', () => {
    expect(resolveSheetSnap(TALL, SMALL, TALL, 0.1)).toBe('tall');
    expect(resolveSheetSnap(SMALL, SMALL, TALL, -0.1)).toBe('small');
  });

  it('clampSheetHeight keeps the sheet between the two positions', () => {
    expect(clampSheetHeight(100, SMALL, TALL)).toBe(SMALL);
    expect(clampSheetHeight(900, SMALL, TALL)).toBe(TALL);
    expect(clampSheetHeight(300, SMALL, TALL)).toBe(300);
  });
});

describe('thumbnail row scrolling (walk-fixes2)', () => {
  it('centeredScrollDelta centres the thumb and scrolls right for later ones', () => {
    // A 30 px thumb in a 200 px row: centred means left = (200 - 30) / 2.
    expect(centeredScrollDelta(0, 85, 200, 30)).toBe(0);
    // A thumb further right needs a positive scrollLeft.
    expect(centeredScrollDelta(0, 260, 200, 30)).toBe(175);
    // The row's own offset cancels out: only the relative left matters.
    expect(centeredScrollDelta(20, 280, 200, 30)).toBe(175);
    // A thumb left of centre gives a negative delta (the browser clamps).
    expect(centeredScrollDelta(0, 0, 200, 30)).toBe(-85);
  });

  it('scrollPlayingThumbIntoView scrolls the row so the playing thumb is centred', () => {
    const row = document.createElement('div');
    const first = document.createElement('button');
    const playing = document.createElement('button');
    first.dataset.candidateId = 'c1';
    playing.dataset.candidateId = 'c2';
    playing.dataset.playing = 'true';
    row.append(first, playing);
    let scrollLeft = 0;
    Object.defineProperty(row, 'scrollLeft', {
      get: () => scrollLeft,
      set: (value: number) => {
        scrollLeft = value;
      },
    });
    Object.defineProperty(row, 'clientWidth', { value: 200 });
    row.getBoundingClientRect = () => ({ left: 16 }) as DOMRect;
    first.getBoundingClientRect = () => ({ left: 16, width: 30 }) as DOMRect;
    playing.getBoundingClientRect = () => ({ left: 260, width: 30 }) as DOMRect;
    scrollPlayingThumbIntoView(row, 'c2');
    expect(scrollLeft).toBe(159);
  });

  it('scrollPlayingThumbIntoView does nothing without a row or a playing thumb', () => {
    scrollPlayingThumbIntoView(null, 'c1');
    const row = document.createElement('div');
    row.append(document.createElement('button'));
    scrollPlayingThumbIntoView(row, 'c1'); // no [data-playing] thumb
    expect(row.scrollLeft).toBe(0);
  });
});

describe('PhoneSheet behaviour', () => {
  it('a tap on the handle toggles between the two positions', () => {
    const { setSheetExpanded } = Harness({ expanded: false });
    fireEvent.click(screen.getByLabelText('Pull up sheet'));
    expect(setSheetExpanded).toHaveBeenCalledWith(true);
  });

  it('a slow drag up snaps to tall; a slow drag down snaps to small', () => {
    const up = Harness({ expanded: false });
    const handle = screen.getByLabelText('Pull up sheet');
    fireEvent.pointerDown(handle, { pointerId: 1, clientY: 400 });
    fireEvent.pointerMove(handle, { pointerId: 1, clientY: 100 });
    fireEvent.pointerUp(handle, { pointerId: 1, clientY: 100 });
    expect(up.setSheetExpanded).toHaveBeenCalledWith(true);

    vi.mocked(up.setSheetExpanded).mockClear();
    const handleDown = screen.getByLabelText('Pull up sheet');
    fireEvent.pointerDown(handleDown, { pointerId: 1, clientY: 100 });
    fireEvent.pointerMove(handleDown, { pointerId: 1, clientY: 600 });
    fireEvent.pointerUp(handleDown, { pointerId: 1, clientY: 600 });
    expect(up.setSheetExpanded).toHaveBeenCalledWith(false);
  });

  it('the drag does not also fire the tap toggle afterwards', () => {
    const { setSheetExpanded } = Harness({ expanded: false });
    const handle = screen.getByLabelText('Pull up sheet');
    fireEvent.pointerDown(handle, { pointerId: 1, clientY: 400 });
    fireEvent.pointerMove(handle, { pointerId: 1, clientY: 50 });
    fireEvent.pointerUp(handle, { pointerId: 1, clientY: 50 });
    fireEvent.click(handle); // browsers fire click after pointerup
    expect(setSheetExpanded).toHaveBeenCalledTimes(1);
  });

  it('shows the project videos as thumbnails with the playing one ringed', () => {
    Harness({
      candidates: [
        readyCandidate('c1', 'Growing shelf', 1),
        readyCandidate('c2', 'Bytes per token', 2),
      ],
      candidateId: 'c2',
    });
    const thumbs = screen.getAllByTestId('phone-video-thumb');
    expect(thumbs).toHaveLength(2);
    expect(thumbs[0]?.getAttribute('data-playing')).toBe('false');
    expect(thumbs[1]?.getAttribute('data-playing')).toBe('true');
    expect(screen.getByTestId('phone-video-title').textContent).toBe('Bytes per token');
    expect(screen.getByTestId('phone-rev-line').textContent).toBe('rev 3 · 2 of 2 ready');
  });

  it('tapping a thumbnail picks that video', () => {
    const onPickVideo = vi.fn();
    Harness({
      candidates: [
        readyCandidate('c1', 'Growing shelf', 1),
        readyCandidate('c2', 'Bytes per token', 2),
      ],
      onPickVideo,
    });
    const thumbs = screen.getAllByTestId('phone-video-thumb');
    fireEvent.click(thumbs[0] as HTMLElement);
    expect(onPickVideo).toHaveBeenCalledWith('c1');
  });

  it('eight videos: the thumbs sit in one scrolling row beside the title', () => {
    /* walk-fixes2: the row used to squeeze the title to "Key ..." with
       the rev line wrapped. The thumbs now live in their own sideways-
       scrolling row; the title and rev keep a minimum width. */
    const candidates = Array.from({ length: 8 }, (_, index) =>
      readyCandidate(`c${index + 1}`, `Video ${index + 1}`, index + 1),
    );
    Harness({ candidates, candidateId: 'c4' });
    const row = screen.getByTestId('phone-thumbs-row');
    expect(row.querySelectorAll('[data-testid="phone-video-thumb"]')).toHaveLength(8);
    expect(row.querySelector('[data-candidate-id="c4"]')?.getAttribute('data-playing')).toBe(
      'true',
    );
    // The title and the rev line stay outside the scrolling row.
    expect(row.contains(screen.getByTestId('phone-video-title'))).toBe(false);
    expect(row.contains(screen.getByTestId('phone-rev-line'))).toBe(false);
    expect(screen.getByTestId('phone-video-title').textContent).toBe('Video 4');
    expect(screen.getByTestId('phone-rev-line').textContent).toBe('rev 3 · 8 of 8 ready');
  });

  it('while talking: the mic becomes Stop and the pin line names the anchor', () => {
    const { controller } = Harness({
      recording: true,
      snapshot: { elapsedMs: 12_000, savedThroughMs: 10_000, level: 0.4, micOk: true },
    });
    expect(screen.getByTestId('phone-talking-note').textContent).toContain(
      'Talking about Growing shelf rev 3',
    );
    expect(screen.getByTestId('phone-talking-note').textContent).toContain('pinned to 0:00');
    expect(screen.getByTestId('phone-elapsed').textContent).toBe('0:12');
    expect(screen.getByTestId('phone-saved-through').textContent).toBe('saved through 0:10');
    expect(screen.getByTestId('phone-dock-mic').getAttribute('aria-label')).toBe(
      'Stop talking and send',
    );
    expect(screen.queryByTestId('phone-pin-note')).toBeNull();
    fireEvent.click(screen.getByTestId('phone-talking-pause'));
    expect(controller.pause).toHaveBeenCalled();
  });

  it('the transport is present in both positions', () => {
    Harness({ expanded: false });
    expect(screen.getByTestId('phone-seek-back')).toBeTruthy();
    expect(screen.getByTestId('phone-play-toggle')).toBeTruthy();
    expect(screen.getByTestId('phone-seek-forward')).toBeTruthy();
    expect(screen.getByTestId('phone-dock-mic')).toBeTruthy();
    expect(screen.getByTestId('phone-scene-label').textContent).toBe(
      'Scene 1 of 1 · Remember every token',
    );
  });
});
