import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import type { ComponentProps } from 'react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';
import type { ActivityItem, Task } from '../../api/types';
import { plainTechnicalFailure } from './failureText';
import { formatClock } from './format';
import { HomeAside } from './HomeAside';

function asideWith(props: Partial<ComponentProps<typeof HomeAside>> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <HomeAside messages={[]} tasks={[]} banners={[]} columnCardIds={new Set()} {...props} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function failedResearchTask(overrides: Partial<Task> = {}): Task {
  return {
    id: 't-fail',
    run_id: 'run1',
    project_id: 'p1',
    parent_id: null,
    title: 'What does the newest DeepSeek release store in its lookup table?',
    goal: 'Read the release notes.',
    capabilities: ['web.fetch'],
    state: 'failed',
    progress: null,
    detail: '',
    error: null,
    started_at: null,
    finished_at: null,
    ...overrides,
  };
}

describe('HomeAside', () => {
  it('shows the timestamp on both owner and director bubbles', () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const ownerAt = '2026-12-16T17:18:00Z';
    const directorAt = '2026-12-16T17:19:00Z';
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <HomeAside
            messages={[
              {
                id: 'm1',
                role: 'owner',
                project_id: 'p1',
                text: 'Owner note',
                capture_id: null,
                spoken_ms: null,
                transcription: null,
                cards: [],
                created_at: ownerAt,
              },
              {
                id: 'm2',
                role: 'director',
                project_id: 'p1',
                text: 'Director reply',
                capture_id: null,
                spoken_ms: null,
                transcription: null,
                cards: [],
                created_at: directorAt,
              },
            ]}
            tasks={[]}
            banners={[]}
            columnCardIds={new Set()}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(screen.getByTestId('conv-owner').textContent).toContain(`You · ${formatClock(ownerAt)}`);
    expect(screen.getByTestId('conv-director').textContent).toContain(
      `Director · ${formatClock(directorAt)}`,
    );
  });
});

describe('HomeAside failed research questions', () => {
  it('turns a raw 429 dump into one plain line, dump behind Details', () => {
    /* ui-walk item 2: Home listed the server's technical body verbatim
       ("status_code: 429, model_name: …, body: {'message': 'backend at
       capacity', …}"). The row now says the busy server plainly, with the
       dump behind "Show details" — the backend's own wording. */
    const raw =
      "status_code: 429, model_name: qwen4-35b-a3b, body: {'message': 'backend at capacity', 'type': 'collective_error'}";
    asideWith({ tasks: [failedResearchTask({ error: raw })] });

    const row = screen.getByTestId('working-failure-technical');
    /* The first line read is the plain sentence, never the dump. */
    expect(row.querySelector('.revision-failure__summary')?.textContent).toBe(
      'The model server was busy; try again in a few minutes.',
    );
    const details = row.querySelector('.revision-failure__details');
    expect(details).not.toBeNull();
    expect((details as HTMLDetailsElement).open).toBe(false);
    expect(row.querySelector('.revision-failure__full')?.textContent).toBe(raw);
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
  });

  it('shows one short muted line, the full failure behind Details, and Retry', () => {
    const long =
      'This fetch batch only reached two model pages, one file tree, and two raw config.json files. ' +
      'It does not re-verify the deeper claims about the PLE table layout. ' +
      'The remaining sources were never fetched, so the answer stays incomplete.';
    asideWith({ tasks: [failedResearchTask({ error: long })] });

    const summary = document.querySelector('.revision-failure__summary');
    expect(summary).not.toBeNull();
    /* One plain line: the first sentence, capped near 90 characters. */
    expect((summary?.textContent ?? '').length).toBeLessThanOrEqual(90);
    expect(summary?.textContent).toContain('This fetch batch only reached two model pages');
    /* The raw failure is not the first thing read: it sits in a collapsed
       "Show details" (home-truth item 1). */
    const details = document.querySelector('.revision-failure__details');
    expect(details).not.toBeNull();
    expect((details as HTMLDetailsElement).open).toBe(false);
    expect(document.querySelector('.revision-failure__full')?.textContent).toBe(long);
    /* The line is the muted detail style, never the orange needs-you style. */
    expect(document.querySelector('.working__detail--failed')).toBeNull();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
  });

  it('shows a single short failure as the plain line with no Details', () => {
    asideWith({
      tasks: [failedResearchTask({ error: 'Model endpoint timed out twice; partial notes kept.' })],
    });
    expect(screen.getByText('Model endpoint timed out twice; partial notes kept.')).toBeTruthy();
    expect(document.querySelector('.revision-failure__details')).toBeNull();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
  });

  it('says the task failed when the server gave no error text', () => {
    asideWith({ tasks: [failedResearchTask()] });
    expect(screen.getByText('The task failed.')).toBeTruthy();
    expect(screen.queryByText(/The render failed/)).toBeNull();
  });
});

