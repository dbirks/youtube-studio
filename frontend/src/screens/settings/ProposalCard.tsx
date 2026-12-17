/**
 * One pending guidance proposal (canvas R2-guidance.dc.html card): kind and
 * "would become vN", the reason in plain words, the readable +/- diff,
 * evidence chips linking to the revision and time, and the four owner
 * actions. "Edit first" opens an inline editor for the title and diff; the
 * edited proposal is accepted with apply=true.
 */

import { useState } from 'react';
import { Button } from '../../ui';
import { formatTimecode } from '../publish/format';
import { GuidanceDiff } from './GuidanceDiff';
import { type GuidanceProposal, guidanceKindLabel } from './types';

function evidenceHref(proposal: GuidanceProposal, revisionId: string, atMs: number): string | null {
  if (proposal.project_id === null) return null;
  if (revisionId === '' || !Number.isFinite(atMs)) return null;
  return `/projects/${proposal.project_id}/review?revision=${revisionId}&t=${String(atMs)}`;
}

/**
 * The chip text: "<label> · <timecode>". Neither part may ever print
 * undefined/null/NaN (usage review 2026-12): a missing label or a
 * non-finite time drops that part, and a chip with nothing left is not
 * rendered at all.
 */
function evidenceChipText(item: { label?: unknown; at_ms?: unknown }): string {
  const parts: string[] = [];
  if (typeof item.label === 'string' && item.label !== '') parts.push(item.label);
  if (typeof item.at_ms === 'number' && Number.isFinite(item.at_ms)) {
    parts.push(formatTimecode(item.at_ms));
  }
  return parts.join(' · ');
}

interface ProposalCardProps {
  proposal: GuidanceProposal;
  nextVersion: number | null;
  busy: boolean;
  onAccept: () => void;
  onReject: () => void;
  onProjectOnly: () => void;
  onEdit: (title: string, diffText: string) => void;
}

function ProposalCard({
  proposal,
  nextVersion,
  busy,
  onAccept,
  onReject,
  onProjectOnly,
  onEdit,
}: ProposalCardProps) {
  const [editing, setEditing] = useState(false);
  const [editTitle, setEditTitle] = useState(proposal.title);
  const [editDiff, setEditDiff] = useState(proposal.diff_text);

  if (editing) {
    return (
      <form
        className="settings__proposal"
        data-testid={`guidance-proposal-${proposal.id}`}
        onSubmit={(event) => {
          event.preventDefault();
          if (!busy && editDiff.trim() !== '') onEdit(editTitle, editDiff);
        }}
        onKeyDown={(event) => {
          if (event.key === 'Escape') {
            event.stopPropagation();
            setEditing(false);
          }
        }}
      >
        <div className="settings__proposal-head">
          <span className="settings__proposal-kind">{guidanceKindLabel(proposal.kind)}</span>
          {nextVersion !== null ? (
            <span className="settings__proposal-next">would become v{String(nextVersion)}</span>
          ) : null}
        </div>
        <label className="settings__field">
          <span className="settings__field-label">Title</span>
          <input value={editTitle} onChange={(event) => setEditTitle(event.target.value)} />
        </label>
        <label className="settings__field">
          <span className="settings__field-label">
            Change (one line per edit, + adds, − removes)
          </span>
          <textarea
            className="settings__edit-diff"
            value={editDiff}
            onChange={(event) => setEditDiff(event.target.value)}
            data-testid="guidance-edit-diff"
          />
        </label>
        <div className="settings__proposal-actions">
          <Button
            variant="primary"
            size="md"
            disabled={busy || editDiff.trim() === ''}
            onClick={() => onEdit(editTitle, editDiff)}
            data-testid="guidance-edit-accept"
          >
            Accept edited
          </Button>
          <Button variant="secondary" size="md" disabled={busy} onClick={() => setEditing(false)}>
            Cancel
          </Button>
        </div>
      </form>
    );
  }

  return (
    <div className="settings__proposal" data-testid={`guidance-proposal-${proposal.id}`}>
      <div className="settings__proposal-head">
        <span className="settings__proposal-kind">{guidanceKindLabel(proposal.kind)}</span>
        {nextVersion !== null ? (
          <span className="settings__proposal-next">would become v{String(nextVersion)}</span>
        ) : null}
      </div>
      <span className="settings__proposal-title">{proposal.title}</span>
      {proposal.reason ? (
        <span className="settings__proposal-reason">{proposal.reason}</span>
      ) : null}
      <GuidanceDiff diffText={proposal.diff_text} />
      {proposal.evidence.length > 0 ? (
        <div className="settings__evidence">
          {proposal.evidence.map((item) => {
            const text = evidenceChipText(item);
            if (text === '') return null;
            const revisionId = typeof item.revision_id === 'string' ? item.revision_id : '';
            const atMs =
              typeof item.at_ms === 'number' && Number.isFinite(item.at_ms) ? item.at_ms : 0;
            const href = evidenceHref(proposal, revisionId, atMs);
            const key = `${revisionId}-${String(atMs)}-${text}`;
            return href !== null ? (
              <a className="settings__evidence-chip" href={href} key={key}>
                {text}
              </a>
            ) : (
              <span className="settings__evidence-chip" key={key}>
                {text}
              </span>
            );
          })}
        </div>
      ) : null}
      <div className="settings__proposal-actions">
        <Button
          variant="primary"
          size="md"
          disabled={busy}
          onClick={onAccept}
          data-testid={`guidance-accept-${proposal.id}`}
        >
          Accept
        </Button>
        <Button
          variant="secondary"
          size="md"
          disabled={busy}
          onClick={() => setEditing(true)}
          data-testid={`guidance-edit-${proposal.id}`}
        >
          Edit first
        </Button>
        <Button
          variant="quiet"
          size="md"
          disabled={busy}
          onClick={onReject}
          data-testid={`guidance-reject-${proposal.id}`}
        >
          Reject
        </Button>
        <Button
          variant="quiet"
          size="md"
          disabled={busy}
          onClick={onProjectOnly}
          data-testid={`guidance-project-only-${proposal.id}`}
        >
          Only for this project
        </Button>
      </div>
    </div>
  );
}

export { ProposalCard };
