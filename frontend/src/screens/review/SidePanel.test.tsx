/**
 * The side panel says what the video actually says: the written script in
 * the script panel and in "Saying", and the claims the revision stands on.
 */

import { render, screen } from '@testing-library/react';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import type { Revision } from '../../api/types';
import { SidePanel } from './SidePanel';

// jsdom has no scrollIntoView; the panel scrolls the active section into view.
beforeAll(() => {
  Element.prototype.scrollIntoView = vi.fn();
});

const CLAIMS = [
  {
    id: 'cl1',
    text: 'One K and V row per token per layer.',
    status: 'sourced' as const,
    quote: null,
    quote_verified: false,
    locator: null,
    source: null,
  },
  {
    id: 'cl2',
    text: 'The cache reads the table in blocks.',
    status: 'sourced' as const,
    quote: null,
    quote_verified: false,
    locator: null,
    source: null,
  },
];

const LINE = {
  id: 'l1',
  written: "Engram's lookup reads 24 rows.",
  spoken: "En-gram's lookup reads twenty-four rows.",
  start_ms: 0,
  end_ms: 8000,
  scene_id: 's1',
  claim_ids: ['cl1', 'cl2'],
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
  script: [LINE],
  scenes: [
    {
      id: 's1',
      title: 'The stack',
      start_ms: 0,
      end_ms: 8000,
      showing: 'A stack.',
      simplifies: '',
    },
  ],
  cues: [],
  claims: CLAIMS,
  remarks: [],
  voice: { model: 'kokoro', voice: 'af_heart' },
  checks: [],
  render_sha256: null,
};

function renderPanel(overrides: Partial<Parameters<typeof SidePanel>[0]> = {}) {
  return render(
    <SidePanel
      revision={revision}
      messages={[]}
      cards={[]}
      activeScene={revision.scenes[0] ?? null}
      activeLine={LINE}
      timeMs={0}
      sceneIndex={0}
      sceneCount={1}
      panelSection="now"
      onSectionChange={vi.fn()}
      {...overrides}
    />,
  );
}

describe('SidePanel', () => {
  it('shows the written words in the script panel', () => {
    renderPanel({ panelSection: 'script' });
    expect(screen.getByText("Engram's lookup reads 24 rows.")).toBeTruthy();
    expect(screen.queryByText("En-gram's lookup reads twenty-four rows.")).toBeNull();
  });

  it('says the written words of the active line, not its spoken rendering', () => {
    renderPanel();
    const saying = screen.getByTestId('panel-saying');
    expect(saying.textContent).toContain("Engram's lookup reads 24 rows.");
    expect(saying.textContent).not.toContain('En-gram');
  });

  it('counts the claims the revision stands on', () => {
    renderPanel({ panelSection: 'claims' });
    // The label appears in the claims panel and inline under the active
    // scene; either way the count and the claims themselves are there.
    expect(screen.getAllByText(/CLAIMS · 2/).length).toBeGreaterThan(0);
    expect(screen.getAllByText('One K and V row per token per layer.').length).toBeGreaterThan(0);
    expect(screen.getAllByText('The cache reads the table in blocks.').length).toBeGreaterThan(0);
  });
});
