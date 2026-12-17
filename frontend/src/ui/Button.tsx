import type { AnchorHTMLAttributes, ButtonHTMLAttributes, ReactNode } from 'react';

export type ButtonVariant = 'primary' | 'secondary' | 'quiet';
export type ButtonSize = 'sm' | 'md' | 'lg';

interface CommonProps {
  variant?: ButtonVariant;
  size?: ButtonSize;
  children: ReactNode;
  className?: string;
}

type ButtonAsButton = CommonProps &
  Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'children' | 'className'> & { href?: undefined };

type ButtonAsLink = CommonProps &
  Omit<AnchorHTMLAttributes<HTMLAnchorElement>, 'children' | 'className' | 'href'> & {
    href: string;
    disabled?: false;
  };

export type ButtonProps = ButtonAsButton | ButtonAsLink;

/**
 * Buttons and inputs are 8px radius, 40–44px tall (handoff "Shape").
 * sm 36 / md 40 / lg 44. Primary: text fill with bg text, weight 600.
 * Renders a real <a> when `href` is given, otherwise a real <button>.
 */
export function Button({ variant = 'secondary', size = 'md', className, ...rest }: ButtonProps) {
  const classes = ['btn', `btn--${variant}`, `btn--${size}`, className].filter(Boolean).join(' ');
  if (rest.href !== undefined) {
    const { href, disabled: _disabled, ...linkRest } = rest;
    return (
      <a href={href} className={classes} {...linkRest}>
        {rest.children}
      </a>
    );
  }
  const { children, ...buttonRest } = rest as ButtonAsButton;
  return (
    <button type="button" className={classes} {...buttonRest}>
      {children}
    </button>
  );
}
