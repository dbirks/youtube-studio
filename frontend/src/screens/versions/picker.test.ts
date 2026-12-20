import { describe, expect, it } from 'vitest';
import { candidatePickerLabel } from './picker';

describe('candidatePickerLabel', () => {
  it('names the video and its one-based position', () => {
    expect(candidatePickerLabel('Growing shelf', 0, 5)).toBe('Growing shelf · 1 of 5');
    expect(candidatePickerLabel('Bytes per token', 4, 5)).toBe('Bytes per token · 5 of 5');
  });
});
