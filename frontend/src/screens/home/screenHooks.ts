/**
 * Small hooks shared by the home and review screens (both owned by this
 * slice; kept here until a neutral shared location exists).
 */

import { useEffect, useState } from 'react';

/** True below the 700px phone breakpoint (handoff "Layout"). */
export function useIsPhone(): boolean {
  const [phone, setPhone] = useState(
    () => typeof window !== 'undefined' && window.matchMedia('(max-width: 699px)').matches,
  );
  useEffect(() => {
    const query = window.matchMedia('(max-width: 699px)');
    const update = (): void => setPhone(query.matches);
    update();
    query.addEventListener('change', update);
    return () => query.removeEventListener('change', update);
  }, []);
  return phone;
}

/**
 * Marks the active screen on <body> so screen-owned stylesheets can adapt the
 * shell (for example hiding the empty panel slot on phones) without the
 * shell itself knowing about screens.
 */
export function useBodyScreen(name: string): void {
  useEffect(() => {
    document.body.dataset.screen = name;
    return () => {
      delete document.body.dataset.screen;
    };
  }, [name]);
}

/**
 * The shell's right panel slot ([data-testid="shell-panel"]). Screens render
 * their context column through a portal into it so the 380px slot, its panel
 * background and the <1000px drop behaviour stay in the shell (Shell.tsx is
 * owned by the foundation slice). Returns null until the slot is found.
 */
export function useShellPanelSlot(): HTMLElement | null {
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  useEffect(() => {
    setSlot(document.querySelector<HTMLElement>('[data-testid="shell-panel"]'));
  }, []);
  return slot;
}

/**
 * A `Date.now()` that re-renders every `intervalMs`, so "time since it
 * began" labels tick without a server round trip (owner observation 2).
 */
export function useNowTick(intervalMs = 30_000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs]);
  return now;
}
