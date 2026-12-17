import { useEffect, useRef, useState } from 'react';

const BAR_COUNT = 48;
/** The newest bars turn orange while the mic is hot (handoff screen 11). */
const RECENT_BARS = 7;

interface Bar {
  id: number;
  level: number;
}

export interface WaveformProps {
  /** Current RMS level 0..1. */
  level: number;
  /** Recording live (bars animate); otherwise flat. */
  active: boolean;
  /** Speech-level input in the last few seconds. */
  micOk: boolean;
  /** Reduced motion: level is shown as text instead of moving bars. */
  reducedMotion: boolean;
}

/**
 * Live waveform: 48 bars, 4px wide, recent bars orange (canvas A-capture).
 * aria-hidden like the canvas; the mic-OK state is announced as text next
 * to it by the screen.
 */
export function Waveform({ level, active, micOk, reducedMotion }: WaveformProps) {
  const barsRef = useRef<Bar[]>([]);
  const nextIdRef = useRef(0);
  const [, setVersion] = useState(0);

  useEffect(() => {
    if (!active) {
      barsRef.current = [];
      return;
    }
    nextIdRef.current += 1;
    barsRef.current = [...barsRef.current, { id: nextIdRef.current, level }].slice(-BAR_COUNT);
    setVersion((value) => value + 1);
  }, [level, active]);

  if (reducedMotion) {
    return (
      <p className="capture__level-text" data-testid="capture-level-text">
        {active ? (micOk ? 'Microphone: hearing you' : 'Microphone: too quiet') : 'Microphone off'}
      </p>
    );
  }

  const bars = barsRef.current;
  const flatCount = Math.max(0, BAR_COUNT - bars.length);
  return (
    <div className="capture__waveform" data-testid="capture-waveform" aria-hidden="true">
      {flatCount > 0 ? (
        <span
          className="capture__waveform-pad"
          style={{ width: `${flatCount * 4 + (flatCount - 1) * 3}px` }}
        />
      ) : null}
      {bars.map((bar, index) => {
        const recent = index >= bars.length - RECENT_BARS && bar.level > 0;
        const height = active ? 6 + Math.round(Math.min(1, bar.level * 3) * 58) : 4;
        return (
          <span
            key={bar.id}
            className="capture__bar"
            data-recent={recent ? 'true' : 'false'}
            style={{ height: `${height}px` }}
          />
        );
      })}
    </div>
  );
}
