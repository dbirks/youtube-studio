import type { ButtonHTMLAttributes } from 'react';
import { Icon } from './Icon';

export type MicSize = 56 | 64 | 80;

export interface MicButtonProps
  extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'children' | 'className'> {
  /** 56 desktop docks, 64–80 phone capture (handoff "Shape"). */
  size?: MicSize;
  recording?: boolean;
  className?: string;
}

/**
 * The mic: a circle, record fill, on-record icon. The only place the record
 * colour may appear (handoff: "mic and recording only").
 */
export function MicButton({
  size = 56,
  recording = false,
  className,
  type = 'button',
  ...rest
}: MicButtonProps) {
  const classes = ['mic', `mic--${size}`, recording && 'mic--recording', className]
    .filter(Boolean)
    .join(' ');
  return (
    <button
      type={type}
      aria-pressed={recording}
      aria-label={recording ? 'Stop recording' : 'Start recording'}
      className={classes}
      {...rest}
    >
      <Icon name="mic" size={Math.round(size * 0.4)} strokeWidth={2} />
    </button>
  );
}
