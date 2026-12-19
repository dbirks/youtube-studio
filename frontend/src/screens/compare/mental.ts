/**
 * The one-line mental model per Compare candidate (handoff 03): the design
 * shows one concise line below each video — the first sentence of the
 * candidate's "Mental model:" paragraph — and the full text on hover and
 * click (ui-compare-publish2). The cut is at a sentence (word) boundary;
 * no ellipsis is added after sentence-ending punctuation.
 *
 * The revision's mental_object summary is the shared research paragraph —
 * the same text sits under every candidate of one project — so it is only
 * the last resort when the candidate idea carries no mental model.
 */

import { firstSentence } from '../../ui/RevisionFailure';

/** A new treatment section starts a line like "Spatial representation:". */
const NEXT_SECTION = /\n[A-Z][^\n:]{0,60}:\s/;

export interface MentalModel {
  /** The concise line: the first sentence, cut on a word boundary, with no
   * ellipsis after sentence-ending punctuation. */
  line: string;
  /** The full paragraph, shown on hover and when the line is expanded. */
  full: string;
  /** True when the line is shortened and hover/expand can show more. */
  expandable: boolean;
}

/**
 * The mental model paragraph of a candidate idea: the text after the
 * "Mental model:" marker up to the next section marker line. Without the
 * marker the whole idea is the paragraph; with neither, the fallback
 * (the revision's mental_object summary) is used.
 */
export function mentalModelOf(idea: string, fallbackSummary: string): MentalModel {
  const marker = 'Mental model:';
  const markerIndex = idea.indexOf(marker);
  const afterMarker = markerIndex >= 0 ? idea.slice(markerIndex + marker.length) : idea;
  const section = NEXT_SECTION.exec(afterMarker);
  const paragraph = (section === null ? afterMarker : afterMarker.slice(0, section.index)).trim();
  const full = paragraph !== '' ? paragraph : fallbackSummary.trim();
  if (full === '') return { line: '', full: '', expandable: false };
  const sentence = firstSentence(full);
  const expandable = sentence.length < full.length;
  /* An ellipsis only marks a cut that did not already end the sentence:
     appending one after ".", "!" or "?" reads as "block.…". The cut
     itself is the sentence boundary, so it never splits a word. */
  const line = expandable && !/[.!?]["'”’)]*$/.test(sentence) ? `${sentence}…` : sentence;
  return { line, full, expandable };
}
