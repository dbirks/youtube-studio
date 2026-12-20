/**
 * One plain sentence about why a revision failed, with the full server text
 * behind a collapsed "Show details" (status truth): raw check output and
 * exception text are for debugging, never the first line David reads.
 */

/** Text of a failure that says the renderer itself was unreachable. */
const RENDERER_UNREACHABLE =
  /renderer could not be reached|did not finish within|connection (refused|reset)|network (error|is unreachable)|permission denied|operation not permitted|read-only file system/i;

/** The aligner's own IndexError when a written span names a spoken token
 * the alignment does not have ("Written span references spoken tokens
 * missing from the alignment (span 'up?' -> 225:226)"): internal jargon,
 * never the owner's first line (ui-review-fit2 item 4). */
const ALIGNMENT_MISMATCH = /written span references spoken tokens|missing from the alignment/i;
/** The scene model returned output that did not parse (seen live on a spoken revision). */
const SCENE_WRITER_INVALID = /scene writer did not return valid code/i;

/** "<label> failed: <detail>" is the check ring's own wording; the detail
 * after it is the plainer sentence ("the voice was unclear in 2 sentences"). */
const FAILED_LABEL_PREFIX = /^[^:]{1,80} failed:\s*/;

const MAX_SUMMARY_CHARS = 200;

/** Tokens that end with a full stop without ending a sentence: abbreviations.
 * A cut after "e.g." or "etc." would end the mental-model line early
 * (small-ui-left item 2), so they never count as sentence ends. */
const ABBREVIATION_TOKENS = new Set([
  'e.g',
  'i.e',
  'etc',
  'vs',
  'cf',
  'approx',
  'mr',
  'mrs',
  'ms',
  'dr',
  'prof',
  'sr',
  'jr',
  'st',
]);

/** True when the "." at *index* closes an abbreviation ("e.g.", "Dr."), not
 * a sentence: the word-like run (letters and inner dots) before it names a
 * known abbreviation. */
function closesAbbreviation(text: string, index: number): boolean {
  let start = index;
  while (start > 0 && /[A-Za-z.]/.test(text[start - 1] ?? '')) start -= 1;
  return ABBREVIATION_TOKENS.has(text.slice(start, index).toLowerCase());
}

/** The first sentence of *text*, punctuation included. Sentence ends that
 * close an abbreviation ("e.g.", "i.e.", "vs.", "etc.") do not end the
 * sentence; decimals ("2.5") never did. */
export function firstSentence(text: string): string {
  const trimmed = text.trim();
  for (let index = 0; index < trimmed.length; index += 1) {
    const character = trimmed[index];
    if (character !== '.' && character !== '!' && character !== '?') continue;
    const next = trimmed[index + 1];
    if (next === undefined || /\s/.test(next)) {
      if (character === '.' && closesAbbreviation(trimmed, index)) continue;
      return trimmed.slice(0, index + 1);
    }
  }
  return trimmed;
}

/**
 * The one-line plain summary of a failed revision's server error: a known
 * renderer problem names itself, otherwise the first sentence of the error
 * (with the check ring's "<label> failed: " prefix removed, so "Words
 * failed: the voice was unclear in 2 sentences." becomes the plain sentence).
 */
export function plainFailureSummary(
  error: string | null | undefined,
  maxSummaryChars: number = MAX_SUMMARY_CHARS,
): string {
  const text = (error ?? '').trim();
  if (text === '') return 'The render failed. Partial results are kept.';
  if (RENDERER_UNREACHABLE.test(text)) return 'The renderer could not be reached.';
  if (SCENE_WRITER_INVALID.test(text)) {
    return 'The picture for this change could not be drawn this time; try again.';
  }
  if (ALIGNMENT_MISMATCH.test(text)) {
    return "The words didn't line up with the audio; try again.";
  }
  const body = text.replace(FAILED_LABEL_PREFIX, '');
  const sentence = body === '' ? text : firstSentence(body);
  const trimmed =
    sentence.length > maxSummaryChars
      ? `${sentence.slice(0, maxSummaryChars - 1).trimEnd()}…`
      : sentence;
  return trimmed.charAt(0).toUpperCase() + trimmed.slice(1);
}

export interface RevisionFailureProps {
  /** The revision's raw server error (Revision.error). */
  error: string | null | undefined;
  className?: string;
  /** Cap on the plain summary; the default keeps the check ring's longer
   * one-liners, tighter screens (Home's failed work rows) ask for less. */
  maxSummaryChars?: number;
}

/**
 * Failed revision, told truthfully: the plain summary first, the full server
 * text in a collapsed "Show details" when it adds anything.
 */
export function RevisionFailure({ error, className, maxSummaryChars }: RevisionFailureProps) {
  const text = (error ?? '').trim();
  const summary = plainFailureSummary(text, maxSummaryChars);
  const showDetails = text !== '' && text !== summary;
  return (
    <span className={className} data-testid="revision-failure">
      <span className="revision-failure__summary">{summary}</span>
      {showDetails ? (
        <details className="revision-failure__details">
          <summary>Show details</summary>
          <span className="revision-failure__full">{text}</span>
        </details>
      ) : null}
    </span>
  );
}
