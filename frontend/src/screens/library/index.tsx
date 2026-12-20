/**
 * Library screen (handoff 07, canvas R2-library.dc.html).
 *
 * Search over projects, research notes, voice-note transcripts and scripts
 * with a 250 ms debounce and cancelled old requests (queries.ts), filter
 * chips, project cards, and text hits with the match highlighted safely
 * (Highlight.tsx — never HTML from the server). A script hit opens Review at
 * the match time with ?t=ms; other hits open the project.
 *
 * States: loading, endpoint-down, request error, first-run empty and empty
 * search results, each with plain short text.
 */

import { type ReactNode, useEffect, useState } from 'react';
import { ApiError } from '../../api/client';
import { Chip, Icon, Poster, SectionLabel } from '../../ui';
import { Highlight } from './Highlight';
import { useLibrary } from './queries';
import {
  type LibraryFilter,
  libraryFilterChips,
  libraryHitExcerpt,
  libraryHitHref,
  libraryHitMeta,
} from './types';
import './library.css';

const SEARCH_DEBOUNCE_MS = 250;

/** Marks the active screen so this stylesheet can adapt the shell panel. */
function useBodyScreen(name: string): void {
  useEffect(() => {
    document.body.dataset.screen = name;
    return () => {
      delete document.body.dataset.screen;
    };
  }, [name]);
}

/** Endpoint-down covers network failures and server errors (handoff States). */
function isEndpointDown(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.code === 'network_error' || error.status === 0 || error.status >= 500)
  );
}

function StateBlock({ testid, children }: { testid: string; children: ReactNode }) {
  return (
    <div className="library" data-testid={testid}>
      {children}
    </div>
  );
}

export default function LibraryScreen() {
  useBodyScreen('library');
  const [input, setInput] = useState('');
  const [debounced, setDebounced] = useState('');
  const [filter, setFilter] = useState<LibraryFilter>('all');

  // 250 ms debounce; the query itself cancels the previous request.
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(input), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [input]);

  const library = useLibrary(debounced, filter);

  if (library.isPending) {
    return (
      <StateBlock testid="library-loading">
        <h1>Library</h1>
        <p className="muted">Loading…</p>
      </StateBlock>
    );
  }

  if (library.isError) {
    const down = isEndpointDown(library.error);
    return (
      <StateBlock testid={down ? 'library-down' : 'library-error'}>
        <h1>Library</h1>
        <p className="muted library__state-text">
          {down
            ? "Can't reach the studio server. Your projects are safe; this page loads again when the server is back."
            : 'The search failed. Try again.'}
        </p>
        <button
          type="button"
          className="btn btn--md btn--secondary"
          onClick={() => void library.refetch()}
        >
          Retry
        </button>
      </StateBlock>
    );
  }

  const { projects, hits, playlists } = library.data;
  const searched = debounced !== '' || filter !== 'all';
  const nothing = projects.length === 0 && hits.length === 0;
  const projectPosters = new Map(projects.map((project) => [project.id, project.poster_url]));

  return (
    <div className="library" data-testid="library">
      <div className="library__title-row">
        <h1>Library</h1>
        <label className="library__search">
          <input
            aria-label="Search projects, research and transcripts"
            data-testid="library-search"
            value={input}
            placeholder="Search projects, notes, scripts"
            onChange={(event) => setInput(event.target.value)}
          />
        </label>
      </div>
      <fieldset className="library__filters" aria-label="Filter">
        {libraryFilterChips(playlists).map((item) => (
          <Chip
            key={item.id}
            className={filter === item.id ? 'chip--selected' : undefined}
            aria-pressed={filter === item.id}
            onClick={() => setFilter(item.id)}
          >
            {item.label}
          </Chip>
        ))}
      </fieldset>

      {nothing ? (
        <p className="muted" data-testid={searched ? 'library-no-matches' : 'library-empty'}>
          {searched
            ? `No matches${debounced === '' ? '' : ` for “${debounced}”`}. Try fewer words.`
            : 'Nothing here yet. Projects, research and finished videos appear here.'}
        </p>
      ) : (
        <div className="library__content">
          {projects.length > 0 ? (
            <div className="library__grid" data-testid="library-projects">
              {projects.map((project) => (
                <a
                  key={project.id}
                  className="library__card"
                  href={project.action_href}
                  data-testid="library-card"
                  {...(project.action_external === true
                    ? { target: '_blank', rel: 'noreferrer' }
                    : {})}
                >
                  <span className="library__card-thumb">
                    <Poster src={project.poster_url} alt="" />
                  </span>
                  <span className="library__card-body">
                    <span className="library__card-title">{project.title}</span>
                    <span className="library__card-meta">{project.meta}</span>
                    <span
                      className={
                        project.action_external === true
                          ? 'library__card-action library__card-action--external'
                          : 'library__card-action'
                      }
                    >
                      {project.action_label}
                    </span>
                  </span>
                  <Icon name="chevron-right" size={18} className="library__row-chevron" />
                </a>
              ))}
            </div>
          ) : null}
          {hits.length > 0 ? (
            <div className="library__hits" data-testid="library-hits">
              <SectionLabel>In research, notes and scripts · {hits.length}</SectionLabel>
              {hits.map((hit, index) => {
                return (
                  <a
                    key={`${hit.kind}-${hit.project_id}-${String(index)}`}
                    className="library__hit"
                    href={libraryHitHref(hit)}
                    data-testid="library-hit"
                  >
                    <span className="library__hit-thumb" aria-hidden="true">
                      <Poster src={projectPosters.get(hit.project_id)} alt="" />
                    </span>
                    <span className="library__hit-body">
                      <span className="library__hit-meta">{libraryHitMeta(hit)}</span>
                      <span className="library__hit-text">
                        <Highlight hit={libraryHitExcerpt(hit)} />
                      </span>
                    </span>
                    <Icon name="chevron-right" size={18} className="library__row-chevron" />
                  </a>
                );
              })}
            </div>
          ) : null}
        </div>
      )}
    </div>
  );
}
