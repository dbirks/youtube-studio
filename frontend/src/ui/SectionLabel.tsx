import type { ReactNode } from 'react';

export interface SectionLabelProps {
  children: ReactNode;
  className?: string;
}

/** Mono 11px uppercase section label with 0.06em tracking (handoff "Type"). */
export function SectionLabel({ children, className }: SectionLabelProps) {
  const classes = ['section-label', className].filter(Boolean).join(' ');
  return <span className={classes}>{children}</span>;
}
