/**
 * Voices section: the current default voice, shown from
 * GET /api/settings/voices (data.default_voice / data.default_model).
 *
 * The contract has no endpoint that lists voices or serves samples, so the
 * section does NOT offer a voice list, sample playback or a picker — those
 * would be controls the server cannot do. They are shown as plainly
 * unavailable instead, with what would bring them back. Save persists the
 * section via PUT /api/settings/voices.
 */

import { SectionLabel } from '../../ui';
import './voices.css';
import { SectionShell, SectionState, useSectionForm } from './sections';
import type { VoicesData } from './types';

const VOICES_DEFAULTS: VoicesData = {
  default_model: '',
  default_voice: '',
  sample_rate: 24000,
  pause_s: 0.4,
  glossary: {},
};

export function VoicesSection() {
  const form = useSectionForm<VoicesData>('voices', VOICES_DEFAULTS);

  if (form.query.isPending) {
    return (
      <p className="muted" data-testid="settings-voices-loading">
        Loading…
      </p>
    );
  }
  if (form.query.isError) return <SectionState section="voices" error={form.query.error} />;
  if (form.draft === null) return null;

  const data = form.draft;

  return (
    <SectionShell
      title="Voices"
      intro="The default voice narrates every video."
      dirty={form.dirty}
      status={form.status}
      errorMessage={form.errorMessage}
      updatedAt={form.query.data?.updated_at ?? null}
      onSave={form.onSave}
    >
      <div className="settings__voices" data-testid="settings-voices-list">
        <p className="settings__field" data-testid="settings-voices-default">
          <span className="settings__field-label">Current default voice</span>
          <span>
            {data.default_voice === '' ? 'not set' : data.default_voice}
            {data.default_model === '' ? '' : ` (${data.default_model})`}
          </span>
        </p>
        <p className="settings__hint" data-testid="settings-voices-unavailable">
          Auditioning voices is not available yet: the studio server has no endpoint that lists
          voices or serves samples, so there is nothing here to play or switch between. When the
          voice server grows that endpoint, samples and a picker will appear here.
        </p>
      </div>

      <div className="settings__glossary-view">
        <SectionLabel>Pronunciation glossary</SectionLabel>
        <div className="settings__chips">
          {Object.entries(data.glossary).map(([term, pronunciation]) => (
            <span className="settings__glossary-chip" key={term}>
              <span className="settings__glossary-term">{term}</span>
              <span className="settings__hint">→ {pronunciation}</span>
            </span>
          ))}
        </div>
        <span className="settings__hint">
          Pronunciation changes arrive as guidance proposals in the Guidance section.
        </span>
      </div>
    </SectionShell>
  );
}
