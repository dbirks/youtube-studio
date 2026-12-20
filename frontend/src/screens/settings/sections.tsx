/**
 * Settings sections (task: Voices, Models and endpoints, Proactive work,
 * Limits and queues, YouTube channel). Each section loads
 * GET /api/settings/{section}, edits a local draft and saves with PUT after
 * an explicit Save. Secrets render only as "Configured" / "Not configured"
 * with the environment variable to set — never an input.
 *
 * Rule 7 (handoff "Phone page rules"): a form's Save lives in a bottom bar
 * that appears only when something changed — "1 unsaved change · Undo ·
 * Save" — never a disabled grey Save sitting under the form (phone and
 * desktop). Undo restores the values the section loaded with.
 *
 * Rule 1: on the phone the shell header already says the section, so the
 * body does not repeat the title as a heading.
 *
 * Sections only offer what the contract can do: the backend has no
 * voice-listing or sample endpoint, so the Voices section shows the current
 * default voice and marks auditioning plainly unavailable (VoicesSection).
 */

import { type ReactNode, useEffect, useRef, useState } from 'react';
import { ApiError } from '../../api/client';
import { useIsPhone } from '../../shell/Header';
import { Button } from '../../ui';
import { formatDate } from '../publish/format';
import { useSaveSetting, useSetting } from './queries';
import { SECRET_ENV_VARS, type SettingSectionName } from './types';

/* ---------- Shared section shell ---------- */

export type DraftStatus = 'idle' | 'saving' | 'saved' | 'error';

interface SectionShellProps {
  title: string;
  intro?: string;
  /** Fields whose draft value differs from what the section loaded with. */
  changeCount: number;
  status: DraftStatus;
  errorMessage: string;
  updatedAt: string | null;
  onSave: () => void;
  onUndo: () => void;
  children: ReactNode;
}

/**
 * The rule-7 save bar: visible only while the draft differs from the loaded
 * values (or while a save is in flight). Phone: fixed to the bottom of the
 * viewport (canvas R3-settings-section.dc.html). Desktop: sticky at the
 * bottom of the section.
 */
export function SaveBar({
  changeCount,
  status,
  errorMessage,
  onSave,
  onUndo,
}: {
  changeCount: number;
  status: DraftStatus;
  errorMessage: string;
  onSave: () => void;
  onUndo: () => void;
}) {
  const plural = changeCount === 1 ? 'change' : 'changes';
  return (
    <div className="settings__save-bar" data-testid="settings-save-bar">
      {status === 'error' ? (
        <p className="settings__save-error" role="alert" data-testid="settings-save-error">
          {errorMessage}
        </p>
      ) : null}
      <span className="settings__save-count" data-testid="settings-save-count">
        {String(changeCount)} unsaved {plural}
      </span>
      <button
        type="button"
        className="settings__save-undo"
        onClick={onUndo}
        data-testid="settings-save-undo"
      >
        Undo
      </button>
      <button
        type="button"
        className="settings__save-save"
        onClick={onSave}
        disabled={status === 'saving'}
        data-testid="settings-save"
      >
        {status === 'saving' ? 'Saving…' : 'Save'}
      </button>
    </div>
  );
}

export function SectionShell({
  title,
  intro,
  changeCount,
  status,
  errorMessage,
  updatedAt,
  onSave,
  onUndo,
  children,
}: SectionShellProps) {
  const isPhone = useIsPhone();
  const showBar = changeCount > 0 || status === 'saving';
  return (
    <section
      className={`settings__section${showBar ? ' settings__section--bar' : ''}`}
      data-testid={`settings-${title.toLowerCase().replace(/[^a-z]+/g, '-')}`}
    >
      {isPhone ? null : (
        <div className="settings__section-head">
          <h2>{title}</h2>
          {updatedAt !== null ? (
            <span className="settings__updated">Updated {formatDate(updatedAt)}</span>
          ) : null}
        </div>
      )}
      {intro !== undefined ? <p className="settings__intro">{intro}</p> : null}
      {status === 'saved' ? (
        <span className="settings__save-note" role="status" data-testid="settings-save-note">
          Saved
        </span>
      ) : null}
      {children}
      {showBar ? (
        <SaveBar
          changeCount={changeCount}
          status={status}
          errorMessage={errorMessage}
          onSave={onSave}
          onUndo={onUndo}
        />
      ) : null}
    </section>
  );
}

/**
 * Loads one section and manages the draft/Save lifecycle. The draft is
 * compared key by key against the values the section loaded with, so the
 * save bar counts real unsaved changes and Undo can restore the load state.
 */
export function useSectionForm<T extends object>(section: SettingSectionName, defaults: T) {
  const query = useSetting(section);
  const [draft, setDraft] = useState<T | null>(null);
  const [baseline, setBaseline] = useState<T | null>(null);
  const [status, setStatus] = useState<DraftStatus>('idle');
  const save = useSaveSetting(section);
  const lastSection = useRef<SettingSectionName | null>(null);
  const editedRef = useRef(false);

  useEffect(() => {
    const data = query.data;
    if (data === undefined) return;
    // Reset on a new section, or when the load state arrives untouched.
    if (lastSection.current !== section || !editedRef.current) {
      const next: T = { ...defaults, ...(data.data as Partial<T>) };
      setDraft(next);
      setBaseline(next);
      lastSection.current = section;
    }
  }, [query.data, section, defaults]);

  function update(patch: Partial<T>): void {
    setDraft((prev) => (prev === null ? prev : { ...prev, ...patch }));
    editedRef.current = true;
    setStatus('idle');
  }

  function onUndo(): void {
    if (baseline === null) return;
    setDraft(baseline);
    editedRef.current = false;
    setStatus('idle');
  }

  function onSave(): void {
    if (draft === null) return;
    setStatus('saving');
    save.mutate(draft as Record<string, unknown>, {
      onSuccess: () => {
        setStatus('saved');
        // The saved draft is the new baseline: the bar hides at once and the
        // refetch that follows only confirms the server's copy.
        setBaseline(draft);
        editedRef.current = false;
      },
      onError: () => setStatus('error'),
    });
  }

  let changeCount = 0;
  if (draft !== null && baseline !== null) {
    for (const key of Object.keys(baseline) as (keyof T)[]) {
      if (!Object.is(draft[key], baseline[key])) changeCount += 1;
    }
  }

  return {
    query,
    draft,
    update,
    undo: onUndo,
    changeCount,
    dirty: changeCount > 0,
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
