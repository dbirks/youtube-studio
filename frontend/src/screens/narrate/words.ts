/**
 * Plain words for take states and line statuses on the narration screen.
 * The server's take.state is one of checking | ok | differs | failed
 * (docs/contracts/app.md "Narration"); the owner never sees those codes.
 */

import type { NarrationSegment, NarrationTake } from '../../api/types';

/** The full state of a take, in plain words. */
export function takeStateWords(take: NarrationTake): string {
  switch (take.state) {
    case 'checking':
      return 'Checking the words…';
    case 'ok':
      return 'Matches the script';
    case 'differs': {
      const count = take.differences.length;
      if (count === 0) return 'Some words differ from the script';
      const plural = count === 1 ? 'word' : 'words';
      const details = take.differences
        .slice(0, 3)
        .map(
          (diff) =>
            `said “${diff.heard || 'nothing'}”, script says “${diff.expected || 'nothing'}”`,
        )
        .join('; ');
      const more = count > 3 ? `; and ${count - 3} more` : '';
      return `${count} ${plural} differ: ${details}${more}`;
    }
    case 'failed':
      return `Could not be checked: ${take.problem || 'the check ran into a problem'}`;
    default:
      return take.state;
  }
}

/** The short form shown beside a teleprompter line. */
export function takeShortState(take: NarrationTake): string {
  switch (take.state) {
    case 'checking':
      return 'checking…';
    case 'ok':
      return 'matches the script';
    case 'differs': {
      const count = take.differences.length;
      return `${count} ${count === 1 ? 'word' : 'words'} differ`;
    }
    case 'failed':
      return 'could not be checked';
    default:
      return take.state;
  }
}

/** 1-based position of a take within its segment (takes arrive oldest first). */
export function takeOrdinal(segment: NarrationSegment, take: NarrationTake): number {
  const index = segment.takes.findIndex((item) => item.id === take.id);
  return index < 0 ? 1 : index + 1;
}

/**
 * What one teleprompter line says about its voice: recording now, the chosen
 * take, kept-but-not-chosen takes, or the synthetic voice (task point 2).
 */
export function lineStatus(segment: NarrationSegment, recordingHere: boolean): string {
  if (recordingHere) return 'recording now';
  const chosen = segment.takes.find((take) => take.id === segment.chosen_take_id);
  if (chosen !== undefined) {
    return `take ${takeOrdinal(segment, chosen)} · ${takeShortState(chosen)}`;
  }
  if (segment.takes.length > 0) {
    const count = segment.takes.length;
    return `synthetic voice · ${count} ${count === 1 ? 'take' : 'takes'} kept`;
  }
  return 'synthetic voice';
}
