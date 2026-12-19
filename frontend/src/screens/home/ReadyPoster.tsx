/**
 * The READY FOR YOU thumbnail (home-truth: never an empty box). The backend
 * serves a poster for a finished render (RevisionSummary.poster_url); when a
 * ready revision has none yet, the card shows a still from the video itself
 * — <video preload="metadata"> with a #t= fragment a few seconds in — and
 * only when the render has no media at all does the quiet Poster
 * placeholder remain. Shared by the desktop card and the phone hub.
 */

import { useState } from 'react';
import { useRevision } from '../../api/queries';
import type { RevisionSummary } from '../../api/types';
import { Poster } from '../../ui';

/** How far into the video the still is taken (a few seconds in). */
const STILL_SECONDS = 3;

export interface ReadyPosterProps {
  /** The revision whose poster represents the ready project, or null. */
  revision: RevisionSummary | null;
}

export function ReadyPoster({ revision }: ReadyPosterProps) {
  const posterUrl = revision?.poster_url ?? null;
  const hasPoster = posterUrl !== null && posterUrl !== '';
  /* The video URL only exists on the full revision, so it is fetched only
     when there is no poster to show instead (the query stays disabled
     otherwise). */
  const revisionQuery = useRevision(hasPoster ? null : (revision?.id ?? null));
  const [videoFailed, setVideoFailed] = useState(false);
  const videoUrl = revisionQuery.data?.video_url ?? null;

  if (hasPoster) return <Poster src={posterUrl} alt="" />;
  if (revision !== null && videoUrl !== null && videoUrl !== '' && !videoFailed) {
    return (
      <video
        className="ready-poster__video"
        data-testid="ready-poster-video"
        src={`${videoUrl}#t=${STILL_SECONDS}`}
        preload="metadata"
        muted
        playsInline
        tabIndex={-1}
        aria-hidden="true"
        onError={() => setVideoFailed(true)}
      />
    );
  }
  return <Poster src={null} alt="" />;
}
