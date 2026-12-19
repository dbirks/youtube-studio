/**
 * The approval card (canvas R2-publish.dc.html right column). It says in
 * words exactly what is being approved — this render, these fields, the
 * channel, the visibility and the scheduled date with its time zone — and
 * only then offers "Approve and upload". Public visibility requires a second
 * confirmation. A not-connected channel gets an explanation and the export
 * download instead. After approval the note says what is true for the
 * operation's actual state (running, needs attention, failed, complete),
 * and a failed save offers "Try again".
 */

import { Button, SectionLabel } from '../../ui';
import './publish-approval.css';
import { formatDateTime, formatTimecode, revisionHeading, timeZoneLabel } from './format';
import { OperationRow } from './OperationRow';
import { PRIVACY_LABELS, type PublishPage } from './types';

export type SaveStatus = 'idle' | 'saving' | 'saved' | 'error' | 'unsaved';

interface ApprovalCardProps {
  page: PublishPage;
  /** The video's own title (its candidate), for the headings. */
  videoTitle: string;
  /** Privacy currently on screen (the local draft). */
  privacy: keyof typeof PRIVACY_LABELS;
  publishAt: string | null;
  saveStatus: SaveStatus;
  canApprove: boolean;
  approvePending: boolean;
  confirmingPublic: boolean;
  /** True once an approval was seen this session and then cleared. */
  approvalCleared: boolean;
  problems: string[];
  onApprove: () => void;
  onCancelConfirm: () => void;
  onConfirmPublic: () => void;
  /** "Try again" after a failed save. */
  onRetrySave: () => void;
  onResume: () => void;
  resumePending: boolean;
}

/**
 * What exactly the Approve button covers: the video itself (playable), its
 * length, the channel, the title and the visibility with the scheduled
 * time. The owner can check the version next to the button instead of
 * approving a render they have not seen (handoff 06; ADR 0009).
 */
function ApprovalTarget({
  page,
  videoTitle,
  privacy,
  publishAt,
}: {
  page: PublishPage;
  videoTitle: string;
  privacy: keyof typeof PRIVACY_LABELS;
  publishAt: string | null;
}) {
  const { revision } = page;
  /* The approval facts must agree with the field column: when no channel
     is connected the row says so, never a placeholder like "your channel"
     (ui-walk item 9: the card read "Channel → your channel" while the
     dropdown said "No channel connected"). */
  const connected = page.channel?.connected === true;
  const duration = revision.duration_ms !== null ? formatTimecode(revision.duration_ms) : null;
  const scheduled = privacy === 'private' && publishAt !== null;
  return (
    <div className="publish__approval-target" data-testid="publish-approval-target">
      {/* biome-ignore lint/a11y/useMediaCaption: captions are burned into
          the render; the contract forbids a second caption layer. */}
      <video
        src={revision.video_url}
        poster={revision.poster_url ?? undefined}
        controls
        preload="metadata"
        aria-label={`The video you are approving: ${revisionHeading(videoTitle, revision.number)}`}
        data-testid="publish-approval-video"
      />
      <dl className="publish__approval-facts">
        <div>
          <dt>Title on YouTube</dt>
          <dd data-testid="publish-approval-title">{page.fields.title}</dd>
        </div>
        <div>
          <dt>Version</dt>
          <dd>{revisionHeading(videoTitle, revision.number)}</dd>
        </div>
        <div>
          <dt>Length</dt>
          <dd>{duration ?? '—'}</dd>
        </div>
        <div>
          <dt>Channel</dt>
          <dd data-testid="publish-approval-channel">
            {connected && page.channel !== null ? page.channel.title : 'No channel connected'}
          </dd>
        </div>
        <div>
          <dt>Visibility</dt>
          <dd>
            {PRIVACY_LABELS[privacy]}
            {scheduled && publishAt !== null
              ? ` · ${formatDateTime(publishAt)} (${timeZoneLabel(publishAt)})`
              : ''}
          </dd>
        </div>
      </dl>
    </div>
  );
}

