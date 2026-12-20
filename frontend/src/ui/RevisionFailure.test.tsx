/**
 * The failed revision tells the truth in one plain sentence first; the raw
 * server text stays behind a collapsed "Show details".
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { firstSentence, plainFailureSummary, RevisionFailure } from './RevisionFailure';

describe('plainFailureSummary', () => {
  it('names a renderer that could not be reached', () => {
    const deadline =
      'job job-abc did not finish within 15.0s; it may still be running and can be adopted';
    expect(plainFailureSummary(deadline)).toBe('The renderer could not be reached.');
    expect(plainFailureSummary('The renderer could not be reached: job job-abc')).toBe(
      'The renderer could not be reached.',
    );
    expect(plainFailureSummary("Permission denied: '/spool/in'")).toBe(
      'The renderer could not be reached.',
    );
  });

  it('says the words did not line up for an alignment mismatch', () => {
    // The live error from the aligner (ui-review-fit2 item 4): internal
    // jargon with no sentence punctuation, so the fallback alone leaked it.
    expect(
      plainFailureSummary(
        "Written span references spoken tokens missing from the alignment (span 'up?' -> 225:226)",
      ),
    ).toBe("The words didn't line up with the audio; try again.");
  });

  it('keeps the plain sentence after the check ring label', () => {
    expect(plainFailureSummary('Words failed: the voice was unclear in 2 sentences.')).toBe(
      'The voice was unclear in 2 sentences.',
    );
    expect(plainFailureSummary('Captions failed: a cue runs past the end.')).toBe(
      'A cue runs past the end.',
    );
  });

  it('falls back to the first sentence and caps long text', () => {
    expect(plainFailureSummary('The scene broke. The video is kept.')).toBe('The scene broke.');
    const summary = plainFailureSummary('x'.repeat(400));
    expect(summary.length).toBeLessThanOrEqual(200);
    expect(summary.endsWith('…')).toBe(true);
    expect(plainFailureSummary(null)).toBe('The render failed. Partial results are kept.');
    expect(plainFailureSummary('   ')).toBe('The render failed. Partial results are kept.');
  });

  it('takes the first sentence without splitting decimals', () => {
    expect(firstSentence('One. Two! Three?')).toBe('One.');
    expect(firstSentence('No punctuation here')).toBe('No punctuation here');
    expect(firstSentence('A 2.5 ratio is fine')).toBe('A 2.5 ratio is fine');
  });

  it('does not end the sentence at abbreviations (e.g., i.e., vs., etc.)', () => {
    expect(firstSentence('Blocks, e.g. 16 tokens each. Kept.')).toBe(
      'Blocks, e.g. 16 tokens each.',
    );
    expect(firstSentence('One row per token, i.e. per layer. Done.')).toBe(
      'One row per token, i.e. per layer.',
    );
    expect(firstSentence('Shelf A vs. Shelf B. Different.')).toBe('Shelf A vs. Shelf B.');
    expect(firstSentence('Rows and paging, etc. The end.')).toBe('Rows and paging, etc. The end.');
    // Titles keep the sentence going too.
    expect(firstSentence('Ask Dr. Ada. She knows.')).toBe('Ask Dr. Ada.');
  });
});

describe('RevisionFailure', () => {
  it('shows the summary and hides the full text behind details', () => {
    render(
      <RevisionFailure
        error={'Words failed: the voice was unclear in 2 sentences. Raw ring text.'}
      />,
    );
    expect(screen.getByText('The voice was unclear in 2 sentences.')).toBeTruthy();
    const details = document.querySelector(
      'details.revision-failure__details',
    ) as HTMLDetailsElement | null;
    expect(details).toBeTruthy();
    expect(details?.open).toBe(false);
    expect(details?.textContent).toContain('Raw ring text.');
    fireEvent.click(details?.querySelector('summary') as Element);
    expect(details?.open).toBe(true);
  });

  it('omits the details when the summary is the whole story', () => {
    render(<RevisionFailure error={null} />);
    expect(screen.getByText('The render failed. Partial results are kept.')).toBeTruthy();
    expect(document.querySelector('details')).toBeNull();
  });
});
