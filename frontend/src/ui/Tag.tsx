import type { ReactNode } from 'react';

export type TagKind = 'source' | 'assumed';

export interface TagProps {
  kind: TagKind;
  children?: ReactNode;
  className?: string;
}

/**
 * Claim tags (handoff tokens): source = ok green, assumed = amber.
 * Small mono uppercase pills.
 */
export function Tag({ kind, children, className }: TagProps) {
  const classes = ['tag', `tag--${kind}`, className].filter(Boolean).join(' ');
  return <span className={classes}>{children ?? kind}</span>;
}
