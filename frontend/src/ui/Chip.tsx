import type { AnchorHTMLAttributes, ButtonHTMLAttributes, ReactNode } from 'react';

interface CommonProps {
  children: ReactNode;
  /** Rendering/pending items are drawn dashed (handoff "States"). */
  dashed?: boolean;
  className?: string;
}

type ChipAsButton = CommonProps &
  Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'children' | 'className'> & { href?: undefined };

type ChipAsLink = CommonProps &
  Omit<AnchorHTMLAttributes<HTMLAnchorElement>, 'children' | 'className' | 'href'> & {
    href: string;
  };

export type ChipProps = ChipAsButton | ChipAsLink;

/** Pill chip, 999px radius. Interactive when onClick/href given, else a span. */
export function Chip({ children, dashed = false, className, ...rest }: ChipProps) {
  const classes = ['chip', dashed && 'chip--dashed', className].filter(Boolean).join(' ');
  if ('href' in rest && rest.href !== undefined) {
    const { href, ...linkRest } = rest as ChipAsLink;
    return (
      <a href={href} className={classes} {...linkRest}>
        {children}
      </a>
    );
  }
  if ('onClick' in rest && rest.onClick !== undefined) {
    return (
      <button type="button" className={classes} {...(rest as ChipAsButton)}>
        {children}
      </button>
    );
  }
  return <span className={classes}>{children}</span>;
}
