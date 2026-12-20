import { useContext, useEffect, useState } from 'react';
import { Link, useLocation } from 'react-router';
import { SETTINGS_MENU } from '../screens/settings/types';
import { Icon } from '../ui';
import { PhoneHeaderContext } from './HeaderOverride';
import type { ShellData } from './useShellData';

interface Crumb {
  label: string;
  to?: string;
  /** Set for the project-id segment; the label is resolved to its title. */
  projectId?: string;
}

const SEGMENT_LABELS: Record<string, string> = {
  projects: 'Projects',
  review: 'Review',
  compare: 'Compare',
  versions: 'Versions',
  narrate: 'Narrate',
  publish: 'Publish',
  research: 'Research',
  library: 'Library',
  publishing: 'Publishing',
  settings: 'Settings',
  conversation: 'Conversation',
  capture: 'Capture',
};

/* Settings sections are named by their menu entry, not the slug: the
 * breadcrumb (and the phone title) reads "Settings › Guidance", never
 * "Settings › guidance" (usage review 2026-12). */
const SETTINGS_SECTION_LABELS: Record<string, string> = Object.fromEntries(
  SETTINGS_MENU.map((item) => [item.slug, item.label]),
);

/** The label of one path segment, given the segment before it. */
function segmentLabel(segment: string, previous: string | undefined): string {
  if (previous === 'settings') {
    return SETTINGS_SECTION_LABELS[segment] ?? segment;
  }
  return SEGMENT_LABELS[segment] ?? segment;
}

/** True below the 700px phone breakpoint; safe without matchMedia (jsdom). */
export function useIsPhone(): boolean {
  const [phone, setPhone] = useState(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
    return window.matchMedia('(max-width: 699px)').matches;
  });
  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
    const query = window.matchMedia('(max-width: 699px)');
    const update = (): void => setPhone(query.matches);
    update();
    query.addEventListener('change', update);
    return () => query.removeEventListener('change', update);
  }, []);
  return phone;
}

/** Breadcrumb links for the current path (handoff: breadcrumbs are links). */
export function breadcrumbsFor(pathname: string): Crumb[] {
  const segments = pathname.split('/').filter(Boolean);
  if (segments.length === 0) return [{ label: 'Home' }];
  const crumbs: Crumb[] = [];
  let to = '';
  segments.forEach((segment, index) => {
    to += `/${segment}`;
    const isProjectId = segments[index - 1] === 'projects' && index > 0;
    const crumb: Crumb = {
      label: isProjectId ? `Project ${segment}` : segmentLabel(segment, segments[index - 1]),
      to: index === segments.length - 1 ? undefined : to,
    };
    if (isProjectId) crumb.projectId = segment;
    crumbs.push(crumb);
  });
  return crumbs;
}

/**
 * Resolve a crumb label: the project segment shows the project's title
 * (handoff: "Projects › project › page"), falling back to the id when the
 * shell data does not carry the project yet.
 */
function crumbLabel(crumb: Crumb, data: ShellData): string {
  if (crumb.projectId === undefined) return crumb.label;
  const project = data.activeProjects.find((item) => item.id === crumb.projectId);
  // Never print the raw id (an unknown project id must not leak into the
  // breadcrumb); fall back to the generic word.
  return project?.name ?? 'Project';
}

/**
 * Phone menu: the side menu is hidden below 700px, so this is the only
 * way to Home, Library, Publishing, Conversation, Settings and the current
 * project. Rows are 56px tall. Closes on navigation and on Escape.
 */
function PhoneMenu({ data, pathname }: { data: ShellData; pathname: string }) {
  const [open, setOpen] = useState(false);
  // biome-ignore lint/correctness/useExhaustiveDependencies: close on navigation; setOpen is stable
  useEffect(() => setOpen(false), [pathname]);
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open]);
  const projectMatch = /^\/projects\/([^/]+)/.exec(pathname);
  const projectId = projectMatch?.[1];
  const currentProject = projectId
    ? data.activeProjects.find((item) => item.id === projectId)
    : data.activeProjects[0];
  const items: { to: string; label: string }[] = [
    { to: '/', label: 'Home' },
    { to: '/library', label: 'Library' },
    { to: '/publishing', label: 'Publishing' },
    { to: '/conversation', label: 'Conversation' },
    { to: '/settings', label: 'Settings' },
  ];
  /* The current-project row only for a project the shell actually knows:
     an unknown id (the review route's "Project not found", walk-fixes1)
     must not offer a link to a project that does not exist. */
  if (currentProject !== undefined) {
    items.push({
      to: `/projects/${currentProject.id}/${currentProject.hasVideo ? 'review' : 'research'}`,
      label: currentProject.name,
    });
  }
  return (
    <div className="phone-menu">
      <button
        type="button"
        className="phone-menu__button"
        aria-label="Menu"
        aria-expanded={open}
        aria-controls="phone-menu-panel"
        data-testid="phone-menu-button"
        onClick={() => setOpen((value) => !value)}
      >
        <span className="phone-menu__bars" aria-hidden="true">
          <span />
          <span />
          <span />
        </span>
      </button>
      {open ? (
        <nav
          id="phone-menu-panel"
          className="phone-menu__panel"
          aria-label="Phone menu"
          data-testid="phone-menu-panel"
        >
          {items.map((item) => (
            <Link
              key={item.to}
              to={item.to}
              className="phone-menu__link"
              onClick={() => setOpen(false)}
            >
              <span className="phone-menu__label">{item.label}</span>
              <Icon name="chevron-right" size={18} className="phone-menu__chevron" />
            </Link>
          ))}
        </nav>
      ) : null}
    </div>
  );
}

