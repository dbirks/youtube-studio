import { useEffect, useRef } from 'react';
import type { ShortcutRegistry } from './shortcuts';

export interface ShortcutsOverlayProps {
  open: boolean;
  onClose: () => void;
  registry: ShortcutRegistry;
}

/** The "?" overlay listing registered shortcuts (handoff "Keyboard"). */
export function ShortcutsOverlay({ open, onClose, registry }: ShortcutsOverlayProps) {
  const closeRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    closeRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;
  const shortcuts = registry.list();

  return (
    <div className="shortcuts-root">
      <button
        type="button"
        className="shortcuts-backdrop"
        aria-label="Close shortcuts"
        onClick={onClose}
      />
      <div
        className="shortcuts-overlay"
        role="dialog"
        aria-modal="true"
        aria-label="Keyboard shortcuts"
      >
        <div className="shortcuts-overlay__header">
          <h2>Keyboard shortcuts</h2>
          <button
            type="button"
            className="icon-btn"
            aria-label="Close"
            onClick={onClose}
            ref={closeRef}
          >
            <span aria-hidden="true">×</span>
          </button>
        </div>
        <ul className="shortcuts-overlay__list">
          {shortcuts.map((shortcut) => (
            <li key={shortcut.key} className="shortcuts-overlay__row">
              <kbd className="mono">{shortcut.key}</kbd>
              <span>{shortcut.description}</span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
