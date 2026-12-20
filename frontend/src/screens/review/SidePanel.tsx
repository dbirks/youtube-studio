/**
 * Review side panel (handoff 02, canvas R2-review.dc.html aside): sticky
 * index chips Now · Model · Claims · Script · Director over one scroll.
 * Now follows the playhead; the panel never steals the user's scroll — it
 * only auto-follows while the user has been idle.
 */

import { type UIEvent, useEffect, useRef } from 'react';
import type {
  Card,
  Claim,
  ClaimSource,
  Message,
  Revision,
  Scene,
  ScriptLine,
} from '../../api/types';
import { CardView } from '../../cards';
import { formatTimecode } from '../home/format';
import { PANEL_SECTIONS, type PanelSection } from './useReview';

export interface SidePanelProps {
  revision: Revision;
  messages: Message[];
  cards: Card[];
  activeScene: Scene | null;
  activeLine: ScriptLine | null;
  timeMs: number;
  sceneIndex: number;
  sceneCount: number;
  panelSection: PanelSection;
  onSectionChange: (section: PanelSection) => void;
}

/**
 * The picture facts a scene row may show, or "" when the scene has none.
 *
 * The script writer's code fallback (backend `fallback_screen`) used to
 * write the same two sentences into every scene instead of that scene's
 * facts; the writer now leaves the fields empty, and rows written by the
 * old writer carry these strings. The panel hides the row rather than show
 * filler (review-truth item 2): a sentence that describes no scene is not
 * this scene's picture.
 */
const SCENE_FALLBACK_STRINGS: ReadonlySet<string> = new Set([
  'The one object on screen, changing across the scenes',
  'The detail the abstraction hides',
]);

export function sceneFactText(text: string): string {
  const trimmed = text.trim();
  if (trimmed === '' || SCENE_FALLBACK_STRINGS.has(trimmed)) return '';
  return trimmed;
}