export function ApprovalCard({
  page,
  videoTitle,
  privacy,
  publishAt,
  saveStatus,
  canApprove,
  approvePending,
  confirmingPublic,
  approvalCleared,
  problems,
  onApprove,
  onCancelConfirm,
  onConfirmPublic,
  onRetrySave,
  onResume,
  resumePending,
}: ApprovalCardProps) {
  const channelTitle = page.channel?.title ?? 'your channel';
  const connected = page.channel?.connected === true;
  const approved = page.approval?.current;
  const scheduled = privacy === 'private' && publishAt !== null;

  const approvalSentence = `You're approving this exact render and these fields, for ${channelTitle}, as ${PRIVACY_LABELS[privacy]}.${
    scheduled && publishAt !== null
      ? ` Scheduled for ${formatDateTime(publishAt)} (${timeZoneLabel(publishAt)}).`
      : ''
  }`;

  const saveLine: Record<SaveStatus, string> = {
    idle: '',
    saving: 'Saving…',
    saved: 'Saved',
    error:
      'Saving failed — your text is kept here but was not saved. Press Try again, or make one more edit: it saves again after the next pause.',
    unsaved: 'Unsaved changes. Approve stays disabled until the save lands.',
  };

  // The approved note must say what is true for the operation's state.
  const approvedNote = (() => {
    const when = `Approved ${formatDateTime(page.approval?.approved_at ?? null)}.`;
    const operation = page.operation;
    if (operation === null) {
      return `${when} The upload has not started yet.`;
    }
    if (operation.will_retry && operation.retry_at !== null) {
      return `${when} The upload hit a failure and the server is trying again on its own; nothing is needed from you.`;
    }
    if (operation.state === 'complete' || operation.youtube_url !== null) {
      return `${when} The upload is complete — the video is on YouTube.`;
    }
    if (operation.state === 'failed') {
      return `${when} The upload failed and stopped. Check the reason below; resuming continues from the saved work.`;
    }
    if (operation.state === 'needs_attention') {
      return `${when} The upload stopped and needs you. Check the reason below before resuming. Parts of it may already be on YouTube.`;
    }
    return `${when} The upload is running below; nothing changes unless you change a field.`;
  })();

  // The working row stays on screen while the server says something about
  // it that matters — including the warning that the fields changed after
  // the upload had already started, which clears the approval above it.
  const operation = page.operation;
  const showOperation = operation !== null && (approved || operation.warning !== null);

  return (
    <aside className="publish__approval" data-testid="publish-approval">
      <SectionLabel>Approval</SectionLabel>

      {approved ? (
        <span className="publish__approval-text" data-testid="publish-approved-note">
          {approvedNote}
        </span>
      ) : !connected ? (
        <>
          <ApprovalTarget
            page={page}
            videoTitle={videoTitle}
            privacy={privacy}
            publishAt={publishAt}
          />
          <span className="publish__approval-text" data-testid="publish-not-connected">
            No YouTube channel is connected, so nothing can be uploaded. Connect a channel in
            Settings → YouTube channel, or download the files and upload them yourself.
          </span>
          <Button variant="primary" size="lg" href={exportHref(page)} download>
            Download MP4 + SRT
          </Button>
        </>
      ) : (
        <>
          <ApprovalTarget
            page={page}
            videoTitle={videoTitle}
            privacy={privacy}
            publishAt={publishAt}
          />
          <span className="publish__approval-text">{approvalSentence}</span>
          <span className="publish__approval-note">
            Changing the video or any field above clears the approval. The director can't publish on
            its own.
          </span>
          {approvalCleared ? (
            <span
              className="publish__approval-cleared"
              role="status"
              data-testid="publish-approval-cleared"
            >
              You changed the fields, so the approval was cleared. Approve again when it looks
              right.
            </span>
          ) : null}
          {problems.length > 0 ? (
            <ul className="publish__problems" data-testid="publish-problems">
              {problems.map((problem) => (
                <li key={problem}>{problem}</li>
              ))}
            </ul>
          ) : null}
          {saveLine[saveStatus] !== '' ? (
            <span className="publish__save-row-status">
              <span
                className="publish__save-status"
                data-testid="publish-save-status"
                data-status={saveStatus}
              >
                {saveLine[saveStatus]}
              </span>
              {saveStatus === 'error' ? (
                <Button
                  variant="secondary"
                  size="md"
                  onClick={onRetrySave}
                  data-testid="publish-save-retry"
                >
                  Try again
                </Button>
              ) : null}
            </span>
          ) : null}
          {confirmingPublic ? (
            <div className="publish__confirm" data-testid="publish-public-confirm">
              <span>
                This video will be public. Anyone will be able to find and watch it. Make it public
                anyway?
              </span>
              <div className="publish__confirm-actions">
                <Button
                  variant="primary"
                  size="lg"
                  onClick={onConfirmPublic}
                  disabled={approvePending}
                >
                  {approvePending ? 'Approving…' : 'Yes, make it public'}
                </Button>
                <Button
                  variant="quiet"
                  size="md"
                  onClick={onCancelConfirm}
                  disabled={approvePending}
                >
                  Cancel
                </Button>
              </div>
            </div>
          ) : (
            <Button
              variant="primary"
              size="lg"
              className="publish__approve"
              onClick={onApprove}
              disabled={!canApprove || approvePending}
              data-testid="publish-approve"
            >
              {approvePending ? 'Approving…' : 'Approve and upload'}
            </Button>
          )}
          <a className="publish__download-link" href={exportHref(page)} download>
            Download MP4 + SRT instead
          </a>
        </>
      )}
      {showOperation && operation !== null ? (
        <OperationRow operation={operation} onResume={onResume} resumePending={resumePending} />
      ) : null}
    </aside>
  );
}

function exportHref(page: PublishPage): string {
  return `/api/revisions/${page.revision.id}/export`;
}
