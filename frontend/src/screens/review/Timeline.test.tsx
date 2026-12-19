/**
 * A remark recorded before the video plays is pinned at 0:00 unless the
 * backend says what it named: the pin then sits at the sentence it names,
 * and the open remark quotes it. A remark with no named target says it was
 * about the whole video instead of pretending to start a sentence.
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { Remark, RemarkTarget, Revision } from '../../api/types';
import { Timeline } from './Timeline';

const LINES = [
  {
    id: 'l1',
    written: 'The first scene opens here.',
    spoken: 'The first scene opens here.',
    start_ms: 0,
    end_ms: 2000,
    scene_id: 's1',
    claim_ids: [],
  },
  {
    id: 'l2',
    written: "Engram's lookup reads 24 rows.",
    spoken: "En-gram's lookup reads twenty-four rows.",
    start_ms: 2000,
    end_ms: 4000,
    scene_id: 's1',
    claim_ids: [],
  },
  {
    id: 'l3',
    written: 'The second scene follows.',
    spoken: 'The second scene follows.',
    start_ms: 4000,
    end_ms: 8000,
    scene_id: 's2',
    claim_ids: [],
  },
];

const remarkRow: Remark = {
  id: 'remark-1',
  revision_id: 'r-1',
  at_ms: 0,
  text: 'the lookup should be Engram\u2019s',
  short: 'lookup',
  panel: 'script',
  capture_id: 'cap-1',
};

const quoteTarget: RemarkTarget = {
  id: 'remark-1',
  at_ms: 0,
  quote: 'lookup',
  short: 'lookup',
  panel: 'script',
  kind: 'script',
  line_ids: ['l2'],
  target: 'quote',
};

const revision: Revision = {
  id: 'r-1',
  candidate_id: 'c-1',
  number: 1,
  parent_ids: [],
  branch: false,
  state: 'ready',
  progress: null,
  detail: 'Ready',
  error: null,
  duration_ms: 8000,
  ready_at: '2026-05-06T10:00:00Z',
  change_summary: '',
  cause_quote: null,
  approved_at: null,
  poster_url: null,
  title: 'Truth in status',
  mental_object: {
    summary: '',
    mechanism: '',
    picture: '',
    maps_to: [],
    breaks_at: [],
    viewer_can_predict: [],
  },
  video_url: '/api/media/sample.webm',
  srt_url: null,
  vtt_url: null,
  script: LINES,
  scenes: [
    {
      id: 's1',
      title: 'The stack',
      start_ms: 0,
      end_ms: 4000,
      showing: 'A stack.',
      simplifies: '',
    },
    {
      id: 's2',
      title: 'The table',
      start_ms: 4000,
      end_ms: 8000,
      showing: 'A table.',
      simplifies: '',
    },
  ],
  cues: [],
  claims: [],
  remarks: [remarkRow],
  voice: { model: 'kokoro', voice: 'af_heart' },
  checks: [],
  render_sha256: null,
};

function renderTimeline(overrides: Partial<Parameters<typeof Timeline>[0]> = {}) {
  const onOpenRemark = vi.fn();
  render(
    <Timeline
      revision={revision}
      durationMs={8000}
      timeMs={0}
      activeSceneId="s1"
      activeLineId={null}
      openRemarkId={null}
      onSeek={vi.fn()}
      onOpenRemark={onOpenRemark}
      {...overrides}
    />,
  );
  return { onOpenRemark };
}

describe('remark placement', () => {
  it('pins a pre-play remark at the sentence it names', () => {
    renderTimeline({
      revision: { ...revision, remark_targets: [quoteTarget] },
      openRemarkId: 'remark-1',
    });
    const pin = document.querySelector('[data-testid="remark-pin"][data-at-ms="2000"]');
    expect(pin).toBeTruthy();
    expect(screen.getByTestId('open-remark').textContent).toContain(
      "about: Engram's lookup reads 24 rows.",
    );
  });

  it('says whole video when the remark named no sentence', () => {
    renderTimeline({
      revision: {
        ...revision,
        remark_targets: [{ ...quoteTarget, target: 'whole', line_ids: [] }],
      },
      openRemarkId: 'remark-1',
    });
    expect(screen.getByTestId('open-remark').textContent).toContain('whole video');
    expect(document.querySelector('[data-testid="remark-pin"][data-at-ms="0"]')).toBeTruthy();
  });

  it('keeps a remark recorded while playing where it was recorded', () => {
    const midRow: Remark = { ...remarkRow, at_ms: 5000 };
    renderTimeline({
      revision: { ...revision, remarks: [midRow], remark_targets: [] },
      openRemarkId: 'remark-1',
    });
    expect(document.querySelector('[data-testid="remark-pin"][data-at-ms="5000"]')).toBeTruthy();
    expect(screen.getByTestId('open-remark').textContent).not.toContain('about:');
  });

  it('shows a remark the artifact recorded even without its row', () => {
    const { onOpenRemark } = renderTimeline({
      revision: { ...revision, remarks: [], remark_targets: [quoteTarget] },
    });
    const pin = document.querySelector('[data-testid="remark-pin"][data-at-ms="2000"]');
    expect(pin).toBeTruthy();
    fireEvent.click(pin as Element);
    expect(onOpenRemark).toHaveBeenCalledWith('remark-1');
  });
  it('clusters remarks closer than a label width into one count pin that opens a list', () => {
    const clusteredRemarks: Remark[] = [
      { ...remarkRow, id: 'r1', at_ms: 0, short: 'claim not visible', text: 'First remark' },
      { ...remarkRow, id: 'r2', at_ms: 0, short: 'highlight read layers', text: 'Second remark' },
      { ...remarkRow, id: 'r3', at_ms: 100, short: 'one Qwen, two DeepSeek', text: 'Third remark' },
      { ...remarkRow, id: 'r4', at_ms: 200, short: 'drop most name tags', text: 'Fourth remark' },
      { ...remarkRow, id: 'r5', at_ms: 6000, short: 'good ending', text: 'Far remark' },
    ];
    const { onOpenRemark } = renderTimeline({
      revision: { ...revision, remarks: clusteredRemarks, remark_targets: [] },
      openRemarkId: 'r1',
    });
    const pins = screen.getAllByTestId('remark-pin');
    expect(pins).toHaveLength(2);
    expect(pins[0]?.textContent).toBe('4 remarks');
    expect(pins[0]?.getAttribute('data-remark-cluster')).toBe('true');
    expect(pins[1]?.textContent).toBe('good ending');

    const list = screen.getByTestId('remark-cluster-list');
    expect(list.textContent).toContain('claim not visible — First remark');
    expect(list.textContent).toContain('highlight read layers — Second remark');
    expect(list.textContent).toContain('one Qwen, two DeepSeek — Third remark');
    expect(list.textContent).toContain('drop most name tags — Fourth remark');

    fireEvent.click(pins[0] as Element);
    expect(onOpenRemark).toHaveBeenCalledWith(null);
  });
});

describe('the script track', () => {
  it('shows the written words, not the spoken rendering', () => {
    renderTimeline();
    expect(screen.getByText("Engram's lookup reads 24 rows.")).toBeTruthy();
    expect(screen.queryByText("En-gram's lookup reads twenty-four rows.")).toBeNull();
  });

  it('hides the label of a cue narrower than ~4 characters, keeping its box and tooltip', () => {
    /* ui-review-fit2 item 2: short adjacent cues used to collapse into
       colliding stray fragments ("I", "!", "E"). The box stays (geometry and
       hover), the text goes; wide cues keep theirs. With the default 680 px
       track the 40 ms cue is ~3 px wide. */
    const shortLine = {
      id: 'l4',
      written: 'I',
      spoken: 'I',
      start_ms: 7960,
      end_ms: 8000,
      scene_id: 's2',
      claim_ids: [],
    };
    renderTimeline({ revision: { ...revision, script: [...LINES, shortLine] } });
    const box = document.querySelector('[data-testid="tl-line"][data-line-id="l4"]');
    expect(box).toBeTruthy();
    expect(box?.getAttribute('data-label-hidden')).toBe('true');
    expect(box?.textContent).toBe('');
    expect(box?.getAttribute('title')).toBe('I');
    expect(screen.getByText('The second scene follows.')).toBeTruthy();
  });
});
