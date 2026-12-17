/**
 * The takes column (handoff 05): the takes of the line being worked on,
 * newest first, each with its state in plain words, Play and a choose
 * button, plus the synthetic voice row. A differing take can still be
 * chosen; nothing here overwrites an older take.
 */

import { useRef, useState } from 'react';
import type { NarrationSegment } from '../../api/types';
import { formatTimecode } from '../home/format';
import { takeOrdinal, takeStateWords } from './words';

export interface TakesColumnProps {
  segment: NarrationSegment | null;
  /** 1-based position of the segment in the script. */
  linePosition: number;
  totalLines: number;
  /** True while this exact line is being recorded. */
  recordingHere: boolean;
  voice: { model: string; voice: string };
  revisionNumber: number;
  /** The revision video carries the synthetic narration audio. */
  syntheticSrc: string;
  syntheticEnabled: boolean;
  onChoose: (takeId: string | null) => void;
  choosing: boolean;
  chooseError: string | null;
}

export function TakesColumn({
  segment,
  linePosition,
  totalLines,
  recordingHere,
  voice,
  revisionNumber,
  syntheticSrc,
  syntheticEnabled,
  onChoose,
  choosing,
  chooseError,
}: TakesColumnProps) {
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const [playingId, setPlayingId] = useState<string | null>(null);
  const [playError, setPlayError] = useState<string | null>(null);

  const togglePlay = (url: string, id: string): void => {
    setPlayError(null);
    const audio = audioRef.current;
    if (audio === null) return;
    if (playingId === id) {
      audio.pause();
      setPlayingId(null);
      return;
    }
    audio.src = url;
    audio.onended = () => setPlayingId(null);
    audio.onerror = () => {
      setPlayError('The recording could not be played on this device.');
      setPlayingId(null);
    };
    void audio
      .play()
      .then(() => setPlayingId(id))
      .catch(() => setPlayError('The recording could not be played on this device.'));
  };

  const takes = segment === null ? [] : [...segment.takes].reverse();

  return (
    <div className="narrate__takes-body" data-testid="narrate-takes-body">
      <span className="narrate__takes-line muted">
        Line {linePosition} of {totalLines}
        {segment !== null
          ? ` · ${formatTimecode(segment.start_ms)}–${formatTimecode(segment.end_ms)}`
          : ''}
      </span>
      {takes.length === 0 && !recordingHere ? (
        <p className="muted" data-testid="narrate-takes-empty">
          No takes for this line yet. Press Record this line; the take appears here with its state.
          Takes are never overwritten.
        </p>
      ) : null}
      {recordingHere ? (
        <p className="narrate__take narrate__take--live" data-testid="narrate-take-live">
          Recording this line now…
        </p>
      ) : null}
      {takes.map((take) => {
        const chosen = segment !== null && segment.chosen_take_id === take.id;
        return (
          <div
            key={take.id}
            className="narrate__take"
            data-testid="narrate-take"
            data-state={take.state}
          >
            <div className="narrate__take-head">
              <span className="narrate__take-name">
                Take {segment !== null ? takeOrdinal(segment, take) : 1}
              </span>
              <button
                type="button"
                className="narrate__take-play"
                data-testid="narrate-take-play"
                onClick={() => togglePlay(take.media_url, take.id)}
              >
                {playingId === take.id ? 'Pause' : 'Play'}
              </button>
            </div>
            <span className="narrate__take-meta mono" data-testid="narrate-take-length">
              {take.duration_ms !== null ? formatTimecode(take.duration_ms) : 'length unknown'}
            </span>
            <span
              className={`narrate__take-state narrate__take-state--${take.state}`}
              data-testid="narrate-take-state"
            >
              {takeStateWords(take)}
            </span>
            {chosen ? (
              <span className="narrate__take-chosen" data-testid="narrate-take-chosen">
                Chosen for this line
              </span>
            ) : (
              <button
                type="button"
                className="btn btn--sm btn--secondary"
                data-testid="narrate-take-use"
                disabled={choosing}
                onClick={() => onChoose(take.id)}
              >
                Use this take
              </button>
            )}
          </div>
        );
      })}
      <div className="narrate__take narrate__take--synthetic" data-testid="narrate-take-synthetic">
        <div className="narrate__take-head">
          <span className="narrate__take-name">Synthetic</span>
          <button
            type="button"
            className="narrate__take-play"
            data-testid="narrate-synthetic-play"
            disabled={!syntheticEnabled}
            onClick={() => togglePlay(syntheticSrc, 'synthetic')}
          >
            {playingId === 'synthetic' ? 'Pause' : 'Play'}
          </button>
        </div>
        <span className="narrate__take-meta muted">
          {voice.model} · {voice.voice} · in rev {revisionNumber}
        </span>
        {segment !== null && segment.chosen_take_id !== null ? (
          <button
            type="button"
            className="btn btn--sm btn--quiet"
            data-testid="narrate-synthetic-use"
            disabled={choosing}
            onClick={() => onChoose(null)}
          >
            Use synthetic voice
          </button>
        ) : null}
      </div>
      {playError !== null ? (
        <span role="alert" data-testid="narrate-play-error">
          {playError}
        </span>
      ) : null}
      {chooseError !== null ? (
        <span role="alert" className="narrate__choose-error" data-testid="narrate-choose-error">
          The choice could not be saved: {chooseError}
        </span>
      ) : null}
      {/* biome-ignore lint/a11y/useMediaCaption: take audio has no caption track. */}
      <audio ref={audioRef} preload="none" data-testid="narrate-audio" />
    </div>
  );
}
