/**
 * The candidate picker's fitted labels (ui-walk item 10): a value wider than
 * the control is clipped mid-token by the browser, so the title gives way to
 * an ellipsis while " · rev N" stays whole. Under jsdom there is no canvas
 * context, so the fallback per-character width decides — the assertions stay
 * arithmetic, not font-dependent.
 */

import { describe, expect, it } from 'vitest';
import { fitPickerLabel } from './pickerLabel';

/* The fallback measures 8.4 px per character (see pickerTextPx). */
const PX_PER_CHAR = 8.4;

describe('fitPickerLabel', () => {
  it('keeps the full label when it fits the control', () => {
    expect(fitPickerLabel('Growing shelf', 'rev 3', 226)).toBe('Growing shelf · rev 3');
  });

  it('keeps the full label when the control width is unknown', () => {
    expect(fitPickerLabel('Engram: A Modernized N-Gram Lookup', 'rev 1', null)).toBe(
      'Engram: A Modernized N-Gram Lookup · rev 1',
    );
  });

  it('ellipsizes the title and never touches the revision label', () => {
    const fitted = fitPickerLabel('Engram: A Modernized N-Gram Lookup', 'rev 1', 226);
    expect(fitted.endsWith('… · rev 1')).toBe(true);
    expect(fitted).not.toBe('Engram: A Modernized N-Gram Lookup · rev 1');
    expect(fitted.length * PX_PER_CHAR).toBeLessThanOrEqual(226);
  });

  it('keeps a branch revision label intact', () => {
    expect(fitPickerLabel('Shelf', 'rev 12a', 226)).toBe('Shelf · rev 12a');
  });
});
