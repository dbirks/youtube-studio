/**
 * Voices section: audition the voices the inference server offers and pick
 * one (docs/contracts/app.md, "Voices").
 *
 * GET /api/voices lists the models and voices; each voice has a sample — one
 * fixed sentence with the glossary applied, made once on the server and
 * stored content-addressed — played here from storage. One sample plays at
 * a time; play, stop, loading and error states are per voice. "Make default"
 * goes through POST /api/voices/default, which writes the existing voices
 * setting and only accepts a voice from the list. The inference key never
 * reaches this screen.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError } from '../../api/client';
import { useIsPhone } from '../../shell/Header';
import { Button, SectionLabel } from '../../ui';
import { useMakeDefaultVoice, useSetting, useVoices, voiceSampleUrl } from './queries';
import { type VoicesData, type VoicesResponse, voiceSlug } from './types';
import './voices.css';

type PlayPhase = 'loading' | 'playing';

function voiceKey(model: string, voice: string): string {
  return `${model}\u0000${voice}`;
}

export function VoicesSection() {
  const isPhone = useIsPhone();
  const voicesQuery = useVoices();
  // Glossary display comes from the voices setting; if it cannot load, the
  // audition list still works.
  const settingsQuery = useSetting('voices');
  const makeDefault = useMakeDefaultVoice();

  const audioRef = useRef<HTMLAudioElement | null>(null);
  const activeRef = useRef<string | null>(null);
  /** The playback this element is currently loading/playing, for stale events. */
  const pendingRef = useRef<string | null>(null);
  const [active, setActive] = useState<string | null>(null);
  const [phase, setPhase] = useState<PlayPhase>('loading');
  const [errorKey, setErrorKey] = useState<string | null>(null);
  const [makeDefaultError, setMakeDefaultError] = useState<string | null>(null);

  const setActiveBoth = useCallback((next: string | null) => {
    activeRef.current = next;
    setActive(next);
  }, []);

  const stopCurrent = useCallback(() => {
    pendingRef.current = null;
    const audio = audioRef.current;
    if (audio !== null) {
      audio.pause();
      audio.removeAttribute('src');
      audio.load();
    }
    setActiveBoth(null);
    setPhase('loading');
  }, [setActiveBoth]);

  // The audio element only exists once the list has loaded, so the listeners
  // attach through a callback ref (a mount effect would see a null ref while
  // the section is still in its loading branch).
  const onPlaying = useCallback(() => {
    pendingRef.current = null;
    setPhase('playing');
  }, []);
  const onEnded = useCallback(() => stopCurrent(), [stopCurrent]);
  const onError = useCallback(() => {
    const failed = pendingRef.current;
    pendingRef.current = null;
    if (failed !== null) setErrorKey(failed);
    setActiveBoth(null);
    setPhase('loading');
  }, [setActiveBoth]);

  const handleAudioRef = useCallback(
    (node: HTMLAudioElement | null) => {
      const previous = audioRef.current;
      if (previous !== null) {
        previous.removeEventListener('playing', onPlaying);
        previous.removeEventListener('ended', onEnded);
        previous.removeEventListener('error', onError);
      }
      audioRef.current = node;
      if (node !== null) {
        node.addEventListener('playing', onPlaying);
        node.addEventListener('ended', onEnded);
        node.addEventListener('error', onError);
      }
    },
    [onPlaying, onEnded, onError],
  );

  // Stop any sample when leaving the section.
  useEffect(() => stopCurrent, [stopCurrent]);

  async function togglePlay(model: string, voice: string): Promise<void> {
    const key = voiceKey(model, voice);
    if (activeRef.current === key) {
      stopCurrent();
      return;
    }
    stopCurrent();
    setErrorKey(null);
    setActiveBoth(key);
    setPhase('loading');
    pendingRef.current = key;
    const audio = audioRef.current;
    if (audio === null) return;
    audio.src = voiceSampleUrl(model, voice);
    try {
      await audio.play();
    } catch {
      // A rejected play() without an error event still needs the error state.
      if (pendingRef.current === key) {
        pendingRef.current = null;
        setErrorKey(key);
        setActiveBoth(null);
      }
    }
  }

  function onMakeDefault(model: string, voice: string): void {
    setMakeDefaultError(null);
    makeDefault.mutate(
      { model, voice },
      {
        onError: (error) =>
          setMakeDefaultError(
            error instanceof ApiError ? error.message : 'Could not change the default voice.',
          ),
      },
    );
  }

  if (voicesQuery.isPending) {
    return (
      <section className="settings__section" data-testid="settings-voices">
        {isPhone ? null : <h2>Voices</h2>}
        <p className="muted" data-testid="settings-voices-loading">
          Loading the voices the server offers…
        </p>
      </section>
    );
  }

  if (voicesQuery.isError) {
    const error = voicesQuery.error;
    const down =
      error instanceof ApiError &&
      (error.code === 'inference_unreachable' ||
        error.code === 'inference_unconfigured' ||
        error.status >= 500 ||
        error.status === 0);
    const message =
      error instanceof ApiError ? error.message : 'The voice list could not be loaded right now.';
    return (
      <section className="settings__section" data-testid="settings-voices">
        {isPhone ? null : <h2>Voices</h2>}
        <div
          className="settings__section-state"
          data-testid={`settings-voices-${down ? 'down' : 'error'}`}
          role="alert"
        >
          <p className="muted">{message}</p>
          <Button onClick={() => void voicesQuery.refetch()} data-testid="settings-voices-retry">
            Try again
          </Button>
        </div>
      </section>
    );
  }

  const data: VoicesResponse = voicesQuery.data;
  const settingsData =
    settingsQuery.data !== undefined ? (settingsQuery.data.data as Partial<VoicesData>) : null;
  const glossary = settingsData?.glossary ?? {};
  const currentDefault = data.default;

  return (
    <section className="settings__section" data-testid="settings-voices">
      {isPhone ? null : (
        <div className="settings__section-head">
          <h2>Voices</h2>
        </div>
      )}
      <p className="settings__intro">
        Audition the voices the inference server offers and pick one. Every sample speaks the same
        sentence: “{data.sample_text}”
      </p>

      <p className="settings__field" data-testid="settings-voices-default">
        <span className="settings__field-label">Current default voice</span>
        <span>
          {currentDefault === null
            ? 'not set'
            : `${currentDefault.voice} (${currentDefault.model})`}
        </span>
      </p>

      {makeDefaultError !== null ? (
        <p
          className="settings__save-error"
          role="alert"
          data-testid="settings-voices-default-error"
        >
          {makeDefaultError}
        </p>
      ) : null}

      {data.note !== null ? (
        <p className="settings__hint" data-testid="settings-voices-note">
          {data.note}
        </p>
      ) : null}

      <div className="settings__voices" data-testid="settings-voices-list">
        {data.models.map((model) => (
          <div
            className="settings__voice-model"
            key={model.id}
            data-testid={`settings-voice-model-${model.id}`}
          >
            <h3 className="settings__voice-model-name">{model.name}</h3>
            <div className="settings__voice-rows">
              {model.voices.map((voice) => {
                const key = voiceKey(model.id, voice.id);
                const slug = voiceSlug(model.id, voice.id);
                const isActive = active === key;
                const rowError = errorKey === key;
                const state = isActive ? phase : rowError ? 'error' : 'idle';
                const isDefault = voice.is_default;
                const making =
                  makeDefault.isPending &&
                  makeDefault.variables?.model === model.id &&
                  makeDefault.variables?.voice === voice.id;
                return (
                  <div
                    className={`settings__voice${isDefault ? ' settings__voice--default' : ''}`}
                    key={voice.id}
                    data-testid={`settings-voice-row-${slug}`}
                    data-state={state}
                  >
                    <button
                      type="button"
                      className="settings__play"
                      onClick={() => void togglePlay(model.id, voice.id)}
                      data-testid={`settings-voice-play-${slug}`}
                      data-state={state}
                      aria-label={
                        isActive ? `Stop the ${voice.name} sample` : `Play the ${voice.name} sample`
                      }
                    >
                      {isActive ? (
                        phase === 'loading' ? (
                          <span className="settings__play-spinner" aria-hidden="true" />
                        ) : (
                          <span className="settings__play-stop" aria-hidden="true" />
                        )
                      ) : (
                        <span className="settings__play-icon" aria-hidden="true" />
                      )}
                    </button>
                    <span className="settings__voice-text">
                      <span className="settings__voice-name">
                        {voice.name}
                        {isDefault ? (
                          <span
                            className="settings__voice-badge"
                            data-testid={`settings-voice-default-badge-${slug}`}
                          >
                            {' '}
                            Default
                          </span>
                        ) : null}
                      </span>
                      <span className="settings__voice-note">
                        {rowError
                          ? 'The sample could not be played. Press play to try again.'
                          : voice.note}
                      </span>
                    </span>
                    {!isDefault ? (
                      <Button
                        variant="quiet"
                        disabled={makeDefault.isPending}
                        onClick={() => onMakeDefault(model.id, voice.id)}
                        data-testid={`settings-voice-make-default-${slug}`}
                      >
                        {making ? 'Making default…' : 'Make default'}
                      </Button>
                    ) : null}
                  </div>
                );
              })}
            </div>
          </div>
        ))}
      </div>

      {Object.keys(glossary).length > 0 ? (
        <div className="settings__glossary-view">
          <SectionLabel>Pronunciation glossary</SectionLabel>
          <div className="settings__chips">
            {Object.entries(glossary).map(([term, pronunciation]) => (
              <span className="settings__glossary-chip" key={term}>
                <span className="settings__glossary-term">{term}</span>
                <span className="settings__hint">→ {pronunciation}</span>
              </span>
            ))}
          </div>
          <span className="settings__hint">
            Pronunciation changes arrive as guidance proposals in the Guidance section. Samples
            speak with this glossary applied.
          </span>
        </div>
      ) : null}

      {/* One shared element: starting a sample stops the previous one. */}
      {/* biome-ignore lint/a11y/useMediaCaption: the sample speaks the exact sentence shown above in the intro, so the words are on the page while it plays. */}
      <audio ref={handleAudioRef} preload="none" hidden data-testid="settings-voices-audio" />
    </section>
  );
}
