import { Link, useLocation } from 'react-router';
import type { ShellData } from './useShellData';

interface NavItem {
  to: string;
  label: string;
  badge?: number;
}

/**
 * Side menu, 240px (handoff "Navigation", canvas ANav.dc.html).
 * Home badge counts items that need David; Active lists projects with a
 * one-line state taken from the same activity list the header pill and the
 * Home "Working now" panel count (usage review 2 — the three places
 * used to disagree). The running-task count lives in the header pill only —
 * showing it twice said the same thing in two places (visual review).
 *
 * Highlighting is path-based, not link-exact: "Projects" and the current
 * project stay highlighted on every project page (Review, Compare,
 * Versions, Narrate), not just on the project's Review link. The one
 * exception is a revision's publish page (handoff 06, canvas R2-publish
 * imports the nav with active="Publishing"): it belongs to "Publishing",
 * while the project keeps its highlight in the Active list below.
 */
export function SideMenu({ data }: { data: ShellData }) {
  const { pathname } = useLocation();
  const firstProject = data.activeProjects[0];
  /** Where a project link opens: its research page while there is no
   * finished video, its review once there is something to review. */
  const projectHref = (projectId: string, hasVideo: boolean): string =>
    `/projects/${projectId}/${hasVideo ? 'review' : 'research'}`;
  /** One-line state for a project: its current activity, else its status line. */
  const stateLineFor = (projectId: string, fallback: string): string => {
    const item = data.activity.find((entry) => entry.project_id === projectId);
    return item === undefined ? fallback : item.label;
  };
  const items: NavItem[] = [
    { to: '/', label: 'Home', badge: data.needsYouCount },
    {
      to: firstProject ? projectHref(firstProject.id, firstProject.hasVideo) : '/library',
      label: 'Projects',
    },
    { to: '/library', label: 'Library' },
    { to: '/publishing', label: 'Publishing' },
    { to: '/settings', label: 'Settings' },
  ];

  /** A revision's publish page: /projects/<id>/publish (handoff 06 marks
   * "Publishing" in the menu, not "Projects"). */
  const onProjectPublish = /^\/projects\/[^/]+\/publish$/.test(pathname);

  const itemActive = (item: NavItem): boolean => {
    if (item.to === '/') return pathname === '/';
    if (item.label === 'Projects') return pathname.startsWith('/projects/') && !onProjectPublish;
    if (item.to === '/library') return pathname === '/library';
    if (item.to === '/publishing') return pathname.startsWith('/publishing') || onProjectPublish;
    return pathname === '/settings' || pathname.startsWith('/settings/');
  };

  return (
    <nav className="shell-side" data-testid="shell-side" aria-label="Main">
      {items.map((item) => {
        const active = itemActive(item);
        return (
          <Link
            key={item.label}
            to={item.to}
            className={`side-nav-item${active ? ' active' : ''}`}
            aria-current={active ? 'page' : undefined}
            data-testid="side-nav-item"
          >
            <span>{item.label}</span>
            {item.badge !== undefined && item.badge > 0 ? (
              <span className="side-nav-item__badge mono">{item.badge}</span>
            ) : null}
          </Link>
        );
      })}

      <hr className="shell-side__divider" />

      <span className="section-label shell-side__active-label">Active</span>
      {data.activeProjects.length === 0 ? (
        <p className="shell-side__empty">No active projects yet.</p>
      ) : (
        data.activeProjects.map((project) => {
          const active =
            pathname === `/projects/${project.id}` ||
            pathname.startsWith(`/projects/${project.id}/`);
          return (
            <Link
              key={project.id}
              to={projectHref(project.id, project.hasVideo)}
              className={`side-project${active ? ' active' : ''}`}
              aria-current={active ? 'page' : undefined}
            >
              <span className="side-project__name">{project.name}</span>
              <span
                className={`side-project__state${project.needsYou ? ' side-project__state--needs-you' : ''}`}
              >
                {stateLineFor(project.id, project.state)}
              </span>
            </Link>
          );
        })
      )}

      <div className="shell-side__flex" />
    </nav>
  );
}
