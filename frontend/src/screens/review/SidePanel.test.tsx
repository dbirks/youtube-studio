/**
 * The side panel says what the video actually says: the written script in
 * the script panel and in "Saying", and the claims the revision stands on.
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { Revision } from '../../api/types';
import { formatSourceLinkLabel, SidePanel, sceneFactText } from './SidePanel';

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

  it('shows the scene picture only when the scene has real facts', () => {
    // The fixture scene states showing but simplifies is empty: the empty
    // row is hidden rather than shown as an empty block (review-truth 2).
    renderPanel();
    expect(screen.getByTestId('panel-showing').textContent).toBe('A stack.');
    expect(screen.queryByText('WHERE THE PICTURE SIMPLIFIES')).toBeNull();
  });

  it("hides the old fallback writer's filler instead of showing it as scene facts", () => {
    const fillerScene = {
      id: 's1',
      title: 'Scene 1',
      start_ms: 0,
      end_ms: 8000,
      showing: 'The one object on screen, changing across the scenes',
      simplifies: 'The detail the abstraction hides',
    };
    renderPanel({ revision: { ...revision, scenes: [fillerScene] }, activeScene: fillerScene });
    expect(screen.queryByTestId('panel-showing')).toBeNull();
    expect(screen.queryByText('WHERE THE PICTURE SIMPLIFIES')).toBeNull();
    expect(screen.queryByText('The one object on screen, changing across the scenes')).toBeNull();

    expect(sceneFactText('  The detail the abstraction hides  ')).toBe('');
    expect(sceneFactText('A stack.')).toBe('A stack.');
  });

  it('counts the claims the revision stands on', () => {
    renderPanel({ panelSection: 'claims' });
    // The label appears in the claims panel and inline under the active
    // scene; either way the count and the claims themselves are there.
    expect(screen.getAllByText(/CLAIMS · 2/).length).toBeGreaterThan(0);
    expect(screen.getAllByText('One K and V row per token per layer.').length).toBeGreaterThan(0);
    expect(screen.getAllByText('The cache reads the table in blocks.').length).toBeGreaterThan(0);
  });

  it('formats claim URLs as short site name + title instead of raw URLs', () => {
    expect(
      formatSourceLinkLabel({
        id: 's1',
        title: 'https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214/raw/main/config.json',
        url: 'https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214/raw/main/config.json',
        retrieved_at: '2026-12-18T01:16:09Z',
      }),
    ).toBe('Hugging Face · DeepSeek-V4.1-Flash-1214/config.json');

    expect(
      formatSourceLinkLabel({
        id: 's2',
        title:
          'https://raw.githubusercontent.com/huggingface/transformers/main/src/transformers/models/qwen4_moe/modeling_qwen4_moe.py',
        url: 'https://raw.githubusercontent.com/huggingface/transformers/main/src/transformers/models/qwen4_moe/modeling_qwen4_moe.py',
        retrieved_at: '2026-12-18T01:16:21Z',
      }),
    ).toBe('GitHub · transformers/modeling_qwen4_moe.py');

    expect(
      formatSourceLinkLabel({
        id: 's3',
        title:
          '[2601.07372] Conditional Memory via Scalable Lookup: A New Axis of Sparsity for Large Language Models',
        url: 'https://arxiv.org/abs/2601.07372',
        retrieved_at: '2026-12-18T01:12:11Z',
      }),
    ).toMatch(/^arXiv · Conditional Memory via Scalable/);
  });

  it('renders short link text for claims without raw https URLs and scrolls internally', () => {
    const scrollIntoViewSpy = vi.fn();
    Element.prototype.scrollIntoView = scrollIntoViewSpy;
    const rawUrlClaim = {
      id: 'cl-raw',
      text: 'Config lists two engram tables.',
      status: 'sourced' as const,
      quote: null,
      quote_verified: true,
      locator: null,
      source: {
        id: 'src-hf',
        title: 'https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214/raw/main/config.json',
        url: 'https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214/raw/main/config.json',
        retrieved_at: '2026-12-18T01:16:09Z',
      },
    };
    const revWithUrlClaim: Revision = {
      ...revision,
      claims: [rawUrlClaim],
      script: [{ ...LINE, claim_ids: ['cl-raw'] }],
    };
    renderPanel({ revision: revWithUrlClaim });

    const links = screen.getAllByRole('link', {
      name: 'Hugging Face · DeepSeek-V4.1-Flash-1214/config.json',
    });
    expect(links.length).toBeGreaterThan(0);
    expect(links[0]?.getAttribute('href')).toBe(
      'https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214/raw/main/config.json',
    );
    expect(screen.queryByText(/https:\/\//)).toBeNull();

    fireEvent.click(screen.getByRole('tab', { name: 'Claims' }));
    expect(scrollIntoViewSpy).not.toHaveBeenCalled();
  });
});
