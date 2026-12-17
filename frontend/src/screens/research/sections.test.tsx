/**
 * The research page sections the usage review changed: task findings show
 * one plain sentence with the whole finding behind "Show all"; failed and
 * partial tasks say what is missing; open points hold only real questions;
 * assumptions live under "WHAT I ASSUME FOR NOW". SAMPLE data throughout.
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { AssumptionsSection, OpenPointsSection, TasksSection } from './sections';
import type { ResearchTask } from './types';

/* SAMPLE finding, shaped like the wall of Markdown the owner reported. */
const SAMPLE_SUMMARY = [
  '## Final summary',
  '',
  '### Dated release inventory',
  '',
  '**Newest official release: Qwen3-30B-A3B-Instruct-2507 (July 2025).**',
  '',
  'HF community quants: unsloth, AtomicChat, Bartowski.',
].join('\n');

function task(overrides: Partial<ResearchTask>): ResearchTask {
  return {
    id: 't1',
    title: 'Inventory the releases',
    goal: 'Find the newest official release.',
    state: 'done',
    progress: 1,
    result: 'done',
    reason: null,
    summary: null,
    started_at: null,
    finished_at: null,
    ...overrides,
  };
}

describe('TasksSection', () => {
  it('shows the first real sentence, not the Markdown wall', () => {
    render(<TasksSection tasks={[task({ id: 't1', summary: SAMPLE_SUMMARY })]} />);
    expect(screen.getByTestId('task-preview').textContent).toBe(
      'Newest official release: Qwen3-30B-A3B-Instruct-2507 (July 2025).',
    );
    expect(screen.queryByText(/## Final summary/)).toBeNull();
    expect(screen.queryByTestId('task-full')).toBeNull();
  });

  it('renders the whole finding safely on "Show all"', () => {
    render(<TasksSection tasks={[task({ id: 't1', summary: SAMPLE_SUMMARY })]} />);
    fireEvent.click(screen.getByTestId('task-show-all'));
    const full = screen.getByTestId('task-full');
    expect(full.querySelector('h4')?.textContent).toBe('Final summary');
    expect(full.querySelector('strong')?.textContent).toBe(
      'Newest official release: Qwen3-30B-A3B-Instruct-2507 (July 2025).',
    );
    expect(full.querySelector('script')).toBeNull();
    fireEvent.click(screen.getByTestId('task-show-all'));
    expect(screen.queryByTestId('task-full')).toBeNull();
  });

  it('a failed task says in one sentence what went wrong', () => {
    render(
      <TasksSection
        tasks={[task({ id: 't2', result: 'failed', state: 'failed', reason: 'Search timed out.' })]}
      />,
    );
    expect(screen.getByTestId('task-reason').textContent).toBe('Search timed out.');
    expect(screen.queryByTestId('task-show-all')).toBeNull();
  });

  it('a partial task shows what it found and what is missing', () => {
    render(
      <TasksSection
        tasks={[
          task({
            id: 't3',
            result: 'partial',
            state: 'failed',
            reason: 'The search timed out before the inventory was checked.',
            summary: 'The Qwen table spec was found. It packs rows per head.',
          }),
        ]}
      />,
    );
    expect(screen.getByTestId('task-preview').textContent).toBe('The Qwen table spec was found.');
    expect(screen.getByTestId('task-reason').textContent).toBe(
      'The search timed out before the inventory was checked.',
    );
  });
});

describe('OpenPointsSection', () => {
  it('holds only real questions; the section hides when there are none', () => {
    const { rerender } = render(<OpenPointsSection points={[]} />);
    expect(screen.queryByTestId('research-open-points')).toBeNull();
    rerender(
      <OpenPointsSection
        points={[
          {
            prompt: 'Which scope first?',
            choices: [{ id: 'a', label: 'Lookup first' }],
            assumption: 'Explain lookup tables first.',
          },
        ]}
      />,
    );
    expect(screen.getByTestId('research-open-points').textContent).toContain('Which scope first?');
    // The assumption is not repeated here: it lives under its own heading.
    expect(screen.queryByText(/For now/)).toBeNull();
  });
});

describe('AssumptionsSection', () => {
  it('shows the assumptions under WHAT I ASSUME FOR NOW, hidden when empty', () => {
    const { rerender } = render(<AssumptionsSection assumptions={[]} />);
    expect(screen.queryByTestId('research-assumptions')).toBeNull();
    rerender(<AssumptionsSection assumptions={['Start with the primary mechanism.']} />);
    expect(screen.getByTestId('research-assumptions').textContent).toContain(
      'WHAT I ASSUME FOR NOW',
    );
    expect(screen.getByTestId('research-assumptions').textContent).toContain(
      'Start with the primary mechanism.',
    );
  });
});
