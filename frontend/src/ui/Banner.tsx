import type { ReactNode } from 'react';

export interface BannerProps {
  title: string;
  children?: ReactNode;
  /** Optional action row (e.g. "Switch microphone", "Keep listening"). */
  actions?: ReactNode;
  className?: string;
}

/**
 * Warning banner (handoff warn tokens): mic silent, offline, and similar.
 * Rendered as role="status" so assistive tech announces it without yelling.
 */
export function Banner({ title, children, actions, className }: BannerProps) {
  const classes = ['banner', 'banner--warn', className].filter(Boolean).join(' ');
  return (
    <div className={classes} role="status">
      <div className="banner__title">{title}</div>
      {children ? <div className="banner__body">{children}</div> : null}
      {actions ? <div className="banner__actions">{actions}</div> : null}
    </div>
  );
}
