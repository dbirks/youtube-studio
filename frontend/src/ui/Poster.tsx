/**
 * Poster image with one quiet fallback (handoff: every candidate, revision
 * and library thumbnail). A missing or failed image shows the same striped
 * placeholder everywhere instead of the browser's broken-image icon, and an
 * empty src is never passed to an <img>.
 */

import { useState } from 'react';

export interface PosterProps {
  /** Poster URL from the server; null/undefined/"" means "no image yet". */
  src: string | null | undefined;
  alt: string;
  /** Extra class on the wrapper (screens size the thumb themselves). */
  className?: string;
}

export function Poster({ src, alt, className }: PosterProps) {
  /* The failed state remembers which src failed: a new src (another revision
     selected) gets a fresh attempt without an effect. */
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const failed = failedSrc !== null && failedSrc === src;
  const present = src !== null && src !== undefined && src !== '' && !failed;
  return (
    <span
      className={`poster${className === undefined ? '' : ` ${className}`}`}
      data-testid="poster"
    >
      {present ? (
        <img src={src} alt={alt} loading="lazy" onError={() => setFailedSrc(src)} />
      ) : (
        <span className="poster__placeholder" role="img" aria-label={alt} />
      )}
    </span>
  );
}
