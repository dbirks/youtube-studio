/**
 * Settings sections (task: Voices, Models and endpoints, Proactive work,
 * Limits and queues, YouTube channel). Each section loads
 * GET /api/settings/{section}, edits a local draft and saves with PUT after
 * an explicit Save click. Secrets render only as "Configured" / "Not
 * configured" with the environment variable to set — never an input.
 *
 * Sections only offer what the contract can do: the backend has no
 * voice-listing or sample endpoint, so the Voices section shows the current
 * default voice and marks auditioning plainly unavailable (VoicesSection).
 */

import { type ReactNode, useEffect, useRef, useState } from 'react';
import { ApiError } from '../../api/client';
import { Button } from '../../ui';
import { formatDate } from '../publish/format';
import { useSaveSetting, useSetting } from './queries';
import { SECRET_ENV_VARS, type SettingSectionName } from './types';

/* ---------- Shared section shell ---------- */

export type DraftStatus = 'idle' | 'saving' | 'saved' | 'error';

interface SectionShellProps {
  title: string;
  intro?: string;
  dirty: boolean;
  status: DraftStatus;
  errorMessage: string;
  updatedAt: string | null;
  onSave: () => void;
  children: ReactNode;
}

export function SectionShell({
  title,
  intro,
  dirty,
  status,
  errorMessage,
  updatedAt,
  onSave,
  children,
}: SectionShellProps) {
  return (
    <section
      className="settings__section"
      data-testid={`settings-${title.toLowerCase().replace(/[^a-z]+/g, '-')}`}
    >
      <div className="settings__section-head">
        <h2>{title}</h2>
        {updatedAt !== null ? (
          <span className="settings__updated">Updated {formatDate(updatedAt)}</span>
        ) : null}
      </div>
      {intro !== undefined ? <p className="settings__intro">{intro}</p> : null}
      {children}
      <div className="settings__save-row">
        <Button variant="primary" onClick={onSave} disabled={!dirty || status === 'saving'}>
          {status === 'saving' ? 'Saving…' : 'Save'}
        </Button>
        {status === 'saved' ? <span className="settings__save-note">Saved</span> : null}
        {status === 'error' ? (
          <span className="settings__save-error" role="alert">
            {errorMessage}
          </span>
        ) : null}
      </div>
    </section>
  );
}

/** Loads one section and manages the draft/Save lifecycle. */
export function useSectionForm<T>(section: SettingSectionName, defaults: T) {
  const query = useSetting(section);
  const [draft, setDraft] = useState<T | null>(null);
  const [dirty, setDirty] = useState(false);
  const [status, setStatus] = useState<DraftStatus>('idle');
  const save = useSaveSetting(section);
  const lastSection = useRef<SettingSectionName | null>(null);

  useEffect(() => {
    const data = query.data;
    if (data === undefined) return;
    if (lastSection.current !== section || !dirty) {
      setDraft({ ...defaults, ...(data.data as Partial<T>) });
      setDirty(false);
      lastSection.current = section;
    }
  }, [query.data, section, defaults, dirty]);

  function update(patch: Partial<T>): void {
    setDraft((prev) => (prev === null ? prev : { ...prev, ...patch }));
    setDirty(true);
    setStatus('idle');
  }

  function onSave(): void {
    if (draft === null) return;
    setStatus('saving');
    save.mutate(draft as Record<string, unknown>, {
      onSuccess: () => {
        setStatus('saved');
        setDirty(false);
      },
      onError: () => setStatus('error'),
    });
  }

  return {
    query,
    draft,
    update,
    dirty,
    status,
    errorMessage: save.error instanceof ApiError ? save.error.message : 'Saving failed. Try again.',
    onSave,
  };
}

function isEndpointDown(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.code === 'network_error' || error.status === 0 || error.status >= 500)
  );
}

export function SectionState({
  section,
  error,
  onRetry,
}: {
  section: SettingSectionName;
  error: unknown;
  onRetry?: () => void;
}) {
  const down = isEndpointDown(error);
  return (
    <div
      className="settings__section-state"
      data-testid={`settings-${section}-${down ? 'down' : 'error'}`}
    >
      <p className="muted">
        {down
          ? "Can't reach the studio server. Settings are safe; this page loads again when the server is back."
          : "This settings section can't be loaded right now."}
      </p>
      {onRetry !== undefined ? (
        <div>
          <Button variant="secondary" onClick={onRetry}>
            Try again
          </Button>
        </div>
      ) : null}
    </div>
  );
}

export function SecretStatusRow({
  name,
  secretKey,
  configured,
}: {
  name: string;
  secretKey: string;
  configured: boolean;
}) {
  const envVar = SECRET_ENV_VARS[secretKey] ?? secretKey;
  return (
    <div className="settings__secret" data-testid={`settings-secret-${secretKey}`}>
      <span className="settings__field-label">{name}</span>
      <span className={`settings__secret-state${configured ? ' settings__secret-state--on' : ''}`}>
        {configured ? 'Configured' : 'Not configured'}
      </span>
      <span className="settings__hint">
        {configured
          ? 'Set through the environment; it is never shown here.'
          : `To set it, define ${envVar} in the server environment and restart.`}
      </span>
    </div>
  );
}

export function NumberField({
  label,
  value,
  onChange,
  min = 0,
  testid,
}: {
  label: string;
  value: number;
  onChange: (value: number) => void;
  min?: number;
  testid: string;
}) {
  return (
    <label className="settings__field">
      <span className="settings__field-label">{label}</span>
      <input
        type="number"
        min={min}
        value={String(value)}
        onChange={(event) => {
          const parsed = Number(event.target.value);
          onChange(Number.isFinite(parsed) ? parsed : value);
        }}
        data-testid={testid}
      />
    </label>
  );
}

export function TextField({
  label,
  value,
  onChange,
  testid,
  placeholder,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  testid: string;
  placeholder?: string;
}) {
  return (
    <label className="settings__field">
      <span className="settings__field-label">{label}</span>
      <input
        value={value}
        placeholder={placeholder}
        onChange={(event) => onChange(event.target.value)}
        data-testid={testid}
      />
    </label>
  );
}
