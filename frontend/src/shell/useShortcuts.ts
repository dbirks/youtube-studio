import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router';
import { type Shortcut, ShortcutRegistry } from './shortcuts';

/**
 * Wires the registry to window keydown and owns the "?" overlay state.
 * N navigates to /capture (handoff keyboard map).
 */
export function useShortcuts(): {
  registry: ShortcutRegistry;
  overlayOpen: boolean;
  openOverlay: () => void;
  closeOverlay: () => void;
} {
  const navigate = useNavigate();
  const [overlayOpen, setOverlayOpen] = useState(false);
  const registry = useMemo(() => new ShortcutRegistry(), []);

  useEffect(() => {
    const shortcuts: Shortcut[] = [
      {
        key: 'n',
        description: 'New note — go to capture',
        handler: () => navigate('/capture'),
      },
      {
        key: '?',
        description: 'Show keyboard shortcuts',
        handler: () => setOverlayOpen(true),
      },
    ];
    const unsubscribes = shortcuts.map((s) => registry.register(s));
    const onKeyDown = (event: KeyboardEvent) => {
      if (registry.handleKey(event)) return;
      if (event.key === 'Escape') setOverlayOpen(false);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      for (const unsubscribe of unsubscribes) unsubscribe();
    };
  }, [navigate, registry]);

  return {
    registry,
    overlayOpen,
    openOverlay: () => setOverlayOpen(true),
    closeOverlay: () => setOverlayOpen(false),
  };
}
