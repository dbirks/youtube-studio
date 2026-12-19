/**
 * The "mic OK" state under New note (handoff 01 Home, speech-capture rule 1).
 *
 * Shown only once the microphone permission check has passed, so Home never
 * claims a mic that has not been verified. Unknown — the browser still
 * prompting, a denial, or no Permissions API — renders nothing.
 *
 * This deliberately does NOT open the microphone on load: that would light
 * the browser's recording indicator and surprise the owner. The live level
 * check ("hearing you", the waveform) happens on the capture screen, where
 * the mic is actually in use; here a granted permission is the honest, quiet
 * signal that the mic is ready.
 */

import { useEffect, useState } from 'react';

export type MicStatus = 'ok' | 'unknown';

/** The Permissions API name for the microphone, where the type lib knows it. */
const MICROPHONE_PERMISSION = 'microphone' as PermissionName;

function readState(state: PermissionState | undefined): MicStatus {
  return state === 'granted' ? 'ok' : 'unknown';
}

/**
 * 'ok' when the microphone permission has been granted, otherwise 'unknown'
 * (nothing is shown). Re-evaluates when the owner changes the permission.
 */
export function useMicStatus(): MicStatus {
  const [status, setStatus] = useState<MicStatus>('unknown');

  useEffect(() => {
    let active = true;
    const permissions = typeof navigator === 'undefined' ? undefined : navigator.permissions;
    if (permissions === undefined || typeof permissions.query !== 'function') return undefined;

    let permission: PermissionStatus | null = null;
    permissions
      .query({ name: MICROPHONE_PERMISSION })
      .then((result) => {
        if (!active) return;
        permission = result;
        setStatus(readState(result.state));
        result.onchange = () => {
          if (active) setStatus(readState(permission?.state));
        };
      })
      .catch(() => {
        // Unsupported permission name or blocked: stay unknown (show nothing).
      });

    return () => {
      active = false;
      if (permission !== null) permission.onchange = null;
    };
  }, []);

  return status;
}
