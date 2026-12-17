/**
 * The research page sections, in reading order (docs/contracts/app.md
 * "Research page"): what you asked, the picture with its example, where the
 * picture stops being true, what the viewer should predict, the treatment
 * ideas, the open points, the assumptions, what each task found, the claims
 * and the sources (last). An opened claim shows every quote it carries, each
 * with its own source link; an assumed claim with a support note says why in
 * one quiet line. Missing parts are simply not rendered — nothing is
 * invented. Only real open questions belong under "STILL OPEN"; the
 * "for now" assumptions live under "WHAT I ASSUME FOR NOW".
 */

import { useState } from 'react';
import { SectionLabel, Tag } from '../../ui';
import { firstFindingSentence } from './findingText';
import { Markdown } from './Markdown';
import { MoreLikeThis } from './MoreLikeThis';
import type {
  ResearchClaim,
  ResearchMentalObject,
  ResearchOpenPoint,
  ResearchSource,
  ResearchTask,
  ResearchTreatment,
} from './types';

export function AskSection({
  note,
  answer,
}: {
  note: { text: string; at: string | null } | null;
  answer: string | null;
}) {
  const [open, setOpen] = useState(false);
  if (note === null && answer === null) return null;
  /* The owner's whole note, folded after about five lines so the page stays
     a glance while the full transcript stays one click away. */
  const longNote = note !== null && note.text.length > 240;
  const clamped = longNote && !open;
  return (
    <section className="research__section" data-testid="research-ask">
      <SectionLabel>WHAT YOU ASKED</SectionLabel>
      {note !== null ? (
        <div className="research__note-wrap">
          <blockquote
            className={`research__note${clamped ? ' research__note--clamped' : ''}`}
            data-testid="research-note"
          >
            “{note.text}”
          </blockquote>
          {longNote ? (
            <button
              type="button"
              className="research__fold-toggle"
              aria-expanded={open}
              data-testid="note-toggle"
              onClick={() => setOpen(!open)}
            >
              {open ? 'Show less' : 'Show all'}
            </button>
          ) : null}
        </div>
      ) : null}
      {answer !== null ? <p className="research__answer">{answer}</p> : null}
    </section>
  );
}

