/**
 * Publishing screen (task: list of uploads and drafts with state and link).
 *
 * GET /api/publishing, newest activity first. Each row shows the poster,
 * title, a plain state word, the YouTube link once the video is out, and
 * when it happened. Drafts link back to the publish screen for that
 * revision. `publish.updated` events keep the list moving.
 *
 * States: loading, endpoint-down, request error, empty.
 */

import { type ReactNode, useEffect } from 'react';
import { Link } from 'react-router';
import { ApiError } from '../../api/client';
import { useIsPhone } from '../../shell/Header';
import { formatAgo } from '../publish/format';
import { usePublishing, usePublishingEvents } from './queries';
import { isFinishedState, type PublishingItem, publishingStateWord } from './types';
import './publishing.css';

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
  return (
    error instanceof ApiError &&
    (error.code === 'network_error' || error.status === 0 || error.status >= 500)
  );
}

function StateBlock({ testid, children }: { testid: string; children: ReactNode }) {
  return (
    <div className="publishing" data-testid={testid}>
      {children}
    </div>
  );
}

function Row({ item }: { item: PublishingItem }) {
  const finished = isFinishedState(item.state);
  const href = `/projects/${item.project_id}/publish?revision=${item.revision_id}`;
  return (
    <li className="publishing__row" data-testid="publishing-row" data-state={item.state}>
      <div className="publishing__thumb">
        {item.poster_url !== null ? (
          <img src={item.poster_url} alt="" loading="lazy" />
        ) : (
          <span className="publishing__thumb-empty" aria-hidden="true" />
        )}
      </div>
      <div className="publishing__row-text">
        <span className="publishing__row-title">{item.title}</span>
        <span className="publishing__row-meta">
          {publishingStateWord(item.state)} · {formatAgo(item.at)}
        </span>
      </div>
      <div className="publishing__row-actions">
        {item.youtube_url !== null ? (
          <a
            className="publishing__link"
            href={item.youtube_url}
            target="_blank"
            rel="noreferrer"
            data-testid="publishing-youtube-link"
          >
            Watch on YouTube
          </a>
        ) : (
          <Link className="publishing__link" to={href} data-testid="publishing-open-link">
            {finished ? 'Open' : 'Continue in studio'}
          </Link>
        )}
      </div>
    </li>
  );
}

export default function PublishingScreen() {
  useBodyScreen('publishing');
  const isPhone = useIsPhone();
  usePublishingEvents();
  const publishing = usePublishing();

  if (publishing.isPending) {
    return (
      <StateBlock testid="publishing-loading">
        {!isPhone ? <h1>Publishing</h1> : null}
        <p className="muted">Loading…</p>
      </StateBlock>
    );
  }

  if (publishing.isError) {
    const down = isEndpointDown(publishing.error);
    return (
      <StateBlock testid={down ? 'publishing-down' : 'publishing-error'}>
        {!isPhone ? <h1>Publishing</h1> : null}
        <p className="muted publishing__state-text">
          {down
            ? "Can't reach the studio server. Nothing is lost; this page loads again when the server is back."
            : "The publishing list can't be loaded right now."}
        </p>
        <div>
          <button
            type="button"
            className="btn btn--md btn--secondary"
            onClick={() => void publishing.refetch()}
          >
            Try again
          </button>
        </div>
      </StateBlock>
    );
  }

  const items = publishing.data.items;

  return (
    <div className="publishing" data-testid="publishing">
      <div className="publishing__head">
        {!isPhone ? <h1>Publishing</h1> : null}
        <span className="publishing__meta">
          {items.length === 0
            ? 'nothing is uploading or published yet'
            : `${String(items.length)} upload${items.length === 1 ? '' : 's'} and draft${items.length === 1 ? '' : 's'}`}
        </span>
      </div>
      {items.length === 0 ? (
        <p className="muted publishing__state-text" data-testid="publishing-empty">
          Nothing is uploading or published yet. Approve a video on its publish page to start.
        </p>
      ) : (
        <ul className="publishing__list" data-testid="publishing-list">
          {items.map((item) => (
            <Row key={`${item.revision_id}-${item.state}`} item={item} />
          ))}
        </ul>
      )}
    </div>
  );
}
