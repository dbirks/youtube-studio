/**
 * The settings sections that use GET/PUT /api/settings/{section}: Models
 * and endpoints, Proactive work and Limits and queues. Voices and YouTube
 * channel live in their own files; Guidance in GuidanceSection.tsx. See
 * sections.tsx for the shared shell and form hook.
 */

import {
  NumberField,
  SecretStatusRow,
  SectionShell,
  SectionState,
  TextField,
  useSectionForm,
} from './sections';
import type { LimitsData, ModelsData, ProactiveData } from './types';

const MODELS_DEFAULTS: ModelsData = {
  inference_base_url: '',
  asr_model: '',
  asr_word_model: '',
};
const PROACTIVE_DEFAULTS: ProactiveData = {
  enabled: false,
  cadence_minutes: 60,
  max_ideas_per_day: 3,
};
const LIMITS_DEFAULTS: LimitsData = {
  max_concurrent_tasks: 3,
  max_depth: 2,
  silence_warning_s: 8,
  silence_autopause_s: 30,
  max_chunk_bytes: 26214400,
};
/* ---------- Models and endpoints ---------- */

export function ModelsSection() {
  const form = useSectionForm<ModelsData>('models', MODELS_DEFAULTS);
  if (form.query.isPending) {
    return (
      <p className="muted" data-testid="settings-models-loading">
        Loading…
      </p>
    );
  }
  if (form.query.isError) {
    return (
      <SectionState
        section="models"
        error={form.query.error}
        onRetry={() => void form.query.refetch()}
      />
    );
  }
  if (form.draft === null) return null;

  const data = form.draft;
  const secretConfigured = form.query.data?.secrets?.inference_api_key?.configured === true;

  return (
    <SectionShell
      title="Models and endpoints"
      intro="Where speech and word-check models run. Endpoints stay local unless you point them elsewhere."
      changeCount={form.changeCount}
      status={form.status}
      errorMessage={form.errorMessage}
      updatedAt={form.query.data?.updated_at ?? null}
      onSave={form.onSave}
      onUndo={form.undo}
    >
      <TextField
        label="Inference endpoint"
        value={data.inference_base_url}
        onChange={(value) => form.update({ inference_base_url: value })}
        testid="settings-inference-base-url"
        placeholder="http://127.0.0.1:8080/v1"
      />
      <TextField
        label="Speech-to-text model"
        value={data.asr_model}
        onChange={(value) => form.update({ asr_model: value })}
        testid="settings-asr-model"
      />
      <TextField
        label="Word-check model"
        value={data.asr_word_model}
        onChange={(value) => form.update({ asr_word_model: value })}
        testid="settings-asr-word-model"
      />
      <SecretStatusRow
        name="Inference API key"
        secretKey="inference_api_key"
        configured={secretConfigured}
      />
    </SectionShell>
  );
}

/* ---------- Proactive work ---------- */

export function ProactiveSection() {
  const form = useSectionForm<ProactiveData>('proactive', PROACTIVE_DEFAULTS);
  if (form.query.isPending) {
    return (
      <p className="muted" data-testid="settings-proactive-loading">
        Loading…
      </p>
    );
  }
  if (form.query.isError) {
    return (
      <SectionState
        section="proactive"
        error={form.query.error}
        onRetry={() => void form.query.refetch()}
      />
    );
  }
  if (form.draft === null) return null;

  const data = form.draft;
  return (
    <SectionShell
      title="Proactive work"
      intro="The director can look for ideas on its own schedule. It never publishes; it only suggests."
      changeCount={form.changeCount}
      status={form.status}
      errorMessage={form.errorMessage}
      updatedAt={form.query.data?.updated_at ?? null}
      onSave={form.onSave}
      onUndo={form.undo}
    >
      <label className="settings__check">
        <input
          type="checkbox"
          checked={data.enabled}
          onChange={(event) => form.update({ enabled: event.target.checked })}
          data-testid="settings-proactive-enabled"
        />
        Let the director work proactively
      </label>
      <NumberField
        label="Check every (minutes)"
        value={data.cadence_minutes}
        onChange={(value) => form.update({ cadence_minutes: value })}
        min={5}
        testid="settings-cadence-minutes"
      />
      <NumberField
        label="Ideas per day at most"
        value={data.max_ideas_per_day}
        onChange={(value) => form.update({ max_ideas_per_day: value })}
        min={1}
        testid="settings-max-ideas"
      />
    </SectionShell>
  );
}

/* ---------- Limits and queues ---------- */

export function LimitsSection() {
  const form = useSectionForm<LimitsData>('limits', LIMITS_DEFAULTS);
  if (form.query.isPending) {
    return (
      <p className="muted" data-testid="settings-limits-loading">
        Loading…
      </p>
    );
  }
  if (form.query.isError) {
    return (
      <SectionState
        section="limits"
        error={form.query.error}
        onRetry={() => void form.query.refetch()}
      />
    );
  }
  if (form.draft === null) return null;

  const data = form.draft;
  return (
    <SectionShell
      title="Limits and queues"
      intro="How much work runs at once and when recording pauses on silence."
      changeCount={form.changeCount}
      status={form.status}
      errorMessage={form.errorMessage}
      updatedAt={form.query.data?.updated_at ?? null}
      onSave={form.onSave}
      onUndo={form.undo}
    >
      <NumberField
        label="Concurrent tasks at most"
        value={data.max_concurrent_tasks}
        onChange={(value) => form.update({ max_concurrent_tasks: value })}
        min={1}
        testid="settings-max-concurrent"
      />
      <NumberField
        label="Task depth at most"
        value={data.max_depth}
        onChange={(value) => form.update({ max_depth: value })}
        min={1}
        testid="settings-max-depth"
      />
      <NumberField
        label="Warn after silence (seconds)"
        value={data.silence_warning_s}
        onChange={(value) => form.update({ silence_warning_s: value })}
        min={1}
        testid="settings-silence-warning"
      />
      <NumberField
        label="Pause recording after silence (seconds)"
        value={data.silence_autopause_s}
        onChange={(value) => form.update({ silence_autopause_s: value })}
        min={1}
        testid="settings-silence-autopause"
      />
      <NumberField
        label="Capture chunk size (bytes)"
        value={data.max_chunk_bytes}
        onChange={(value) => form.update({ max_chunk_bytes: value })}
        min={1024}
        testid="settings-max-chunk-bytes"
      />
    </SectionShell>
  );
}