describe('HomeAside working now', () => {
  it('counts the rows it lists: running work plus failed tasks as "need you"', () => {
    /* ui-walk item 11: "WORKING NOW · 0" once sat above four failed rows.
       The header count now matches the rows listed below it: running work
       keeps the WORKING NOW count, failed rows are "need you" work and are
       never counted as running — but are always said. */
    const activity: ActivityItem[] = [
      {
        kind: 'task',
        id: 'a1',
        label: 'Which DeepSeek release ships the table?',
        detail: 'Reading dl.acm.org',
        state: 'running',
        started_at: null,
        project_id: 'p1',
        project_title: 'Lookup tables',
        task_id: 't1',
        progress: 0.4,
      },
      {
        kind: 'phase',
        id: 'a2',
        label: 'Planning research tasks',
        detail: '',
        state: 'researching',
        started_at: null,
        project_id: 'p1',
        project_title: 'Lookup tables',
        task_id: null,
        progress: null,
      },
    ];
    asideWith({ activity, tasks: [failedResearchTask({ error: 'Boom.' })] });
    expect(screen.getByText(/WORKING NOW · 2 · 1 NEED YOU/)).toBeTruthy();
    expect(screen.getAllByTestId('working-row')).toHaveLength(3);
  });

  it('says "Nothing running · N need you" when only failed tasks are listed', () => {
    asideWith({
      activity: [],
      tasks: [
        failedResearchTask({ id: 't1', error: 'Boom.' }),
        failedResearchTask({ id: 't2', error: null }),
      ],
    });
    expect(screen.getByText(/NOTHING RUNNING · 2 NEED YOU/)).toBeTruthy();
    expect(screen.getAllByTestId('working-row')).toHaveLength(2);
    expect(screen.queryByText('Nothing running.')).toBeNull();
  });

  it('keeps the plain count when nothing needs attention', () => {
    asideWith({ activity: [], tasks: [] });
    expect(screen.getByText(/WORKING NOW · 0/)).toBeTruthy();
    expect(screen.getByText('Nothing running.')).toBeTruthy();
  });
});

describe('plainTechnicalFailure', () => {
  it('maps the live 429 body to the backend\u2019s plain sentence', () => {
    expect(
      plainTechnicalFailure(
        "status_code: 429, model_name: qwen4-35b-a3b, body: {'message': 'backend at capacity', 'type': 'collective_error'}",
      ),
    ).toBe('The model server was busy; try again in a few minutes.');
    expect(plainTechnicalFailure('Status_code: 503, body: {"error": "overloaded"}')).toBe(
      'The model server was busy; try again in a few minutes.',
    );
  });

  it('maps the other known technical failures', () => {
    expect(plainTechnicalFailure('ModelRateLimitError: rate limit exceeded')).toBe(
      'The model server was busy; try again in a few minutes.',
    );
    expect(plainTechnicalFailure('ModelTimeoutError: deadline exceeded')).toBe(
      'The model took too long to answer.',
    );
    expect(plainTechnicalFailure('ModelConnectionError: connection refused')).toBe(
      "Couldn't reach the model server.",
    );
    expect(plainTechnicalFailure('OutputTokenLimitExceeded at 8000')).toBe(
      'The model ran out of room to answer; try again.',
    );
    expect(plainTechnicalFailure('Traceback (most recent call last): … status 400')).toBe(
      'The model server had a problem; try again in a few minutes.',
    );
  });

  it('leaves plain owner-facing sentences alone', () => {
    /* The backend stores plain reasons for most failures; replacing them
       with a generic line would lose the useful detail. */
    expect(plainTechnicalFailure('Model endpoint timed out twice; partial notes kept.')).toBeNull();
    expect(
      plainTechnicalFailure('The literal row integers for a phrase are still not derivable.'),
    ).toBeNull();
    expect(plainTechnicalFailure('')).toBeNull();
  });
});
