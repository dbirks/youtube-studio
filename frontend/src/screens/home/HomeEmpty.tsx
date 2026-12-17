/**
 * Home states without a finished project (handoff "States to build"):
 * first run shows a mic and one line; a project with work in progress shows
 * the work rows and an estimate instead of pretending to be finished.
 *
 * Owner observation 2: while nothing runs, the middle sentence must not
 * claim that something does. The rows and the count come from the backend's
 * single activity list (or, for old fixtures, the task rows). Owner
 * observation 3: the expectation is only ever the stored-run sentence, or
 * nothing at all.
 */

import { useNavigate } from 'react-router';
import type { ActivityItem } from '../../api/types';
import { MicButton, SectionLabel } from '../../ui';
import { activityFor } from './activity';
import { formatElapsed } from './format';
import { useNowTick } from './screenHooks';

export interface HomeEmptyProps {
  /** True when nothing exists at all (first run). */
  firstRun: boolean;
  tasks: import('../../api/types').Task[];
  /** The backend's single activity list when present (GET /api/home). */
  activity?: ActivityItem[];
  /** "Research usually takes about N minutes." from stored runs, else null. */
  expectation?: string | null;
}

export function HomeEmpty({ firstRun, tasks, activity, expectation }: HomeEmptyProps) {
  const navigate = useNavigate();
  const now = useNowTick();
  if (firstRun) {
    return (
      <div className="home-empty" data-testid="home-empty">
        <MicButton size={56} aria-label="New voice note" onClick={() => navigate('/capture')} />
        <p className="home-empty__line">Tell the director what you want to understand</p>
        <p className="muted home-empty__hint">
          Talk as long as you like. The director files it and starts working.
        </p>
      </div>
    );
  }
  const running = activityFor(activity, tasks);
  return (
    <div className="home-empty home-empty--working" data-testid="home-empty">
      <SectionLabel>NOT READY YET</SectionLabel>
      {running.length === 0 ? (
        <>
          <p className="home-empty__line">Nothing finished yet.</p>
          <p className="muted home-empty__hint" data-testid="home-empty-idle">
            Nothing is running right now. The mic is here whenever you want to add a note.
          </p>
        </>
      ) : (
        <>
          <p className="home-empty__line">
            The director is working; here is what is running.
            {expectation !== null && expectation !== undefined ? (
              <span className="muted" data-testid="home-expectation">
                {' '}
                {expectation}
              </span>
            ) : null}
          </p>
          <ul className="home-empty__tasks" data-testid="home-empty-activity">
            {running.map((item) => (
              <li key={item.id}>
                <span className="task-title">{item.label}</span>
                <span className="muted">
                  {item.detail === '' ? ` · ${item.state}` : ` · ${item.detail}`}
                  {item.project_title === null ? '' : ` · ${item.project_title}`}
                  {formatElapsed(item.started_at, now) === null
                    ? ''
                    : ` · ${formatElapsed(item.started_at, now)} in`}
                </span>
              </li>
            ))}
          </ul>
        </>
      )}
      <div className="home-empty__mic">
        <MicButton size={56} aria-label="New voice note" onClick={() => navigate('/capture')} />
        <span className="muted">Add a note while you wait.</span>
      </div>
    </div>
  );
}
