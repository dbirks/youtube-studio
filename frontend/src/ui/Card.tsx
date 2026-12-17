import type { HTMLAttributes, ReactNode } from 'react';

export interface CardProps extends HTMLAttributes<HTMLDivElement> {
  children: ReactNode;
  /** Emphasised cards use the stronger border (handoff "Shape"). */
  emphasised?: boolean;
}

/** 12px radius, 1px border, no shadows (handoff "Shape"). */
export function Card({ children, emphasised = false, className, ...rest }: CardProps) {
  const classes = ['card', emphasised && 'card--emphasised', className].filter(Boolean).join(' ');
  return (
    <div className={classes} {...rest}>
      {children}
    </div>
  );
}
