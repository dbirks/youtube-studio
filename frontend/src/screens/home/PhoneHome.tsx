/**
 * Phone home (handoff 10, canvas R2-phone-home.dc.html): ready card with a
 * poster and a Watch link, a compact question summary, a compact director
 * idea and the director's last message — all fitting 844 px — with the 80 px
 * mic fixed near the bottom so it is always fully visible; tapping it opens
 * /capture. The compact cards open the full card (with its buttons) in a
 * sheet. No side menu on the phone.
 */

import { useState } from 'react';
import { useNavigate } from 'react-router';
import type { Card, HomeResponse, RevisionSummary } from '../../api/types';
import { CardView, fallbackText, validateCard } from '../../cards';
import { MicButton, SectionLabel, Sheet } from '../../ui';
import { posterRevisionFor, ReadyPoster } from './ReadyPoster';

export interface PhoneHomeProps {
  data: HomeResponse;
}

/** The revision whose poster represents the ready project: suggested, else latest ready. */
function posterRevisionOf(ready: HomeResponse['ready']): RevisionSummary | null {
  if (ready === null) return null;
  const suggested = ready.project.suggested_revision_id;
  let primary: RevisionSummary | null = null;
  if (suggested !== null) {
    for (const candidate of ready.candidates) {
      const revision = candidate.revisions.find((item) => item.id === suggested);
      if (revision !== undefined) {
        primary = revision;
        break;
      }
    }
  }
  if (primary === null) {
    let best: { readyAt: string; revision: RevisionSummary } | null = null;
    for (const candidate of ready.candidates) {
      const id = candidate.latest_ready_revision_id;
      if (id === null) continue;
      const revision = candidate.revisions.find((item) => item.id === id);
      if (revision === undefined) continue;
      const readyAt = revision.ready_at ?? '';
      if (best === null || readyAt > best.readyAt) best = { readyAt, revision };
    }
    primary = best?.revision ?? null;
  }
  /* Walk-fixes1: the suggested revision can be missing its poster while the
     project's other videos have one; the thumbnail then shows the first
     ready revision that serves a poster instead of an empty box. */
  return posterRevisionFor(primary, ready.candidates);
}

/** One-line summaries for the compact cards; the full card lives in the sheet. */
function questionOneLine(card: Card): string {
  const validated = validateCard(card);
  if (validated?.kind !== 'question') return fallbackText(card);
  const { prompt, project } = validated.payload;
  return project === null || project === '' ? prompt : `${project}: ${prompt}`;
}

function ideaOneLine(card: Card): string {
  const validated = validateCard(card);
  if (validated?.kind !== 'idea') return fallbackText(card);
  const { title, summary } = validated.payload;
  if (title !== null && title !== '' && title !== 'Idea from the director') return title;
  return summary;
}

interface PhoneMicProps {
  onTalk: () => void;
}

/** The main phone action: 80x80, centred, fixed near the bottom (visual review 1). */
function PhoneMic({ onTalk }: PhoneMicProps) {
  return (
    <div className="phone-home__mic" data-testid="phone-mic">
      <MicButton size={80} aria-label="New voice note" onClick={onTalk} />
      <span className="phone-home__mic-label muted">Tap to talk</span>
    </div>
  );
}

export interface PhoneSummaryCardProps {
  testId: string;
  eyebrow: string;
  eyebrowClass: string;
  line: string;
  onOpen: () => void;
}

/** Compact summary card: eyebrow + one line; tapping opens the full card. */
export function PhoneSummaryCard({
  testId,
  eyebrow,
  eyebrowClass,
  line,
  onOpen,
}: PhoneSummaryCardProps) {
  return (
    <button
      type="button"
      className="phone-card phone-card--tap"
      data-testid={testId}
      onClick={onOpen}
    >
      <span className={`phone-card__eyebrow ${eyebrowClass}`}>{eyebrow}</span>
      <span className="phone-card__line">{line}</span>
    </button>
  );
}

