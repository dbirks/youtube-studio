import type { JSX } from 'react';

/**
 * Simple 24px stroke icons in currentColor (handoff: "Icons"). Shapes follow
 * the canvas files; stroke-width 1.8, round caps, no fill, no emoji.
 */
export type IconName =
  | 'mic'
  | 'search'
  | 'x'
  | 'play'
  | 'pause'
  | 'stop'
  | 'plus'
  | 'check'
  | 'alert'
  | 'chevron-left'
  | 'chevron-right'
  | 'wifi-off';

const shapes: Record<IconName, JSX.Element> = {
  mic: (
    <>
      <rect x="9" y="3" width="6" height="11" rx="3" />
      <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
    </>
  ),
  search: (
    <>
      <circle cx="11" cy="11" r="7" />
      <path d="M20 20l-4-4" />
    </>
  ),
  x: <path d="M6 6l12 12M18 6L6 18" />,
  play: <path d="M8 5v14l11-7z" />,
  pause: <path d="M9 5v14M15 5v14" />,
  stop: <rect x="6" y="6" width="12" height="12" rx="2" />,
  plus: <path d="M12 5v14M5 12h14" />,
  check: <path d="M5 13l4 4L19 7" />,
  alert: (
    <>
      <path d="M12 3l10 18H2z" />
      <path d="M12 10v4M12 17.5v.5" />
    </>
  ),
  'chevron-left': <path d="M15 5l-7 7 7 7" />,
  'chevron-right': <path d="M9 5l7 7-7 7" />,
  // Slashed Wi-Fi, verbatim from the design canvas (R2-phone-recover):
  // three signal arcs crossed by the slash (handoff screen 13).
  'wifi-off': (
    <path d="M2 8.5a15 15 0 0 1 20 0M5.5 12a10 10 0 0 1 13 0M9 15.5a5 5 0 0 1 6 0M3 3l18 18" />
  ),
};

export interface IconProps {
  name: IconName;
  /** Rendered size in px; the viewBox is always 24. Default 24. */
  size?: number;
  strokeWidth?: number;
  className?: string;
}

export function Icon({ name, size = 24, strokeWidth = 1.8, className }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={strokeWidth}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      className={className}
    >
      {shapes[name]}
    </svg>
  );
}
