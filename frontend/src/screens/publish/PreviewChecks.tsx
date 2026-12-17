/**
 * Publish left column: the 270x480 preview and the checks list (canvas
 * R2-publish.dc.html). Check dots use pass/warn/fail tokens; the render line
 * shows a truncated hash (never more than 12 characters) and the duration.
 */

import type { RevisionCheck } from '../../api/types';
import { formatTimecode, revisionHeading, shortHash } from './format';
import type { PublishPage } from './types';

function CheckDot({ status }: { status: RevisionCheck['status'] }) {
  const glyph = status === 'pass' ? '✓' : status === 'warn' ? '!' : '✕';
  return (
    <span className={`publish__check-dot publish__check-dot--${status}`} aria-hidden="true">
      {glyph}
    </span>
  );
}

export function PreviewChecks({ page }: { page: PublishPage }) {
  const { revision, checks } = page;
  const duration = revision.duration_ms !== null ? formatTimecode(revision.duration_ms) : null;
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
          aria-label={`Preview of ${revisionHeading(revision.title, revision.number)}`}
        />
      </div>
      <span className="publish__preview-title" data-testid="publish-preview-title">
        {revisionHeading(revision.title, revision.number)}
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
        {checks.map((check) => (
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