export function PhoneHome({ data }: PhoneHomeProps) {
  const navigate = useNavigate();
  const ready = data.ready;
  const [sheetCard, setSheetCard] = useState<Card | null>(null);
  const firstQuestion = data.questions[0];
  const firstIdea = data.ideas[0];
  const posterRevision = posterRevisionOf(ready);

  const lastDirectorMessage = [...data.messages]
    .reverse()
    .find((message) => message.role === 'director');
  const readyCount =
    ready?.candidates.filter((c) => c.latest_ready_revision_id !== null).length ?? 0;
  const suggestedTitle =
    ready?.candidates.find((c) =>
      c.revisions.some((r) => r.id === ready.project.suggested_revision_id),
    )?.title ?? null;

  const openTalk = (): void => {
    void navigate('/capture');
  };

  if (ready === null) {
    return (
      <div className="phone-home" data-testid="phone-home">
        <div className="phone-home__empty" data-testid="phone-home-empty">
          <p className="phone-home__empty-line">Tell the director what you want to understand</p>
          <p className="muted phone-home__empty-hint">
            Talk as long as you like. The director files it and starts working.
          </p>
        </div>
        <PhoneMic onTalk={openTalk} />
      </div>
    );
  }

  const questionValidated = firstQuestion !== undefined ? validateCard(firstQuestion) : null;
  const firstQuestionBlocking =
    questionValidated?.kind === 'question' && questionValidated.payload.blocking === true;

  return (
    <div className="phone-home" data-testid="phone-home">
      <button
        type="button"
        className="phone-ready"
        data-testid="phone-ready"
        onClick={() => navigate(`/projects/${ready.project.id}/review`)}
      >
        <span className="phone-ready__thumb" aria-hidden="true">
          <ReadyPoster revision={posterRevision} />
        </span>
        <span className="phone-ready__body">
          <SectionLabel>READY FOR YOU</SectionLabel>
          <span className="phone-ready__title">{ready.project.title}</span>
          <span className="phone-ready__line text-2">
            {/* The rest of the app counts videos, not candidates (walk-fixes1). */}
            {readyCount} {readyCount === 1 ? 'video' : 'videos'}
            {suggestedTitle !== null ? `. Start with ${suggestedTitle}.` : '.'}
          </span>
          <span className="phone-ready__watch">Watch ›</span>
        </span>
      </button>

      {data.questions.length > 0 && firstQuestion !== undefined ? (
        <PhoneSummaryCard
          testId="phone-questions"
          eyebrow={`${data.questions.length} ${
            data.questions.length === 1 ? 'question' : 'questions'
          } · ${firstQuestionBlocking ? 'blocking' : 'not blocking'}`}
          eyebrowClass="phone-card__eyebrow--needs"
          line={questionOneLine(firstQuestion)}
          onOpen={() => setSheetCard(firstQuestion)}
        />
      ) : null}

      {firstIdea !== undefined ? (
        <PhoneSummaryCard
          testId="phone-idea"
          eyebrow="Idea from the director"
          eyebrowClass="phone-card__eyebrow--info"
          line={ideaOneLine(firstIdea)}
          onOpen={() => setSheetCard(firstIdea)}
        />
      ) : null}

      {lastDirectorMessage !== undefined ? (
        <div className="phone-card" data-testid="phone-last-message">
          <SectionLabel>DIRECTOR · LAST MESSAGE</SectionLabel>
          <span className="text-2 phone-card__message">{lastDirectorMessage.text}</span>
        </div>
      ) : null}

      <button
        type="button"
        className="phone-whole-conversation"
        data-testid="phone-whole-conversation"
        onClick={() => navigate('/conversation')}
      >
        Whole conversation ›
      </button>

      <PhoneMic onTalk={openTalk} />

      <Sheet
        open={sheetCard !== null}
        onClose={() => setSheetCard(null)}
        title={sheetCard?.kind === 'idea' ? 'Idea from the director' : 'Question'}
      >
        {sheetCard !== null ? <CardView card={sheetCard} /> : null}
      </Sheet>
    </div>
  );
}
