import { Link } from 'react-router';
import { Icon } from '../ui';
import type { ShellData } from './useShellData';

interface Crumb {
  label: string;
  to?: string;
}

const SEGMENT_LABELS: Record<string, string> = {
  projects: 'Projects',
  review: 'Review',
  compare: 'Compare',
  versions: 'Versions',
  narrate: 'Narrate',
  publish: 'Publish',
  library: 'Library',
  publishing: 'Publishing',
  settings: 'Settings',
  conversation: 'Conversation',
  capture: 'Capture',
};

/** Breadcrumb links for the current path (handoff: breadcrumbs are links). */
export function breadcrumbsFor(pathname: string): Crumb[] {
  const segments = pathname.split('/').filter(Boolean);
  if (segments.length === 0) return [{ label: 'Home' }];
  const crumbs: Crumb[] = [];
  let to = '';
  segments.forEach((segment, index) => {
    to += `/${segment}`;
    const isProjectId = segments[index - 1] === 'projects' && index > 0;
    const label = isProjectId ? `Project ${segment}` : (SEGMENT_LABELS[segment] ?? segment);
    crumbs.push({ label, to: index === segments.length - 1 ? undefined : to });
  });
  return crumbs;
}

export interface HeaderProps {
  data: ShellData;
  crumbs: Crumb[];
  onShowShortcuts: () => void;
}

/**
 * Desktop header, 56px (handoff "Layout"): STUDIO wordmark in mono,
 * breadcrumb links, running-tasks pill, search.
 */
export function Header({ data, crumbs, onShowShortcuts }: HeaderProps) {
  const running = data.runningTasks.length;
  return (
    <header className="shell-header" data-testid="shell-header">
      <Link to="/" className="shell-header__wordmark">
        STUDIO
      </Link>
      <span className="shell-header__sep" aria-hidden="true">
        /
      </span>
      <nav className="shell-header__crumbs" aria-label="Breadcrumb">
        {crumbs.map((crumb, index) => (
          <span key={`${crumb.label}-${crumb.to ?? 'current'}`} className="shell-header__crumb">
            {crumb.to ? (
              <Link to={crumb.to}>{crumb.label}</Link>
            ) : (
              <span className="shell-header__current" aria-current="page">
                {crumb.label}
              </span>
            )}
            {index < crumbs.length - 1 ? (
              <span className="shell-header__sep" aria-hidden="true">
                ›
              </span>
            ) : null}
          </span>
        ))}
      </nav>
      <div className="shell-header__spacer" />
      {running > 0 ? (
        <Link to="/" className="running-pill" data-testid="running-pill">
          <span className="running-pill__dot" aria-hidden="true" />
          {running} running
        </Link>
      ) : null}
      <button
        type="button"
        className="icon-btn"
        aria-label="Keyboard shortcuts"
        onClick={onShowShortcuts}
      >
        <span aria-hidden="true" className="shell-header__help">
          ?
        </span>
      </button>
      <Link to="/library" className="icon-btn" aria-label="Search">
        <Icon name="search" size={20} />
      </Link>
    </header>
  );
}
