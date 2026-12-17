/**
 * Scrubber: the shared time scale with the timeline (handoff "Timeline
 * geometry": scenes, script lines and pins use the same scale as the scrubber).
 * A real slider role with keyboard support; arrow keys inside the scrubber
 * seek and stop propagation so the review screen's ← → candidate switching
 * still works everywhere else.
 */

import { type PointerEvent, useCallback, useRef } from 'react';

export interface ScrubberTick {
  ms: number;
}

export interface ScrubberProps {
  timeMs: number;
  durationMs: number;
  /** Called with the seek target in ms (clamped to the duration). */
  onSeek: (ms: number) => void;
  /** Scene ticks drawn on the track (phone scrubber). */
  ticks?: ScrubberTick[];
  ariaLabel: string;
  className?: string;
}

const STEP_MS = 1000;

export function Scrubber({
  timeMs,
  durationMs,
  onSeek,
  ticks,
  ariaLabel,
  className,
}: ScrubberProps) {
  const trackRef = useRef<HTMLDivElement>(null);
  const safeDuration = Math.max(1, durationMs);
  const pct = Math.min(100, Math.max(0, (timeMs / safeDuration) * 100));

  const seekAtClientX = useCallback(
    (clientX: number): void => {
      const track = trackRef.current;
      if (track === null) return;
      const box = track.getBoundingClientRect();
      if (box.width <= 0) return;
      const ratio = Math.min(1, Math.max(0, (clientX - box.left) / box.width));
      onSeek(Math.round(ratio * safeDuration));
    },
    [onSeek, safeDuration],
  );

  const handlePointerDown = (event: PointerEvent<HTMLDivElement>): void => {
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    seekAtClientX(event.clientX);
  };

  const handlePointerMove = (event: PointerEvent<HTMLDivElement>): void => {
    if (!event.currentTarget.hasPointerCapture(event.pointerId)) return;
    seekAtClientX(event.clientX);
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLDivElement>): void => {
    let next: number | null = null;
    if (event.key === 'ArrowLeft' || event.key === 'ArrowDown') next = timeMs - STEP_MS;
    if (event.key === 'ArrowRight' || event.key === 'ArrowUp') next = timeMs + STEP_MS;
    if (event.key === 'Home') next = 0;
    if (event.key === 'End') next = safeDuration;
    if (next === null) return;
    event.stopPropagation();
    event.preventDefault();
    onSeek(Math.min(safeDuration, Math.max(0, Math.round(next))));
  };

  const classes = ['scrubber', className].filter(Boolean).join(' ');
  return (
    <div
      ref={trackRef}
      className={classes}
      role="slider"
      tabIndex={0}
      aria-label={ariaLabel}
      aria-valuemin={0}
      aria-valuemax={Math.round(safeDuration)}
      aria-valuenow={Math.round(timeMs)}
      aria-valuetext={`${Math.round(timeMs / 1000)} seconds`}
      data-testid="scrubber"
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onKeyDown={handleKeyDown}
    >
      <div className="scrubber__fill" style={{ width: `${pct}%` }} data-testid="scrubber-fill" />
      {ticks?.map((tick) =>
        tick.ms <= 0 ? null : (
          <span
            key={tick.ms}
            className="scrubber__tick"
            style={{ left: `${Math.min(100, (tick.ms / safeDuration) * 100)}%` }}
            aria-hidden="true"
          />
        ),
      )}
    </div>
  );
}
