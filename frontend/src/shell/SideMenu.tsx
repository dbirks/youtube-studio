import { NavLink } from 'react-router';
import type { ShellData } from './useShellData';

interface NavItem {
  to: string;
  label: string;
  badge?: number;
}

/**
 * Side menu, 240px (handoff "Navigation", canvas ANav.dc.html).
 * Home badge counts items that need David; Active lists projects with a
 * one-line state; bottom shows the running-tasks link.
 */
export function SideMenu({ data }: { data: ShellData }) {
  const items: NavItem[] = [
    { to: '/', label: 'Home', badge: data.needsYouCount },
    {
      to: data.activeProjects[0] ? `/projects/${data.activeProjects[0].id}/review` : '/library',
      label: 'Projects',
    },
    { to: '/library', label: 'Library' },
    { to: '/publishing', label: 'Publishing' },
    { to: '/settings', label: 'Settings' },
  ];

  return (
    <nav className="shell-side" data-testid="shell-side" aria-label="Main">
      {items.map((item) => (
        <NavLink
          key={item.label}
          to={item.to}
          end={item.to === '/'}
          className="side-nav-item"
          data-testid="side-nav-item"
        >
          <span>{item.label}</span>
          {item.badge !== undefined && item.badge > 0 ? (
            <span className="side-nav-item__badge mono">{item.badge}</span>
          ) : null}
        </NavLink>
      ))}

      <hr className="shell-side__divider" />

      <span className="section-label shell-side__active-label">Active</span>
      {data.activeProjects.length === 0 ? (
        <p className="shell-side__empty">No active projects yet.</p>
      ) : (
        data.activeProjects.map((project) => (
          <NavLink key={project.id} to={`/projects/${project.id}/review`} className="side-project">
            <span className="side-project__name">{project.name}</span>
            <span
              className={`side-project__state${project.needsYou ? ' side-project__state--needs-you' : ''}`}
            >
              {project.state}
            </span>
          </NavLink>
        ))
      )}

      <div className="shell-side__flex" />

      {data.runningTasks.length > 0 ? (
        <NavLink to="/" className="side-running">
          <span className="side-running__dot" aria-hidden="true" />
          {data.runningTasks.length} tasks running
        </NavLink>
      ) : null}
    </nav>
  );
}
