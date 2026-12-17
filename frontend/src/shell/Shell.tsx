import { type ReactNode, Suspense } from 'react';
import { useLocation } from 'react-router';
import { breadcrumbsFor, Header } from './Header';
import { ShortcutsOverlay } from './ShortcutsOverlay';
import { SideMenu } from './SideMenu';
import { useShellData } from './useShellData';
import { useShortcuts } from './useShortcuts';
import './shell.css';

export interface ShellProps {
  children: ReactNode;
}

/**
 * Application shell: 56px header, 240px side menu (hidden below 700px),
 * fluid content and a 380–400px right panel slot that drops under the
 * content below 1000px (handoff "Layout").
 */
export function Shell({ children }: ShellProps) {
  const location = useLocation();
  const data = useShellData();
  const { registry, overlayOpen, openOverlay, closeOverlay } = useShortcuts();
  const crumbs = breadcrumbsFor(location.pathname);

  return (
    <div className="shell">
      <Header data={data} crumbs={crumbs} onShowShortcuts={openOverlay} />
      <div className="shell-body">
        <SideMenu data={data} />
        <main className="shell-main" data-testid="shell-main">
          <Suspense fallback={<p className="muted">Loading…</p>}>{children}</Suspense>
        </main>
        <aside className="shell-panel" data-testid="shell-panel" aria-label="Context panel" />
      </div>
      <ShortcutsOverlay open={overlayOpen} onClose={closeOverlay} registry={registry} />
    </div>
  );
}