export function PanelModelBody({ revision }: { revision: Revision }) {
  return (
    <>
      <div className="panel-block">
        <span className="section-label">THE OBJECT</span>
        <p className="panel-body">{revision.mental_object.summary}</p>
      </div>
      <div className="panel-block">
        <span className="section-label">WHERE IT STOPS MATCHING</span>
        <ul className="panel-list text-2">
          {revision.mental_object.breaks_at.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      </div>
    </>
  );
}

export function PanelClaimsBody({ claims }: { claims: Claim[] }) {
  return (
    <>
      <span className="section-label">CLAIMS · {claims.length}</span>
      {claims.length === 0 ? (
        <p className="panel-body muted">No claims recorded for this revision.</p>
      ) : (
        claims.map((claim) => <ClaimRow key={claim.id} claim={claim} />)
      )}
    </>
  );
}

export function PanelScriptBody({
  script,
  activeLineId,
}: {
  script: ScriptLine[];
  activeLineId: string | null;
}) {
  return (
    <>
      <span className="section-label">SCRIPT</span>
      {script.map((line) => (
        <div
          key={line.id}
          className={`panel-script-line${line.id === activeLineId ? ' panel-script-line--active' : ''}`}
        >
          <span className="panel-script-line__time mono">{formatTimecode(line.start_ms)}</span>
          {/* The written script is what the page shows; the spoken form
              (glossary rewrites like "En-gram's") is for the voice only. */}
          <span className="panel-script-line__text">{line.written || line.spoken}</span>
        </div>
      ))}
    </>
  );
}

export function PanelDirectorBody({ cards, messages }: { cards: Card[]; messages: Message[] }) {
  return (
    <>
      <span className="section-label">DIRECTOR</span>
      {cards.length === 0 && messages.length === 0 ? (
        <p className="panel-body muted">No director notes for this project yet.</p>
      ) : null}
      {cards.map((card) => (
        <CardView key={card.id} card={card} />
      ))}
      {messages.map((message) => (
        <div key={message.id} className="panel-conv">
          <span className="panel-conv__meta">{message.role === 'owner' ? 'You' : 'Director'}</span>
          <span className={message.role === 'owner' ? '' : 'text-2'}>{message.text}</span>
        </div>
      ))}
    </>
  );
}

const SITE_LABELS: Record<string, string> = {
  'huggingface.co': 'Hugging Face',
  'github.com': 'GitHub',
  'raw.githubusercontent.com': 'GitHub',
  'arxiv.org': 'arXiv',
  'docs.vllm.ai': 'vLLM',
  'vllm.ai': 'vLLM',
};

function truncateText(text: string, maxLen: number): string {
  const clean = text.trim().replace(/\s+/g, ' ');
  if (clean.length <= maxLen) return clean;
  const cut = clean.slice(0, maxLen - 1);
  const lastSpace = cut.lastIndexOf(' ');
  const boundary = lastSpace > Math.floor(maxLen * 0.55) ? cut.slice(0, lastSpace) : cut;
  return `${boundary.trimEnd()}…`;
}

function titleFromUrlPath(url: URL, host: string): string {
  const parts = url.pathname
    .split('/')
    .filter(Boolean)
    .map((part) => {
      try {
        return decodeURIComponent(part);
      } catch {
        return part;
      }
    });
  if (parts.length === 0) return '';
  if (host === 'huggingface.co' && parts.length >= 2) {
    const repo = parts[1];
    const last = parts[parts.length - 1];
    if (parts.length >= 5 && ['raw', 'blob', 'resolve', 'tree'].includes(parts[2] ?? '')) {
      return `${repo}/${last}`;
    }
    return parts.slice(0, 2).join('/');
  }
  if (host === 'raw.githubusercontent.com' && parts.length >= 4) {
    return `${parts[1]}/${parts[parts.length - 1]}`;
  }
  if (host === 'github.com' && parts.length >= 2) {
    const repo = parts[1];
    const last = parts[parts.length - 1];
    if (parts.length >= 5 && ['blob', 'tree', 'raw'].includes(parts[2] ?? '')) {
      return `${repo}/${last}`;
    }
    return `${parts[0]}/${repo}`;
  }
  if (host === 'arxiv.org' && parts.length >= 2) {
    return parts[parts.length - 1] ?? '';
  }
  return parts.slice(-2).join('/');
}

/** Short human link text (site name + concise title), never a raw URL. */
export function formatSourceLinkLabel(source: ClaimSource): string {
  let site = '';
  let urlObj: URL | null = null;
  let host = '';
  try {
    urlObj = new URL(source.url);
    host = urlObj.hostname.replace(/^www\./, '').toLowerCase();
    site = SITE_LABELS[host] ?? host;
  } catch {
    urlObj = null;
  }

  const rawTitle = source.title.trim();
  const titleIsUrl = /^https?:\/\//i.test(rawTitle);
  let shortTitle = '';
  if (!titleIsUrl && rawTitle !== '') {
    const cleaned =
      site === 'arXiv' ? rawTitle.replace(/^\[[0-9]{4}\.[0-9]{4,5}(?:v\d+)?\]\s*/i, '') : rawTitle;
    shortTitle = truncateText(cleaned, 46);
  } else if (urlObj !== null) {
    shortTitle = truncateText(titleFromUrlPath(urlObj, host), 46);
  }

  if (site === '') return shortTitle || 'Source';
  if (shortTitle === '') return site;
  if (shortTitle.toLowerCase().startsWith(site.toLowerCase())) return shortTitle;
  return `${site} · ${shortTitle}`;
}

function ClaimRow({ claim }: { claim: Claim }) {
  const tagKind = claim.status === 'sourced' || claim.status === 'measured' ? 'source' : 'assumed';
  const source = claim.source;
  const sourceLabel = source !== null ? formatSourceLinkLabel(source) : '';
  const sourceTooltip =
    source !== null
      ? source.title && !/^https?:\/\//i.test(source.title.trim())
        ? `${source.title} — ${source.url}`
        : source.url
      : '';
  return (
    <div className="panel-claim">
      <span className={`tag tag--${tagKind}`}>{claim.status}</span>
      <span className="panel-claim__text">
        {claim.text}
        {source !== null ? (
          <>
            {' '}
            <a
              className="panel-claim__source"
              href={source.url}
              title={sourceTooltip}
              target="_blank"
              rel="noreferrer"
            >
              {sourceLabel}
            </a>
          </>
        ) : null}
      </span>
    </div>
  );
}

export function SidePanel({
  revision,
  messages,
  cards,
  activeScene,
  activeLine,
  sceneIndex,
  sceneCount,
  panelSection,
  onSectionChange,
}: SidePanelProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const sectionRefs = useRef<Partial<Record<PanelSection, HTMLElement | null>>>({});
  const lastUserScrollAt = useRef(0);
  const programmaticScroll = useRef(false);

  const claimById = new Map(revision.claims.map((claim) => [claim.id, claim]));
  // A claim shared by several script lines of one scene is listed once
  // (visual review 8), in first-mention order.
  const sceneClaims: Claim[] = [];
  if (activeScene !== null) {
    const seen = new Set<string>();
    for (const line of revision.script) {
      if (line.scene_id !== activeScene.id) continue;
      for (const id of line.claim_ids) {
        if (seen.has(id)) continue;
        seen.add(id);
        const claim = claimById.get(id);
        if (claim !== undefined) sceneClaims.push(claim);
      }
    }
  }

  const scrollToSection = (section: PanelSection): void => {
    const container = scrollRef.current;
    const el = sectionRefs.current[section];
    if (container === null || el === null || el === undefined) return;
    programmaticScroll.current = true;
    // Scroll only the panel's internal container — never scrollIntoView, which
    // also scrolls window/document ancestors.
    container.scrollTop = Math.max(0, el.offsetTop - 18);
  };

  const handleChipClick = (section: PanelSection): void => {
    onSectionChange(section);
    scrollToSection(section);
  };

  const handleScroll = (_event: UIEvent<HTMLDivElement>): void => {
    if (programmaticScroll.current) {
      programmaticScroll.current = false;
      return;
    }
    lastUserScrollAt.current = Date.now();
  };

  /* Now follows the playhead, but only while the user is idle (8 s). */
  useEffect(() => {
    if (panelSection !== 'now' || activeScene === null) return;
    if (Date.now() - lastUserScrollAt.current < 8000) return;
    const container = scrollRef.current;
    if (container !== null && container.scrollTop > 0) {
      programmaticScroll.current = true;
      container.scrollTop = 0;
    }
  }, [activeScene, panelSection]);

  return (
    <div className="review-panel" data-testid="review-panel">
      <div className="review-panel__chips" role="tablist" aria-label="Panel sections">
        {PANEL_SECTIONS.map((section) => (
          <button
            key={section.id}
            type="button"
            role="tab"
            aria-selected={panelSection === section.id}
            className={`panel-chip${panelSection === section.id ? ' panel-chip--active' : ''}`}
            data-testid="panel-chip"
            data-section={section.id}
            onClick={() => handleChipClick(section.id)}
          >
            {section.label}
          </button>
        ))}
      </div>
      <div className="review-panel__scroll" ref={scrollRef} onScroll={handleScroll}>
        <section
          className="panel-section"
          data-testid="panel-now"
          ref={(el) => {
            sectionRefs.current.now = el;
          }}
        >
          <div className="panel-section__head">
            <span className="panel-section__title">
              Now{activeScene !== null ? ` · ${activeScene.title}` : ''}
            </span>
            {activeScene !== null ? (
              <span className="panel-section__meta mono">
                {sceneCount > 0 ? `scene ${sceneIndex + 1} of ${sceneCount} · ` : ''}
                {formatTimecode(activeScene.start_ms)}–{formatTimecode(activeScene.end_ms)}
              </span>
            ) : null}
          </div>
          <div className="panel-block">
            <span className="section-label">SAYING</span>
            <p className="panel-saying" data-testid="panel-saying">
              {activeLine !== null ? `“${(activeLine.written || activeLine.spoken).trim()}”` : '—'}
            </p>
          </div>
          {activeScene !== null ? (
            <>
              {sceneFactText(activeScene.showing) !== '' ? (
                <div className="panel-block">
                  <span className="section-label">SHOWING</span>
                  <p className="panel-body text-2" data-testid="panel-showing">
                    {sceneFactText(activeScene.showing)}
                  </p>
                </div>
              ) : null}
              {sceneFactText(activeScene.simplifies) !== '' ? (
                <div className="panel-block">
                  <span className="section-label">WHERE THE PICTURE SIMPLIFIES</span>
                  <p className="panel-body text-2">{sceneFactText(activeScene.simplifies)}</p>
                </div>
              ) : null}
            </>
          ) : null}
          {sceneClaims.length > 0 ? (
            <div className="panel-block">
              <span className="section-label">CLAIMS IN THIS SCENE</span>
              {sceneClaims.map((claim) => (
                <ClaimRow key={claim.id} claim={claim} />
              ))}
            </div>
          ) : null}
        </section>

        <div className="panel-divider" aria-hidden="true" />

        <section
          className="panel-section"
          data-testid="panel-model"
          ref={(el) => {
            sectionRefs.current.model = el;
          }}
        >
          <PanelModelBody revision={revision} />
        </section>

        <div className="panel-divider" aria-hidden="true" />

        <section
          className="panel-section"
          data-testid="panel-claims"
          ref={(el) => {
            sectionRefs.current.claims = el;
          }}
        >
          <PanelClaimsBody claims={revision.claims} />
        </section>

        <div className="panel-divider" aria-hidden="true" />

        <section
          className="panel-section"
          data-testid="panel-script"
          ref={(el) => {
            sectionRefs.current.script = el;
          }}
        >
          <PanelScriptBody script={revision.script} activeLineId={activeLine?.id ?? null} />
        </section>

        <div className="panel-divider" aria-hidden="true" />

        <section
          className="panel-section"
          data-testid="panel-director"
          ref={(el) => {
            sectionRefs.current.director = el;
          }}
        >
          <PanelDirectorBody cards={cards} messages={messages} />
        </section>
      </div>
    </div>
  );
}
