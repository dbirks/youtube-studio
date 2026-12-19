/**
 * The spoken-words check in plain words (ui-compare-publish2 item 3): the
 * backend's raw token diff ("omitted: expected 'grams,' (201), …") becomes
 * one plain sentence; the raw text stays behind Details. The Claims detail
 * keeps the design's "N sourced · N assumed" shape.
 */

import { describe, expect, it } from 'vitest';
import { claimsSummary, plainWordsSummary } from './format';

describe('plainWordsSummary', () => {
  const liveDetail =
    "omitted: expected 'grams,' (201), heard '-' (None); substituted: expected 'chews' (105), " +
    "heard 'chooses' (105); substituted: expected 'n' (200), heard 'engrams,' (200); " +
    "heard: 'Imagine a lookup table that is far larger than what fits on the GPU.'";

  it('counts the differences and names the words, without token indices', () => {
    expect(plainWordsSummary(liveDetail, 'warn')).toBe(
      "3 small differences: 'grams,' was not heard; 'chews' was heard as 'chooses'; " +
        "'n' was heard as 'engrams,'",
    );
  });

  it('groups omitted words into one phrase', () => {
    const detail =
      "omitted: expected 'grams,' (201), heard '-' (None); omitted: expected 'the' (202), heard '-' (None)";
    expect(plainWordsSummary(detail, 'warn')).toBe(
      "2 small differences: 'grams,' and 'the' were not heard",
    );
  });

  it('says "one small difference" in the singular', () => {
    const detail = "omitted: expected 'grams,' (201), heard '-' (None)";
    expect(plainWordsSummary(detail, 'warn')).toBe("1 small difference: 'grams,' was not heard");
  });

  it('drops "small" for a failed check', () => {
    const detail =
      "substituted: expected 'not' (12), heard 'no' (12); substituted: expected '384' (40), heard '385' (40)";
    expect(plainWordsSummary(detail, 'fail')).toBe(
      "2 differences: 'not' was heard as 'no'; '384' was heard as '385'",
    );
  });

  it('caps the list and counts the rest', () => {
    const detail = [
      "omitted: expected 'a' (1), heard '-' (None)",
      "omitted: expected 'b' (2), heard '-' (None)",
      "omitted: expected 'c' (3), heard '-' (None)",
      "omitted: expected 'd' (4), heard '-' (None)",
    ].join('; ');
    expect(plainWordsSummary(detail, 'warn')).toBe(
      "4 small differences: 'a', 'b', 'c' and 1 more were not heard",
    );
  });

  it('leaves a detail that is not a token diff unchanged', () => {
    expect(plainWordsSummary('all 208 words of the script are captioned', 'pass')).toBe(
      'all 208 words of the script are captioned',
    );
  });
});

describe('claimsSummary', () => {
  it('keeps the categories that carry anything, as in the design', () => {
    expect(claimsSummary('7 sourced, 0 assumed, 0 disputed, 0 measured')).toBe('7 sourced');
    expect(claimsSummary('2 sourced, 1 assumed, 0 disputed, 0 measured')).toBe(
      '2 sourced · 1 assumed',
    );
  });

  it('leaves an already-shaped or unparseable detail unchanged', () => {
    expect(claimsSummary('2 sourced · 1 assumed (example model)')).toBe(
      '2 sourced · 1 assumed (example model)',
    );
  });
});
