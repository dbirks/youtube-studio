import type { ButtonHTMLAttributes, ReactNode } from 'react';

export interface IconButtonProps
  extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'children' | 'className'> {
  /** Accessible name; required because icon buttons carry no text. */
  label: string;
  children: ReactNode;
  className?: string;
}

/** 40×40 icon button (header search and similar). Real <button>, focus ring included. */
export function IconButton({
  label,
  children,
  className,
  type = 'button',
  ...rest
}: IconButtonProps) {
  const classes = ['icon-btn', className].filter(Boolean).join(' ');
  return (
    <button type={type} aria-label={label} className={classes} {...rest}>
      {children}
    </button>
  );
}
