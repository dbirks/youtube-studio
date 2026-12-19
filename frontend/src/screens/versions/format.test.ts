/**
 * The Versions "Your note" quote (ui-compare-publish2 item 2): a run note
 * quotes each remark in single quotes behind a "Change requests:" prefix;
 * the card shows the owner's words only, quoted once.
 */

import { describe, expect, it } from 'vitest';
import { ownerNoteWords } from './format';

describe('ownerNoteWords', () => {
  it("shows the owner's words only, without the prefix or the comment", () => {
    const note =
      "Change requests: 'I want to actually see one lookup happen, which recent words become the key " +
      "where the table lives, and at which layer the answer joins the model.'; 'Short videos, about a " +
      "minute each, please.'. The owner is talking about the whole video, not one spot.";
    expect(ownerNoteWords(note)).toBe(
      'I want to actually see one lookup happen, which recent words become the key where the table ' +
        'lives, and at which layer the answer joins the model. Short videos, about a minute each, please.',
    );
  });

  it('keeps an apostrophe inside a remark (it never ends a quote)', () => {
    const note =
      'Change requests: \'When it says "Qwen reads its memory at one or two layers," I can\'t see ' +
      "that at all.'. The owner is talking about the whole video, not one spot.";
    expect(ownerNoteWords(note)).toBe(
      'When it says "Qwen reads its memory at one or two layers," I can\'t see that at all.',
    );
  });

  it('joins remarks that do not end with punctuation with a semicolon', () => {
    const note =
      "Change requests: 'Make the window slide'; 'Add a pause'. The owner is talking about the whole video.";
    expect(ownerNoteWords(note)).toBe('Make the window slide; Add a pause');
  });

  it('shows a note without quoted remarks as it is', () => {
    expect(ownerNoteWords('Too fast when the rows stack.')).toBe('Too fast when the rows stack.');
  });

  it("drops the director's trailing comment but keeps praise remarks", () => {
    const note =
      "Change requests: 'Slow scene 2.'. Keep as they are: 'The opening is clear.'. " +
      'The owner is talking about the whole video, not one spot.';
    expect(ownerNoteWords(note)).toBe('Slow scene 2. The opening is clear.');
  });
});
