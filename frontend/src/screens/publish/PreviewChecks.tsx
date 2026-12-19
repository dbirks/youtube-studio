/**
 * Publish left column: the 270x480 preview and the checks list (canvas
 * R2-publish.dc.html). The design shows four summary rows — Render matches,
 * Captions verified, Claims, Synthetic content — so the raw check list is
 * grouped into those rows instead of printing every check; the extra rows
 * pushed the column past the 900px fold (ui-screens-fit item 1). Check dots
 * use pass/warn/fail tokens; the render line shows a truncated hash (never
 * more than 12 characters) and the duration.
 */

import type { RevisionCheck } from '../../api/types';
import { CAPTION_CHECK_CODES, formatTimecode, revisionHeading, shortHash } from './format';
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
}

/**
 * The four summary rows of the design, derived from the raw checks:
 * caption codes group into "Captions verified", then Claims and Synthetic
 * content keep their own checks. A row is skipped when its checks are
 * absent (older renders never ran them).
 */
function summaryChecks(checks: RevisionCheck[]): SummaryCheck[] {
  const rows: SummaryCheck[] = [];
  const captionChecks = checks.filter((check) => CAPTION_CHECK_CODES.includes(check.code));
  if (captionChecks.length > 0) {
    const status = worstStatus(captionChecks);
    const problem = captionChecks.find((check) => check.status !== 'pass');
    const detailSource =
      problem ?? captionChecks.find((check) => check.code === 'caption_text') ?? captionChecks[0];
    rows.push({
      code: 'captions',
      status,
      label: status === 'pass' ? 'Captions verified' : 'Captions need attention',
      detail: detailSource?.detail ?? '',
    });
  }
  const claims = checks.find((check) => check.code === 'claims');
  if (claims !== undefined) {
    rows.push({ code: 'claims', status: claims.status, label: 'Claims', detail: claims.detail });
  }
  const disclosure = checks.find((check) => check.code === 'disclosure');
  if (disclosure !== undefined) {
    rows.push({
      code: 'disclosure',
      status: disclosure.status,
      label: 'Synthetic content',
      detail: disclosure.detail,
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
        {summaryChecks(checks).map((check) => (
          <div className="publish__check" key={check.code}>
            <CheckDot status={check.status} />
            <div className="publish__check-text">
              <span>{check.label}</span>
              <span className="publish__check-detail">{check.detail}</span>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
