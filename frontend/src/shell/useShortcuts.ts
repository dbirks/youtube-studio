import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router';
import { startTalkNow } from '../screens/capture/startTalk';
import { type Shortcut, ShortcutRegistry } from './shortcuts';

/**
 * Wires the registry to window keydown and owns the "?" overlay state.
 * N starts the recording through the shared capture controller and navigates
 * to /capture (handoff keyboard map): the key press is the user gesture, so
 * recording starts in this task instead of waiting for a second tap
 * (home-truth item 3).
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
        description: 'New note — start recording',
        handler: () => {
          /* The key press is the user gesture: start the shared controller
             in this very task — the recording must not wait for the Capture
             screen to mount — then show it (home-truth item 3). */
          startTalkNow();
          navigate('/capture');
        },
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
