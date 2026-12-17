/**
 * Home states without a finished project (handoff "States to build"):
 * first run shows a mic and one line; a project with work in progress shows
 * the work rows and an estimate instead of pretending to be finished.
 */

import { useNavigate } from 'react-router';
import type { Task } from '../../api/types';
import { MicButton, SectionLabel } from '../../ui';

export interface HomeEmptyProps {
  /** True when nothing exists at all (first run). */
  firstRun: boolean;
  tasks: Task[];
}

export function HomeEmpty({ firstRun, tasks }: HomeEmptyProps) {
  const navigate = useNavigate();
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
  return (
    <div className="home-empty home-empty--working" data-testid="home-empty">
      <SectionLabel>NOT READY YET</SectionLabel>
      <p className="home-empty__line">
        Nothing finished yet. The director is working; here is what is running.
      </p>
      <ul className="home-empty__tasks">
        {tasks.map((task) => (
          <li key={task.id}>
            <span className="task-title">{task.title}</span>
            <span className="muted"> · {task.detail === '' ? task.state : task.detail}</span>
          </li>
        ))}
      </ul>
      <div className="home-empty__mic">
        <MicButton size={56} aria-label="New voice note" onClick={() => navigate('/capture')} />
        <span className="muted">Add a note while you wait.</span>
      </div>
    </div>
  );
}
