/**
 * The phone header's title override (walk-fixes1). Two states are not a
 * page of their own: an unknown route ("Not found") and a project the
 * server does not know ("Project not found"). The phone header would
 * otherwise title them with the raw path segment, and the full-screen
 * phone review route hides the header altogether — the review screen's
 * not-found state raises the normal header through this channel too.
 * The desktop header ignores the override.
 */

import { createContext, useContext, useEffect } from 'react';

export interface PhoneHeaderOverride {
  /** The title the phone header shows instead of the crumb label. */
  title: string;
  /** Where the phone header's back arrow goes (Home by default). */
  backTo: string;
}

export interface PhoneHeaderController {
  override: PhoneHeaderOverride | null;
  setOverride: (override: PhoneHeaderOverride | null) => void;
}

/** Null when no Shell provides it (standalone renders); the hook no-ops. */
export const PhoneHeaderContext = createContext<PhoneHeaderController | null>(null);

/**
 * Screen side: while `title` is not null the phone header shows it and its
 * back arrow goes to `backTo`; the override is cleared when the screen
 * unmounts or the title changes. Only the stable setState lands in the
 * effect's dependencies, so the override object identity never loops.
 */
export function usePhoneHeaderOverride(title: string | null, backTo: string = '/'): void {
  const controller = useContext(PhoneHeaderContext);
  const setOverride = controller?.setOverride ?? null;
  useEffect(() => {
    setOverride?.(title === null ? null : { title, backTo });
    return () => setOverride?.(null);
  }, [setOverride, title, backTo]);
}
