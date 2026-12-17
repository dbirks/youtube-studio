import { type ReactNode, useEffect, useRef } from 'react';
import { Icon } from './Icon';
import { IconButton } from './IconButton';

export interface SheetProps {
  open: boolean;
  onClose: () => void;
  title?: string;
  children: ReactNode;
  className?: string;
}

/**
 * Phone pull-up sheet (handoff: review panel as a pull-up on the phone).
 * Bottom-anchored dialog with a drag handle; Esc and backdrop close it.
 */
export function Sheet({ open, onClose, title, children, className }: SheetProps) {
  const ref = useRef<HTMLElement>(null);

  useEffect(() => {
    if (!open) return;
    ref.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;

  const classes = ['sheet', className].filter(Boolean).join(' ');
  return (
    <>
      <button
        type="button"
        className="sheet__backdrop"
        aria-label="Close sheet"
        onClick={onClose}
      />
      <section
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        tabIndex={-1}
        className={classes}
      >
        <div className="sheet__handle" aria-hidden="true" />
        <header className="sheet__header">
          {title ? <h2 className="sheet__title">{title}</h2> : <span />}
          <IconButton label="Close" onClick={onClose}>
            <Icon name="x" size={20} />
          </IconButton>
        </header>
        <div className="sheet__body">{children}</div>
      </section>
    </>
  );
}
