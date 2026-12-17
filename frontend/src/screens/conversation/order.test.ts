/**
 * Conversation order (usage review: the director's answer showed above the
 * owner's note though message.created_at was right). The backend returns
 * each page oldest-to-newest with the first page holding the newest
 * messages; the display list must run oldest-to-newest.
 */

import { describe, expect, it } from 'vitest';
import type { MessagesResponse } from '../../api/types';
import { mergeMessagePages } from './index';

function message(id: string, createdAt: string): MessagesResponse['messages'][number] {
  return {
    id,
    role: 'owner',
    project_id: null,
    text: `message ${id}`,
    capture_id: null,
    spoken_ms: null,
    transcription: null,
    cards: [],
    created_at: createdAt,
  };
}

describe('mergeMessagePages', () => {
  it('keeps one page oldest-to-newest (the observed bug reversed it)', () => {
    // The owner's note at 17:55:05, the director's answer at 17:56:28 —
    // the backend returns them oldest first; the list must not flip.
    const page: MessagesResponse = {
      messages: [
        message('owner', '2026-12-17T17:55:05.000Z'),
        message('director', '2026-12-17T17:56:28.000Z'),
      ],
      has_more: false,
    };
    expect(mergeMessagePages([page]).map((m) => m.id)).toEqual(['owner', 'director']);
  });

  it('puts older pages above newer ones', () => {
    const newest: MessagesResponse = {
      messages: [
        message('c', '2026-12-17T18:00:00.000Z'),
        message('d', '2026-12-17T18:01:00.000Z'),
      ],
      has_more: true,
    };
    const older: MessagesResponse = {
      messages: [
        message('a', '2026-12-17T17:00:00.000Z'),
        message('b', '2026-12-17T17:01:00.000Z'),
      ],
      has_more: false,
    };
    expect(mergeMessagePages([newest, older]).map((m) => m.id)).toEqual(['a', 'b', 'c', 'd']);
  });
});
