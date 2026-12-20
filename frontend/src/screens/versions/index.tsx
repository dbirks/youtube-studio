/**
 * Versions screen (handoff 04, canvas R2-versions.dc.html).
 *
 * One candidate's revisions, newest first: what changed, the remark that
 * caused it (quoted), branches indented. The selected revision gets a
 * preview with "Branch from here" and "Compare with …" (both POST
 * /restore; nothing is overwritten) and "Restore as rev N" for older
 * revisions — restoring the newest would only copy what is already latest,
 * so it is hidden there. Compare with both chosen via query parameters.
 * Failed and unfinished revisions are listed but have no preview or
 * restore.
 */

import { useEffect, useMemo, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router';
import { ApiError, isNetworkFailure, isNotFound } from '../../api/client';
import { useProject, useRevision } from '../../api/queries';
import type { Candidate, RevisionSummary } from '../../api/types';
import { useIsPhone } from '../../shell/Header';
import {
  Button,
  Icon,
  Poster,
  ProjectNotFound,
  plainFailureSummary,
  RevisionFailure,
  SectionLabel,
} from '../../ui';

import { MissingVideo } from '../review/MissingVideo';
import {
  formatRevisionDate,
  hasRawChangeDetail,
  isRevisionRunning,
  oneLineChangeSummary,
  ownerNoteWords,
  revisionStatus,
} from './format';
import { candidatePickerLabel } from './picker';
import { useRestoreRevision } from './queries';
import './versions.css';

/** Marks the active screen so this stylesheet can adapt the shell panel. */
function useBodyScreen(name: string): void {
  useEffect(() => {
    document.body.dataset.screen = name;
    return () => {
      delete document.body.dataset.screen;
    };
  }, [name]);
}

function isEndpointDown(error: unknown): boolean {
  return error instanceof ApiError && (isNetworkFailure(error) || error.status >= 500);
}

/** Newest first: number descending, then ready time descending. */
function sortNewestFirst(revisions: RevisionSummary[]): RevisionSummary[] {
  return [...revisions].sort((a, b) => {
    if (b.number !== a.number) return b.number - a.number;
    const at = a.ready_at ?? '';
    const bt = b.ready_at ?? '';
    return bt.localeCompare(at);
  });
}

/** "rev 3", "rev 2a", "rev 2b": branches get a letter inside their number. */
function revisionLabels(revisions: RevisionSummary[]): Map<string, string> {
  const labels = new Map<string, string>();
  const byNumber = new Map<number, RevisionSummary[]>();
  for (const revision of revisions) {
    const group = byNumber.get(revision.number) ?? [];
    group.push(revision);
    byNumber.set(revision.number, group);
  }
  for (const [number, group] of byNumber) {
    const ascending = [...group].sort((a, b) => (a.ready_at ?? '').localeCompare(b.ready_at ?? ''));
    let branchIndex = 0;
    for (const revision of ascending) {
      if (revision.branch) {
        labels.set(revision.id, `rev ${String(number)}${String.fromCharCode(97 + branchIndex)}`);
        branchIndex += 1;
      } else {
        labels.set(revision.id, `rev ${String(number)}`);
      }
    }
  }
  return labels;
}

function pickDefaultCandidate(candidates: Candidate[]): Candidate | null {
  if (candidates.length === 0) return null;
  return (
    [...candidates].sort((a, b) => {
      if (b.revisions.length !== a.revisions.length) return b.revisions.length - a.revisions.length;
      return a.position - b.position;
    })[0] ?? null
  );
}

export default function VersionsScreen() {
  useBodyScreen('versions');
  const isPhone = useIsPhone();
  const { projectId = '' } = useParams();
  const projectQuery = useProject(projectId);
  const [searchParams, setSearchParams] = useSearchParams();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [actionNote, setActionNote] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  /* A ready revision can have no video file, and a file can fail to load:
     the preview then says so instead of showing black (usage review
     2026-12). */
  const [previewErrored, setPreviewErrored] = useState(false);
  // biome-ignore lint/correctness/useExhaustiveDependencies: a new selection resets the load error
  useEffect(() => {
    setPreviewErrored(false);
  }, [selectedId]);

  const candidates = projectQuery.data?.candidates ?? [];
  const candidateParam = searchParams.get('candidate');
  const candidate =
    candidates.find((item) => item.id === candidateParam) ?? pickDefaultCandidate(candidates);
  const candidateIndex = candidates.findIndex((item) => item.id === candidate?.id);
  const candidatePosition = candidateIndex >= 0 ? candidateIndex + 1 : 1;

  const revisions = useMemo(
    () => (candidate === null ? [] : sortNewestFirst(candidate.revisions)),
    [candidate],
  );
  const labels = useMemo(() => revisionLabels(revisions), [revisions]);
  const latestReadyId =
    candidate?.latest_ready_revision_id ??
    revisions.find((revision) => revision.state === 'ready')?.id ??
    null;
  const selected =
    revisions.find((revision) => revision.id === selectedId) ??
    revisions.find((revision) => revision.id === latestReadyId) ??
    revisions[0] ??
    null;
  const selectedRevision = useRevision(selected?.id ?? null);
  const restore = useRestoreRevision(projectId);

  if (projectQuery.isPending) {
    return (
      <div className="versions" data-testid="versions-loading">
        <p className="muted">Loading…</p>
      </div>
    );
  }
  if (projectQuery.isError) {
    if (isNotFound(projectQuery.error)) {
      return (
        <div className="versions" data-testid="versions-not-found">
          <ProjectNotFound />
        </div>
      );
    }
    const down = isEndpointDown(projectQuery.error);
    return (
      <div className="versions" data-testid={down ? 'versions-down' : 'versions-error'}>
        {!isPhone ? <h1>Versions</h1> : null}
        <p className="muted versions__state-text">
          {down
            ? "Can't reach the studio server. Revisions are safe on the server; this page loads again when it is back."
            : 'This page failed to load. Try again.'}
        </p>
        <Button onClick={() => void projectQuery.refetch()}>Retry</Button>
      </div>
    );
  }

  const nextNumber =
    revisions.length === 0 ? 1 : Math.max(...revisions.map((revision) => revision.number)) + 1;
  const readyOtherThan = (list: RevisionSummary[]): RevisionSummary | null =>
    [...list]
      .filter((revision) => revision.state === 'ready' && revision.id !== selected?.id)
      .sort((a, b) => (b.ready_at ?? '').localeCompare(a.ready_at ?? ''))[0] ?? null;
  const compareTarget =
    selected === null
      ? null
      : (readyOtherThan(candidate?.revisions ?? []) ??
        readyOtherThan(candidates.flatMap((item) => item.revisions)));

  const selectCandidate = (id: string): void => {
    setSearchParams(
      (previous) => {
        const next = new URLSearchParams(previous);
        next.set('candidate', id);
        return next;
      },
      { replace: true },
    );
    setSelectedId(null);
    setActionNote(null);
  };

  const runRestore = (as: 'revision' | 'branch'): void => {
    if (selected === null) return;
    setActionError(null);
    restore.mutate(
      { revisionId: selected.id, as },
      {
        onSuccess: (summary) => {
          setActionNote(
            as === 'revision'
              ? `Restored as rev ${String(summary.number)}. Nothing was overwritten.`
              : `Branched from ${labels.get(selected.id) ?? `rev ${String(selected.number)}`}. Nothing was overwritten.`,
          );
        },
        onError: () => setActionError('The request failed. Nothing was changed; try again.'),
      },
    );
  };

  const selectedReady = selected !== null && selected.state === 'ready';
  const approvalNote =
    selected !== null && selected.approved_at !== null
      ? `${labels.get(selected.id) ?? `rev ${String(selected.number)}`}'s approval covers its exact render only. Publishing another revision needs its own approval.`
      : 'Every revision needs its own approval before publishing.';

  return (
    <div className="versions" data-testid="versions">
      {isPhone ? (
        <>
          {candidate !== null ? (
            <div className="versions__video-picker">
              <select
                className="versions__video-picker-select"
                data-testid="versions-video-picker"
                aria-label="Video"
                title={candidatePickerLabel(
                  candidate.title,
                  candidatePosition - 1,
                  candidates.length,
                )}
                value={candidate.id}
                onChange={(event) => selectCandidate(event.target.value)}
              >
                {candidates.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.title}
                  </option>
                ))}
              </select>
              <span className="versions__video-picker-count" aria-hidden="true">
                {String(candidatePosition)} of {String(candidates.length)}
              </span>
              <Icon name="chevron-right" size={18} className="versions__picker-chevron" />
            </div>
          ) : null}
          <span className="mono versions__meta versions__meta--phone" data-testid="versions-meta">
            {String(revisions.length)} revisions · nothing is ever overwritten
          </span>
        </>
      ) : (
        <>
          <div className="versions__title-row">
            <h1>{`${candidate?.title ?? 'Project'} · versions`}</h1>
            <span className="mono versions__meta" data-testid="versions-meta">
              {String(revisions.length)} revisions · nothing is ever overwritten
            </span>
          </div>
          {candidates.length > 1 ? (
            <fieldset className="versions__candidates" aria-label="Candidate">
              {candidates.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  className={`chip versions__candidate${candidate?.id === item.id ? ' chip--selected' : ''}`}
                  aria-pressed={candidate?.id === item.id}
                  onClick={() => selectCandidate(item.id)}
                >
                  {item.title}
                </button>
              ))}
            </fieldset>
          ) : null}
        </>
      )}

      {revisions.length === 0 ? (
        <p className="muted" data-testid="versions-empty">
          No revisions yet. Finished revisions appear here.
        </p>
      ) : (
        <div className="versions__content">
          <div className="versions__list" data-testid="versions-list">
            {revisions.map((revision) => {
              const status = revisionStatus(revision, revision.id === latestReadyId);
              const isSelected = selected?.id === revision.id;
              const label = labels.get(revision.id) ?? `rev ${String(revision.number)}`;
              /* One line of what changed plus the short remark quote; the
                 raw comparison text stays behind "Show details". A failed
                 revision has no change summary: its plain failure line
                 takes that place (ui-compare-publish2 item 2). */
              const changeLine =
                oneLineChangeSummary(revision.change_summary) !== '' || revision.state !== 'failed'
                  ? oneLineChangeSummary(revision.change_summary)
                  : plainFailureSummary(revision.error);
              return (
                <div className="versions__item" key={revision.id}>
                  <button
                    type="button"
                    className={`versions__row${isSelected ? ' versions__row--selected' : ''}${revision.branch ? ' versions__row--branch' : ''}`}
                    aria-pressed={isSelected}
                    data-testid="versions-row"
                    data-revision-id={revision.id}
                    onClick={() => {
                      setSelectedId(revision.id);
                      setActionNote(null);
                    }}
                  >
                    <span className="versions__row-thumb">
                      {revision.state === 'ready' ? (
                        <VersionsThumb revision={revision} />
                      ) : (
                        <span
                          className={`versions__row-thumb-placeholder${isRevisionRunning(revision) ? ' versions__row-thumb-placeholder--dashed' : ''}${revision.state === 'failed' ? ' versions__row-thumb-placeholder--failed' : ''}`}
                          aria-hidden="true"
                        >
                          {revision.state === 'failed' ? (
                            <Icon name="x" size={18} className="versions__row-thumb-icon" />
                          ) : null}
                        </span>
                      )}
                    </span>
                    <span className="versions__row-body">
                      <span className="versions__row-line1">
                        <span className="mono versions__row-rev">{label}</span>
                        {status.text !== '' ? (
                          <span
                            className={`versions__row-status versions__row-status--${status.colour ?? 'muted'}`}
                          >
                            {status.text}
                          </span>
                        ) : null}
                        <span className="mono versions__row-date">
                          {formatRevisionDate(revision.ready_at)}
                        </span>
                      </span>
                      {changeLine !== '' ? (
                        <span className="versions__row-change">{changeLine}</span>
                      ) : null}
                      {revision.cause_quote !== null && revision.cause_quote !== '' ? (
                        <span className="versions__row-cause">
                          Your note: “{ownerNoteWords(revision.cause_quote)}”
                        </span>
                      ) : null}
                    </span>
                  </button>
                  {hasRawChangeDetail(revision.change_summary) ? (
                    <details className="versions__details">
                      <summary>Show details</summary>
                      <p className="versions__details-text">{revision.change_summary}</p>
                    </details>
                  ) : null}
                  {/* Long owner notes are clamped to one line on the row;
                      the full words stay expandable here, quoted once. */}
                  {revision.cause_quote !== null &&
                  revision.cause_quote !== '' &&
                  ownerNoteWords(revision.cause_quote).length > 40 ? (
                    <details className="versions__details" data-testid="versions-note-details">
                      <summary>Show full note</summary>
                      <p className="versions__details-text">
                        Your note: “{ownerNoteWords(revision.cause_quote)}”
                      </p>
                    </details>
                  ) : null}
                </div>
              );
            })}
          </div>

          <div className="versions__preview" hidden={isPhone}>
            <SectionLabel>
              {selected === null
                ? 'PREVIEW'
                : `${(labels.get(selected.id) ?? 'rev').toUpperCase()} · PREVIEW`}
            </SectionLabel>
            {selected === null || !selectedReady ? (
              <div
                className="versions__preview-placeholder"
                data-testid={
                  selected !== null && selected.state === 'failed'
                    ? 'versions-preview-failed'
                    : 'versions-preview-pending'
                }
              >
                {selected === null ? (
                  <span className="muted">Select a finished revision to preview it.</span>
                ) : selected.state === 'failed' ? (
                  <>
                    <span className="versions__preview-failed-title">Render failed</span>
                    {/* One plain sentence first; the raw server text stays
                        behind "Show details". */}
                    <span className="versions__preview-failed-reason">
                      <RevisionFailure error={selected.error} />
                    </span>
                  </>
                ) : selectedRevision.isPending ? (
                  <span className="muted">Loading preview…</span>
                ) : (
                  <span className="versions__preview-pending-text">
                    {selected.detail === ''
                      ? selected.state
                      : `${selected.state} · ${selected.detail}`}
                    {selected.progress !== null
                      ? ` ${String(Math.round(selected.progress * 100))}%`
                      : ''}
                  </span>
                )}
              </div>
            ) : selectedRevision.isPending || selectedRevision.data === undefined ? (
              <span className="muted versions__preview-loading">Loading preview…</span>
            ) : (selectedRevision.data.video_url ?? '') === '' || previewErrored ? (
              /* Ready but the video file is missing, or it failed to load:
                 say so and offer the remediation — never an empty black
                 player (usage review 2026-12). */
              <div
                className="versions__preview-video versions__preview-no-video"
                data-testid="versions-preview-no-video"
              >
                <MissingVideo revision={selectedRevision.data} />
              </div>
            ) : (
              /* biome-ignore lint/a11y/useMediaCaption: captions are drawn into the MP4 (contract rule); no second caption layer on the player. */
              <video
                className="versions__preview-video"
                data-testid="versions-preview-video"
                controls
                playsInline
                preload="metadata"
                src={selectedRevision.data.video_url ?? undefined}
                poster={selectedRevision.data.poster_url || undefined}
                onError={() => setPreviewErrored(true)}
              />
            )}
            {selectedReady ? (
              <>
                <div className="versions__preview-actions">
                  {/* Restore POSTs /restore and never overwrites, but on the
                      newest revision it would only copy what is already
                      latest: hidden there, offered for older revisions
                      (owner decision; the branch button stays for any
                      finished revision). */}
                  {selected.id !== latestReadyId ? (
                    <Button
                      data-testid="versions-restore"
                      disabled={restore.isPending}
                      onClick={() => runRestore('revision')}
                    >
                      Restore as rev {String(nextNumber)}
                    </Button>
                  ) : null}
                  <Button
                    data-testid="versions-branch"
                    disabled={restore.isPending}
                    onClick={() => runRestore('branch')}
                  >
                    Branch from here
                  </Button>
                  {compareTarget !== null ? (
                    <Link
                      className="btn btn--md btn--secondary versions__compare"
                      data-testid="versions-compare"
                      to={`/projects/${projectId}/compare?a=${encodeURIComponent(selected.id)}&b=${encodeURIComponent(compareTarget.id)}`}
                    >
                      Compare with{' '}
                      {labels.get(compareTarget.id) ?? `rev ${String(compareTarget.number)}`}
                    </Link>
                  ) : null}
                </div>
                {actionNote !== null ? (
                  <p className="versions__action-note" data-testid="versions-action-note">
                    {actionNote}
                  </p>
                ) : null}
                {actionError !== null ? (
                  <p className="versions__action-error" data-testid="versions-action-error">
                    {actionError}
                  </p>
                ) : null}
              </>
            ) : null}
            <p className="versions__approval-note">{approvalNote}</p>
          </div>
        </div>
      )}
    </div>
  );
}

/** Poster for a ready revision: the summary carries poster_url, so listing a
 *  row never fetches the whole revision for an image. */
function VersionsThumb({ revision }: { revision: RevisionSummary }) {
  return <Poster src={revision.poster_url} alt="" />;
}
