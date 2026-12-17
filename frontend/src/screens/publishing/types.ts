/**
 * Publishing screen types (docs/contracts/app.md, GET /api/publishing).
 * The item shape is in the contract but not in src/api/types.ts (owned by
 * another slice), so it is mirrored here verbatim.
 */

export interface PublishingItem {
  revision_id: string;
  project_id: string;
  title: string;
  poster_url: string | null;
  state: string;
  youtube_url: string | null;
  at: string;
}

export interface PublishingResponse {
  items: PublishingItem[];
}

/**
 * Plain words for each state. Covers the ORM publish states
 * (backend/src/studio/publish/operation.py) and the upload pipeline states;
 * unknown states fall back to the raw word.
 */
export function publishingStateWord(state: string): string {
  const words: Record<string, string> = {
    draft: 'Draft',
    requested: 'Waiting to upload',
    uploading: 'Uploading',
    processing: 'Processing',
    processed: 'Processed',
    published: 'Published',
    scheduled: 'Scheduled',
    failed: 'Failed',
    unknown: 'Unknown',
    needs_attention: 'Needs attention',
    verified: 'Uploading',
    session_created: 'Uploading',
    complete: 'Published',
    captions_done: 'Processing',
    playlists_done: 'Processing',
    uploaded: 'Processing',
  };
  return words[state] ?? state;
}

/** Which states are finished (link out) versus still studio work. */
export function isFinishedState(state: string): boolean {
  return (
    state === 'published' || state === 'complete' || state === 'scheduled' || state === 'processed'
  );
}
