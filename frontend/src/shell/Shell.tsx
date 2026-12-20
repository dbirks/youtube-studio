import { type ReactNode, Suspense, useMemo, useState } from 'react';
import { useLocation } from 'react-router';
import { breadcrumbsFor, Header } from './Header';
import { PhoneHeaderContext, type PhoneHeaderOverride } from './HeaderOverride';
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
  /* The phone header title override (walk-fixes1): a screen that is not a
     page of its own — an unknown route, a project the server does not know
     — raises a fixed title and back target for the phone header. */
  const [override, setOverride] = useState<PhoneHeaderOverride | null>(null);
  const headerController = useMemo(() => ({ override, setOverride }), [override]);

  return (
    <PhoneHeaderContext.Provider value={headerController}>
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
    </PhoneHeaderContext.Provider>
  );
}