export interface HeaderProps {
  data: ShellData;
  crumbs: Crumb[];
  onShowShortcuts: () => void;
}

/**
 * Shell header, 56px (handoff "Layout"): STUDIO wordmark in mono,
 * breadcrumb links, running-tasks pill, search.
 *
 * Phone variants (visual review): Home shows only STUDIO and "N running"
 * (canvas R2-phone-home.dc.html); project Review has no top bar at all —
 * its back button sits on the video area. Elsewhere the header carries the
 * back target, page title, compact running count and menu.
 */
export function Header({ data, crumbs, onShowShortcuts }: HeaderProps) {
  const isPhone = useIsPhone();
  const { pathname } = useLocation();
  const running = data.runningTasks.length;
  /* A screen can raise a fixed phone header title (walk-fixes1): an unknown
     route ("Not found") or a project the server does not know ("Project not
     found" on the full-screen review route). The desktop header ignores it. */
  const override = useContext(PhoneHeaderContext)?.override ?? null;

  if (isPhone && /^\/projects\/[^/]+\/review$/.test(pathname) && override === null) {
    return null; // Phone review is full screen; the back button lives on the stage.
  }

  if (isPhone && pathname === '/') {
    return (
      <header className="shell-header shell-header--phone-home" data-testid="shell-header">
        <Link to="/" className="shell-header__wordmark">
          STUDIO
        </Link>
        <div className="shell-header__spacer" />
        {running > 0 ? (
          <span className="phone-running" data-testid="phone-running">
            <span className="running-pill__dot" aria-hidden="true" />
            {running} running
          </span>
        ) : null}
        <PhoneMenu data={data} pathname={pathname} />
      </header>
    );
  }

  /* Phone elsewhere (visual review): the breadcrumb chain shrank to "S… › V".
     Show a back arrow to the parent and the current page name instead. */
  if (isPhone) {
    const current = crumbs[crumbs.length - 1];
    const previous = crumbs.length > 1 ? crumbs[crumbs.length - 2] : undefined;
    // Top-level pages (Library, Settings, …) have no parent crumb: back
    // goes Home, so the phone never dead-ends. A raised override brings
    // its own back target (Home for both not-found states).
    const parentTo =
      override?.backTo ??
      (previous === undefined
        ? '/'
        : previous.projectId !== undefined
          ? `/projects/${previous.projectId}/review`
          : (previous.to ?? '/'));
    const crumbTitle =
      current === undefined
        ? null
        : /^\/projects\/[^/]+\/narrate$/.test(pathname)
          ? 'Record narration'
          : crumbLabel(current, data);
    return (
      <header className="shell-header shell-header--phone" data-testid="shell-header">
        {parentTo !== null ? (
          <Link
            to={parentTo}
            className="shell-header__back"
            aria-label="Back"
            data-testid="header-back"
          >
            <Icon name="chevron-left" size={20} />
          </Link>
        ) : null}
        <span className="shell-header__phone-current" aria-current="page">
          {override?.title ?? crumbTitle}
        </span>
        {running > 0 ? (
          <Link
            to="/"
            className="running-pill phone-running-count"
            data-testid="running-pill"
            aria-label={`${String(running)} running`}
          >
            <span className="running-pill__dot" aria-hidden="true" />
            {running}
          </Link>
        ) : null}
        <PhoneMenu data={data} pathname={pathname} />
      </header>
    );
  }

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
              <Link to={crumb.to}>{crumbLabel(crumb, data)}</Link>
            ) : (
              <span className="shell-header__current" aria-current="page">
                {crumbLabel(crumb, data)}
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
