/**
 * The Compare mental-model line (handoff 03, ui-compare-publish2 item 1):
 * one concise line per candidate — the first sentence of the treatment's
 * "Mental model:" paragraph, cut on a word boundary with no ellipsis
 * after sentence-ending punctuation, the full paragraph kept for hover
 * and expand.
 */

import { describe, expect, it } from 'vitest';
import { mentalModelOf } from './mental';

describe('mentalModelOf', () => {
  it('shows the first sentence of the mental-model paragraph, without an ellipsis after the full stop', () => {
    const idea =
      'Mental model: Picture a shelf where every token adds one row. ' +
      'The librarian walks it once, so lookup never becomes a search.\n' +
      'Spatial representation: A long lit shelf beside the model.';
    const result = mentalModelOf(idea, '');
    expect(result.line).toBe('Picture a shelf where every token adds one row.');
    expect(result.full).toBe(
      'Picture a shelf where every token adds one row. The librarian walks it once, so lookup never becomes a search.',
    );
    expect(result.expandable).toBe(true);
  });

  it('keeps a one-sentence model as a plain line', () => {
    const result = mentalModelOf('Count the bytes.', '');
    expect(result.line).toBe('Count the bytes.');
    expect(result.full).toBe('Count the bytes.');
    expect(result.expandable).toBe(false);
  });

  it('falls back to the revision summary when the idea has no text', () => {
    const result = mentalModelOf('   ', 'A shelf with one row per token.');
    expect(result.line).toBe('A shelf with one row per token.');
    expect(result.expandable).toBe(false);
  });

  it('is empty when neither the idea nor the summary has text', () => {
    const result = mentalModelOf('', '  ');
    expect(result.line).toBe('');
    expect(result.full).toBe('');
    expect(result.expandable).toBe(false);
  });

  it('keeps decimals inside a sentence (Qwen3.8 is not a full stop)', () => {
    const idea =
      'Mental model: The Qwen3.8-Flash-Next backbone is a small workbench. It stays fixed.';
    const result = mentalModelOf(idea, '');
    expect(result.line).toBe('The Qwen3.8-Flash-Next backbone is a small workbench.');
  });

  it('adds no ellipsis after ! or ? either, but stays expandable', () => {
    const question = mentalModelOf('Is it a shelf? Yes, it is.', '');
    expect(question.line).toBe('Is it a shelf?');
    expect(question.expandable).toBe(true);
    const exclaim = mentalModelOf('Look at the shelf! It only grows.', '');
    expect(exclaim.line).toBe('Look at the shelf!');
    expect(exclaim.expandable).toBe(true);
  });

  it('does not cut the line at an abbreviation like "e.g." (small-ui-left item 2)', () => {
    const idea =
      'Mental model: Rows are paged blocks, e.g. 16 tokens each. ' +
      'The shelf stays one row per token.';
    const result = mentalModelOf(idea, '');
    expect(result.line).toBe('Rows are paged blocks, e.g. 16 tokens each.');
    expect(result.expandable).toBe(true);
  });

  it('does not cut at "etc." or "i.e." either', () => {
    const etc = mentalModelOf('Blocks round up, etc. Nothing else changes.', '');
    expect(etc.line).toBe('Blocks round up, etc. Nothing else changes.');
    expect(etc.expandable).toBe(false);
    const ie = mentalModelOf('One row per token, i.e. per layer. That is the whole model.', '');
    expect(ie.line).toBe('One row per token, i.e. per layer.');
    expect(ie.expandable).toBe(true);
  });
});