export function PictureSection({ mental }: { mental: ResearchMentalObject }) {
  return (
    <section className="research__section" data-testid="research-picture">
      <SectionLabel>THE PICTURE</SectionLabel>
      <p className="research__lead">{mental.summary}</p>
      <p>{mental.picture}</p>
      {mental.maps_to.length > 0 ? (
        <div className="research__example">
          <SectionLabel>WHAT STANDS FOR WHAT</SectionLabel>
          <ul className="research__example-list">
            {mental.maps_to.map((entry) => (
              <li key={entry}>{entry}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}

export function ListSection({
  label,
  testId,
  items,
}: {
  label: string;
  testId: string;
  items: string[];
}) {
  if (items.length === 0) return null;
  return (
    <section className="research__section" data-testid={testId}>
      <SectionLabel>{label}</SectionLabel>
      <ul className="research__list">
        {items.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
    </section>
  );
}

/** Plain-words result for one task line. */
export function taskResultWord(result: ResearchTask['result']): string {
  switch (result) {
    case 'done':
      return 'found';
    case 'partial':
      return 'partial';
    case 'failed':
      return 'failed';
    case 'cancelled':
      return 'cancelled';
    case 'running':
      return 'running';
    case 'queued':
      return 'queued';
  }
}

/** One task row: the first real sentence at a glance, the whole finding on
 * "Show all", and for a failed or partial task one sentence on what is
 * missing. */
function TaskRow({ task }: { task: ResearchTask }) {
  const [open, setOpen] = useState(false);
  const summary = task.summary !== null && task.summary.trim() !== '' ? task.summary : null;
  const preview = summary !== null ? firstFindingSentence(summary) : null;
  const stopped =
    task.result === 'partial' || task.result === 'failed' || task.result === 'cancelled';
  return (
    <article className="research__task" data-testid="research-task">
      <div className="research__task-head">
        <span className="research__task-title">{task.title}</span>
        <span className={`research__task-result research__task-result--${task.result}`}>
          {taskResultWord(task.result)}
        </span>
      </div>
      {preview !== null ? (
        <p className="research__task-found" data-testid="task-preview">
          {preview}
        </p>
      ) : null}
      {stopped && task.reason !== null && preview !== null ? (
        <p className="research__task-missing" data-testid="task-reason">
          {task.reason}
        </p>
      ) : null}
      {preview === null && task.reason !== null ? (
        <p className="research__task-found muted" data-testid="task-reason">
          {task.reason}
        </p>
      ) : null}
      {preview === null && task.reason === null && task.goal !== '' ? (
        <p className="research__task-found muted">{task.goal}</p>
      ) : null}
      {summary !== null ? (
        <button
          type="button"
          className="research__fold-toggle"
          aria-expanded={open}
          data-testid="task-show-all"
          onClick={() => setOpen(!open)}
        >
          {open ? 'Show less' : 'Show all'}
        </button>
      ) : null}
      {open && summary !== null ? (
        <div className="research__markdown" data-testid="task-full">
          <Markdown text={summary} />
        </div>
      ) : null}
    </article>
  );
}

export function TasksSection({ tasks }: { tasks: ResearchTask[] }) {
  if (tasks.length === 0) return null;
  return (
    <section className="research__section" data-testid="research-tasks">
      <SectionLabel>WHAT EACH TASK FOUND</SectionLabel>
      <div className="research__tasks">
        {tasks.map((task) => (
          <TaskRow key={task.id} task={task} />
        ))}
      </div>
    </section>
  );
}

export function TreatmentsSection({
  treatments,
  producingTitles,
}: {
  treatments: ResearchTreatment[];
  producingTitles: Set<string>;
}) {
  return (
    <section className="research__section" data-testid="research-treatments">
      <SectionLabel>IDEAS FOR THE VIDEO</SectionLabel>
      <div className="research__treatments">
        {treatments.map((treatment) => (
          <article key={treatment.title} className="research__treatment" data-testid="treatment">
            <div className="research__treatment-head">
              <h3>{treatment.title}</h3>
              {producingTitles.has(treatment.title) ? (
                <span className="research__being-made" data-testid="being-made">
                  being made
                </span>
              ) : null}
            </div>
            <p className="research__treatment-field">
              <span className="research__field-label">What moves and why</span>
              {treatment.what_moves_and_why}
            </p>
            <p className="research__treatment-field">
              <span className="research__field-label">Where it breaks</span>
              {treatment.where_it_breaks}
            </p>
            <MoreLikeThis treatment={treatment} />
          </article>
        ))}
      </div>
    </section>
  );
}

/** Only real open questions wait here: a prompt with choices to answer. The
 * "for now" assumption of each point lives under "WHAT I ASSUME FOR NOW". */
export function OpenPointsSection({ points }: { points: ResearchOpenPoint[] }) {
  if (points.length === 0) return null;
  return (
    <section className="research__section" data-testid="research-open-points">
      <SectionLabel>STILL OPEN</SectionLabel>
      {points.map((point, index) => (
        <div key={point.prompt ?? index} className="research__open-point">
          <p>{point.prompt}</p>
          {point.choices.length > 0 ? (
            <p className="muted">
              Choices: {point.choices.map((choice) => choice.label).join(' · ')}
            </p>
          ) : null}
        </div>
      ))}
    </section>
  );
}

/** The assumptions standing in for answers, under a heading that says so. */
export function AssumptionsSection({ assumptions }: { assumptions: string[] }) {
  if (assumptions.length === 0) return null;
  return (
    <section className="research__section" data-testid="research-assumptions">
      <SectionLabel>WHAT I ASSUME FOR NOW</SectionLabel>
      <ul className="research__list">
        {assumptions.map((assumption) => (
          <li key={assumption}>{assumption}</li>
        ))}
      </ul>
    </section>
  );
}

function ClaimMark({ status }: { status: ResearchClaim['status'] }) {
  if (status === 'sourced') return <Tag kind="source">sourced</Tag>;
  if (status === 'assumed') return <Tag kind="assumed">assumed</Tag>;
  return (
    <span className={`research__mark research__mark--${status}`}>
      {status === 'derived' ? 'worked out' : status}
    </span>
  );
}

/** The stored support reasons in reader words; any other note is shown as it
 * is (docs/contracts/app.md, "Research page"). */
export function supportNoteWords(note: string): string {
  const stored = note.trim().toLowerCase();
  if (stored === 'the cited passage does not show a useful part of this claim') {
    return 'No source found that shows this.';
  }
  if (stored === 'nobody could check whether the quote shows this claim') {
    return 'Not checked: the check did not finish.';
  }
  return note;
}

interface ClaimQuoteView {
  quote: string;
  url: string | null;
  title: string | null;
  locator: string | null;
  unverified: boolean;
}

/** Every quote a claim carries, in order: its own quote first, then each
 * evidence quote from the ledger. Each keeps its own source for the link, so
 * a comparison shows the proof of both sides. */
function claimQuotes(claim: ResearchClaim): ClaimQuoteView[] {
  const quotes: ClaimQuoteView[] = [];
  if (claim.quote !== null) {
    quotes.push({
      quote: claim.quote,
      url: claim.source !== null ? claim.source.url : null,
      title: claim.source !== null ? claim.source.title : null,
      locator: claim.locator,
      unverified: !claim.quote_verified,
    });
  }
  for (const item of claim.evidence ?? []) {
    quotes.push({
      quote: item.quote,
      url: item.url,
      title: item.source_title,
      locator: null,
      unverified: false,
    });
  }
  return quotes;
}

export function ClaimsSection({ claims }: { claims: ResearchClaim[] }) {
  const [openIds, setOpenIds] = useState<Set<string>>(new Set());
  if (claims.length === 0) return null;
  const toggle = (id: string): void => {
    setOpenIds((previous) => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };
  return (
    <section className="research__section" data-testid="research-claims">
      <SectionLabel>THE CLAIMS</SectionLabel>
      <ul className="research__claims">
        {claims.map((claim) => {
          const open = openIds.has(claim.id);
          const quotes = claimQuotes(claim);
          return (
            <li
              key={claim.id}
              className={
                claim.status === 'assumed'
                  ? 'research__claim research__claim--assumed'
                  : 'research__claim'
              }
              data-testid="claim"
            >
              <button
                type="button"
                className="research__claim-row"
                aria-expanded={open}
                onClick={() => toggle(claim.id)}
              >
                <span className="research__claim-text">{claim.text}</span>
                <ClaimMark status={claim.status} />
              </button>
              {claim.support_note ? (
                <p className="muted research__support-note" data-testid="claim-support-note">
                  {supportNoteWords(claim.support_note)}
                </p>
              ) : null}
              {open ? (
                <div className="research__claim-detail">
                  {quotes.length > 0 ? (
                    quotes.map((entry) => (
                      <div
                        key={entry.quote}
                        className="research__claim-quote"
                        data-testid="claim-quote"
                      >
                        <blockquote className="research__quote">“{entry.quote}”</blockquote>
                        {entry.url !== null ? (
                          <p className="research__claim-source">
                            <a href={entry.url} target="_blank" rel="noreferrer">
                              {entry.title ?? entry.url}
                            </a>
                            {entry.locator !== null ? (
                              <span className="muted mono"> · {entry.locator}</span>
                            ) : null}
                          </p>
                        ) : entry.title !== null || entry.locator !== null ? (
                          <p className="research__claim-source">
                            {entry.title !== null ? (
                              <span className="muted">{entry.title}</span>
                            ) : null}
                            {entry.locator !== null ? (
                              <span className="muted mono"> · {entry.locator}</span>
                            ) : null}
                          </p>
                        ) : null}
                        {entry.unverified ? (
                          <p className="muted research__unverified">
                            quote not verified against the source
                          </p>
                        ) : null}
                      </div>
                    ))
                  ) : (
                    <p className="muted">No quote on record.</p>
                  )}
                  {quotes.length === 0 && claim.source !== null ? (
                    <p className="research__claim-source">
                      <a href={claim.source.url} target="_blank" rel="noreferrer">
                        {claim.source.title}
                      </a>
                      {claim.locator !== null ? (
                        <span className="muted mono"> · {claim.locator}</span>
                      ) : null}
                    </p>
                  ) : null}
                  {quotes.length === 0 && claim.source === null && claim.locator !== null ? (
                    <p className="muted mono research__locator">{claim.locator}</p>
                  ) : null}
                  {claim.calculation !== null ? (
                    <p className="research__calculation mono">
                      {claim.calculation.expression} = {claim.calculation.result}
                      {claim.calculation.unit !== null ? ` ${claim.calculation.unit}` : ''}
                    </p>
                  ) : null}
                </div>
              ) : null}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

export function SourcesSection({ sources }: { sources: ResearchSource[] }) {
  if (sources.length === 0) return null;
  return (
    <section className="research__section" data-testid="research-sources">
      <SectionLabel>SOURCES</SectionLabel>
      <ul className="research__sources">
        {sources.map((source) => (
          <li key={source.id}>
            <a href={source.url} target="_blank" rel="noreferrer" data-testid="source-link">
              {source.title}
            </a>
          </li>
        ))}
      </ul>
    </section>
  );
}
