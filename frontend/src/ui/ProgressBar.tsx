export interface ProgressBarProps {
  /** 0–100. */
  value: number;
  /** Accessible name for the progressbar role. */
  label: string;
  /** Indeterminate work shows no fill percentage. */
  indeterminate?: boolean;
  className?: string;
}

/**
 * 4px track with running-colour fill (handoff "Working now" rows).
 * Track uses the line token; fill uses the running token.
 */
export function ProgressBar({ value, label, indeterminate = false, className }: ProgressBarProps) {
  const clamped = Math.max(0, Math.min(100, value));
  const classes = ['progress', className].filter(Boolean).join(' ');
  return (
    <div
      className={classes}
      role="progressbar"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={indeterminate ? undefined : clamped}
    >
      <div
        className={`progress__fill${indeterminate ? ' progress__fill--indeterminate' : ''}`}
        style={indeterminate ? undefined : { width: `${clamped}%` }}
      />
    </div>
  );
}
