/**
 * The unknown-route page (walk-fixes1): the phone header is titled "Not
 * found" through the override channel, the phone body carries no heading
 * (phone rule 1), and the old "Not built yet." line is gone everywhere.
 */

import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { PhoneHeaderContext, type PhoneHeaderController } from '../../shell/HeaderOverride';
import NotFoundScreen from './index';

function stubPhone(matches: boolean): void {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches,
    media: query,
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
}

function renderScreen(override?: PhoneHeaderController) {
  return render(
    <PhoneHeaderContext.Provider value={override ?? null}>
      <MemoryRouter>
        <NotFoundScreen />
      </MemoryRouter>
    </PhoneHeaderContext.Provider>,
  );
}

describe('NotFoundScreen', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('shows the heading on desktop and the plain line everywhere', () => {
    stubPhone(false);
    renderScreen();
    expect(screen.getByRole('heading', { name: 'Not found' })).toBeTruthy();
    expect(screen.getByText('That page does not exist.')).toBeTruthy();
    const back = screen.getByRole('link', { name: 'Back to Home' });
    expect(back.getAttribute('href')).toBe('/');
    expect(screen.queryByText('Not built yet.')).toBeNull();
  });

  it('carries no heading on the phone (the header shows the title)', () => {
    stubPhone(true);
    renderScreen();
    expect(screen.queryByRole('heading')).toBeNull();
    expect(screen.getByText('That page does not exist.')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Back to Home' })).toBeTruthy();
    expect(screen.queryByText('Not built yet.')).toBeNull();
  });

  it('raises the phone header override and clears it on unmount', () => {
    stubPhone(false);
    const setOverride = vi.fn();
    const controller: PhoneHeaderController = { override: null, setOverride };
    const { unmount } = renderScreen(controller);
    expect(setOverride).toHaveBeenCalledWith({ title: 'Not found', backTo: '/' });
    unmount();
    expect(setOverride).toHaveBeenCalledWith(null);
  });
});
