/**
 * Publish left column: the 270x480 preview and the checks list (canvas
 * R2-publish.dc.html). The design shows four summary rows — Render matches,
 * Captions verified, Claims, Synthetic content — so the raw check list is
 * grouped into those rows where the design groups it; checks no summary row
 * covers stay visible as their own rows (approval binds to the check list,
 * handoff 06: the owner sees the caption verification before approving).
 * Check dots use pass/warn/fail tokens; the render line shows a truncated
 * hash (never more than 12 characters) and the duration.
 */

import type { RevisionCheck } from '../../api/types';
import {
  CAPTION_CHECK_CODES,
  claimsSummary,
  formatTimecode,
  plainWordsSummary,
  revisionHeading,
  shortHash,
} from './format';
import type { PublishPage } from './types';

function CheckDot({ status }: { status: RevisionCheck['status'] }) {
  const glyph = status === 'pass' ? '✓' : status === 'warn' ? '!' : '✕';
  return (
    <span className={`publish__check-dot publish__check-dot--${status}`} aria-hidden="true">
      {glyph}
    </span>
  );
}

/** The worst status among the given checks ("pass" when none). */
function worstStatus(checks: RevisionCheck[]): RevisionCheck['status'] {
  let worst: RevisionCheck['status'] = 'pass';
  for (const check of checks) {
    if (check.status === 'fail') return 'fail';
    if (check.status === 'warn') worst = 'warn';
  }
  return worst;
}

interface SummaryCheck {
  code: string;
  status: RevisionCheck['status'];
  label: string;
  detail: string;
  /** The server's raw detail, shown behind "Details" when it differs. */
  rawDetail?: string;
}

/**
 * The design's summary rows, derived from the raw checks in list order:
 * caption codes group into one "Captions verified" row, while Claims and
 * Synthetic content keep their own checks. A check that belongs to no
 * summary group is rendered as its own row with the server's label: no
 * check may disappear from the approval view (handoff 06 names the caption
 * verification explicitly; the digest binds the whole check list).
 */
function summaryChecks(checks: RevisionCheck[]): SummaryCheck[] {
  const rows: SummaryCheck[] = [];
  let captionRowAdded = false;
  for (const check of checks) {
    if (CAPTION_CHECK_CODES.includes(check.code)) {
      if (captionRowAdded) continue;
      const captionChecks = checks.filter((item) => CAPTION_CHECK_CODES.includes(item.code));
      const status = worstStatus(captionChecks);
      const problem = captionChecks.find((item) => item.status !== 'pass');
      const detailSource =
        problem ?? captionChecks.find((item) => item.code === 'caption_text') ?? captionChecks[0];
      rows.push({
        code: 'captions',
        status,
        label: status === 'pass' ? 'Captions verified' : 'Captions need attention',
        detail: detailSource?.detail ?? '',
      });
      captionRowAdded = true;
      continue;
    }
    if (check.code === 'claims') {
      rows.push({
        code: 'claims',
        status: check.status,
        label: 'Claims',
        detail: claimsSummary(check.detail),
      });
      continue;
    }
    if (check.code === 'words') {
      // The raw token diff (expected 'grams,' (201), …) stays behind
      // Details; the card shows one plain sentence (ui-compare-publish2).
      rows.push({
        code: 'words',
        status: check.status,
        label: check.label,
        detail: plainWordsSummary(check.detail, check.status),
        rawDetail: check.detail,
      });
      continue;
    }
    if (check.code === 'disclosure') {
      rows.push({
        code: 'disclosure',
        status: check.status,
        label: 'Synthetic content',
        detail: check.detail,
      });
      continue;
    }
    // Not covered by a summary row: keep it visible, word for word.
    rows.push({
      code: check.code,
      status: check.status,
      label: check.label,
      detail: check.detail,
    });
  }
  return rows;
}

export function PreviewChecks({ page, videoTitle }: { page: PublishPage; videoTitle: string }) {
  const { revision, checks } = page;
  const duration = revision.duration_ms !== null ? formatTimecode(revision.duration_ms) : null;
  const heading = revisionHeading(videoTitle, revision.number);
  return (
    <div className="publish__preview-col" data-testid="publish-preview">
      <div className="publish__frame">
        {/* biome-ignore lint/a11y/useMediaCaption: captions are burned into
            the render; the contract forbids a second caption layer in the
            player (docs/contracts/app.md "Rules"). */}
        <video
          src={revision.video_url}
          poster={revision.poster_url ?? undefined}
          controls
          preload="metadata"
          aria-label={`Preview of ${heading}`}
        />
      </div>
      <span className="publish__preview-title" data-testid="publish-preview-title">
        {heading}
      </span>
      <div className="publish__checks">
        <div className="publish__check">
          <CheckDot status="pass" />
          <div className="publish__check-text">
            <span>Render matches rev {revision.number}</span>
            <span className="publish__check-detail">
              sha256 {shortHash(revision.render_sha256)}
              {duration !== null ? ` · ${duration}` : ''}
            </span>
          </div>
        </div>
        {summaryChecks(checks).map((check, index) => (
          <div className="publish__check" key={`${check.code}:${String(index)}`}>
            <CheckDot status={check.status} />
            <div className="publish__check-text" data-testid={`publish-check-${check.code}`}>
              <span>{check.label}</span>
              <span className="publish__check-detail">{check.detail}</span>
              {check.rawDetail !== undefined && check.rawDetail !== check.detail ? (
                <details className="publish__check-details" data-testid="publish-check-details">
                  <summary>Details</summary>
                  <span className="publish__check-raw">{check.rawDetail}</span>
                </details>
              ) : null}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
