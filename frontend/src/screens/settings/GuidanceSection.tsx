/**
 * Guidance section (canvas R2-guidance.dc.html, ADR 0010).
 *
 * Current version with its date, pending proposals with kind, the reason in
 * plain words, a readable +/- diff, evidence links to the revision and time,
 * and the four owner actions: Accept, Edit first, Reject, Only for this
 * project. Nothing changes until the owner acts; older versions stay listed
 * because old videos keep the version they were made with.
 */

import { useState } from 'react';
import './guidance.css';
import { ApiError } from '../../api/client';
import { useIsPhone } from '../../shell/Header';
import { Button, SectionLabel } from '../../ui';
import { formatDate } from '../publish/format';
import { ProposalCard } from './ProposalCard';
import {
  useAcceptProposal,
  useEditProposal,
  useGuidance,
  useProjectOnlyProposal,
  useRejectProposal,
} from './queries';
import { type GuidanceVersion, guidanceKindLabel, guidanceProposalStateWord } from './types';

function isEndpointDown(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.code === 'network_error' || error.status === 0 || error.status >= 500)
  );
}

function VersionRow({ version }: { version: GuidanceVersion }) {
  return (
    <details className="settings__version" data-testid={`guidance-version-${version.version}`}>
      <summary>
        <span>v{String(version.version)}</span>
        <span className="settings__hint">accepted {formatDate(version.accepted_at)}</span>
      </summary>
      <div className="settings__version-body">
        <SectionLabel>Teaching guide</SectionLabel>
        <p>{version.teaching_guide}</p>
        <SectionLabel>Visual guide</SectionLabel>
        <p>{version.visual_guide}</p>
      </div>
    </details>
  );
}

export function GuidanceSection() {
  const isPhone = useIsPhone();
  const guidance = useGuidance();
  const accept = useAcceptProposal();
  const reject = useRejectProposal();
  const projectOnly = useProjectOnlyProposal();
  const edit = useEditProposal();
  const [pendingId, setPendingId] = useState<string | null>(null);

  if (guidance.isPending) {
    return (
      <p className="muted" data-testid="guidance-loading">
        Loading…
      </p>
    );
  }
  if (guidance.isError) {
    const down = isEndpointDown(guidance.error);
    return (
      <div
        className="settings__section-state"
        data-testid={down ? 'guidance-down' : 'guidance-error'}
      >
        <p className="muted">
          {down
            ? "Can't reach the studio server. Your guidance is safe; this page loads again when the server is back."
            : "Guidance can't be loaded right now."}
        </p>
        <div>
          <Button variant="secondary" onClick={() => void guidance.refetch()}>
            Try again
          </Button>
        </div>
      </div>
    );
  }

  const { current, versions, proposals } = guidance.data;
  const pending = proposals.filter((proposal) => proposal.state === 'pending');
  const resolved = proposals.filter((proposal) => proposal.state !== 'pending');
  const nextVersion = current !== null ? current.version + 1 : null;
  const busy = (id: string): boolean => pendingId === id;

  function run(action: 'accept' | 'reject' | 'project_only', id: string): void {
    setPendingId(id);
    const mutation = action === 'accept' ? accept : action === 'reject' ? reject : projectOnly;
    mutation.mutate(id, { onSettled: () => setPendingId(null) });
  }

  function runEdit(
    id: string,
    title: string,
    diffText: string,
    content: Record<string, unknown>,
  ): void {
    setPendingId(id);
    edit.mutate(
      { proposalId: id, title, diff_text: diffText, proposed_content: content },
      { onSettled: () => setPendingId(null) },
    );
  }

  const errorText = accept.error ?? reject.error ?? projectOnly.error ?? edit.error;
  const errorMessage =
    errorText instanceof ApiError ? errorText.message : 'That action failed. Try again.';

  return (
    <section className="settings__section" data-testid="settings-guidance">
      <div className="settings__section-head">
        {isPhone ? null : <h2>Guidance</h2>}
        {current !== null ? (
          <span className="settings__guidance-meta" data-testid="guidance-current">
            teaching and visual guide v{String(current.version)} · accepted{' '}
            {formatDate(current.accepted_at)}
          </span>
        ) : (
          <span className="settings__guidance-meta" data-testid="guidance-current">
            no version yet
          </span>
        )}
      </div>
      <p className="settings__intro">
        The director suggests changes when your feedback repeats. Nothing changes until you accept.
        Old videos keep the version they were made with.
      </p>

      {current === null && pending.length === 0 ? (
        <p className="muted" data-testid="guidance-empty">
          No guidance yet. The director writes the first version after your first project, and
          proposes changes as your feedback repeats.
        </p>
      ) : null}

      {pending.map((proposal) => (
        <ProposalCard
          key={proposal.id}
          proposal={proposal}
          nextVersion={nextVersion}
          busy={busy(proposal.id)}
          onAccept={() => run('accept', proposal.id)}
          onReject={() => run('reject', proposal.id)}
          onProjectOnly={() => run('project_only', proposal.id)}
          onEdit={(title, diffText) =>
            runEdit(proposal.id, title, diffText, proposal.proposed_content)
          }
        />
      ))}

      {pending.length === 0 && resolved.length === 0 && current !== null ? (
        <p className="muted" data-testid="guidance-no-proposals">
          No proposals right now. The director suggests changes when your feedback repeats.
        </p>
      ) : null}

      {errorText != null ? (
        <p className="settings__save-error" role="alert" data-testid="guidance-action-error">
          {errorMessage}
        </p>
      ) : null}

      {resolved.length > 0 ? (
        <div className="settings__resolved">
          <SectionLabel>Earlier decisions</SectionLabel>
          {resolved.map((proposal) => (
            <div className="settings__resolved-row" key={proposal.id}>
              <span>
                {guidanceKindLabel(proposal.kind)}: {proposal.title}
              </span>
              <span className="settings__hint">
                {guidanceProposalStateWord(proposal.state)}
                {proposal.resolved_at !== null ? ` ${formatDate(proposal.resolved_at)}` : ''}
              </span>
            </div>
          ))}
        </div>
      ) : null}

      {versions.length > 0 ? (
        <div className="settings__versions">
          <SectionLabel>Older versions</SectionLabel>
          {versions.map((version) => (
            <VersionRow version={version} key={version.id} />
          ))}
        </div>
      ) : null}
    </section>
  );
}
