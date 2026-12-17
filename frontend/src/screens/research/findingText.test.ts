/**
 * One-glance finding previews (usage review: "WHAT EACH TASK FOUND" was a
 * wall of raw Markdown). The sample below is shaped like the real run the
 * owner reported — SAMPLE data, not a real research result.
 */

import { describe, expect, it } from 'vitest';
import { firstFindingSentence, inlineToPlain } from './findingText';

/* SAMPLE finding, shaped like the wall of Markdown the owner reported. */
const SAMPLE_FINDING = [
  '## Final summary',
  '',
  '### Dated release inventory',
  '',
  '**Newest official release: Qwen3-30B-A3B-Instruct-2507 (July 2025).** It is the current instruct flagship of the Qwen3 line.',
  '',
  'HF community quants: unsloth, AtomicChat, Bartowski.',
  '',
  '### VRAM notes',
  '',
  '- 4-bit fits a 24 GB card.',
  '- 8-bit needs 48 GB.',
].join('\n');

describe('firstFindingSentence', () => {
  it('skips headings and shows the first real sentence in plain text', () => {
    expect(firstFindingSentence(SAMPLE_FINDING)).toBe(
      'Newest official release: Qwen3-30B-A3B-Instruct-2507 (July 2025).',
    );
  });

  it('keeps no Markdown signs', () => {
    const preview = firstFindingSentence(
      '**Bold start.** More text `with code` and [a link](https://x.test).',
    );
    expect(preview).toBe('Bold start.');
    expect(preview).not.toContain('*');
    expect(preview).not.toContain('`');
  });

  it('is a heading when there is nothing else: null', () => {
    expect(firstFindingSentence('## Final summary\n\n### Dated release inventory')).toBeNull();
  });

  it('falls back to the first list item when the finding is only a list', () => {
    expect(firstFindingSentence('- 4-bit fits a 24 GB card.\n- 8-bit needs 48 GB.')).toBe(
      '4-bit fits a 24 GB card.',
    );
  });

  it('skips fenced code', () => {
    expect(
      firstFindingSentence('```\nweird = not prose\n```\n\nThe table holds 64-wide heads.'),
    ).toBe('The table holds 64-wide heads.');
  });

  it('cuts at a sentence end, at most about 200 characters', () => {
    const long = 'First sentence is short. '.repeat(30);
    const preview = firstFindingSentence(long);
    expect(preview?.length).toBeLessThanOrEqual(200);
    expect(preview).toBe('First sentence is short.');
  });

  it('when the first sentence runs past 200 characters, cuts at a word and marks it', () => {
    const filler = 'word '.repeat(100);
    const preview = firstFindingSentence(filler);
    expect(preview?.endsWith('…')).toBe(true);
    expect(preview?.length ?? 0).toBeLessThanOrEqual(201);
  });

  it('does not cut at a decimal point', () => {
    expect(firstFindingSentence('The ratio is 0.75 of the whole.')).toBe(
      'The ratio is 0.75 of the whole.',
    );
  });
});

describe('inlineToPlain', () => {
  it('keeps link labels and drops the signs', () => {
    expect(inlineToPlain('See [the demo](https://example.org/demo) today.')).toBe(
      'See the demo today.',
    );
    expect(inlineToPlain('![a frame](frame.png) shows it.')).toBe('a frame shows it.');
  });
});
