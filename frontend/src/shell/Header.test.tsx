import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';
import { breadcrumbsFor, Header } from './Header';
import { PhoneHeaderContext, type PhoneHeaderController } from './HeaderOverride';
import type { ShellData } from './useShellData';

const EMPTY: ShellData = {
  runningTasks: [],
  activeProjects: [],
  needsYouCount: 0,
  activity: [],
};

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

function renderHeader(path: string, data: ShellData = EMPTY) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Header data={data} crumbs={breadcrumbsFor(path)} onShowShortcuts={vi.fn()} />
    </MemoryRouter>,
  );
}

function renderHeaderWith(
  path: string,
  override: PhoneHeaderController['override'],
  data: ShellData = EMPTY,
) {
  const controller: PhoneHeaderController = { override, setOverride: vi.fn() };
  return render(
    <PhoneHeaderContext.Provider value={controller}>
      <MemoryRouter initialEntries={[path]}>
        <Header data={data} crumbs={breadcrumbsFor(path)} onShowShortcuts={vi.fn()} />
      </MemoryRouter>
    </PhoneHeaderContext.Provider>,
  );
}

describe('phone header', () => {
  it('gives Library a back link to Home and the complete phone menu', () => {
    stubPhone(true);
    renderHeader('/library');
    const back = screen.getByTestId('header-back');
    expect(back.getAttribute('href')).toBe('/');
    fireEvent.click(screen.getByTestId('phone-menu-button'));
    const panel = screen.getByTestId('phone-menu-panel');
    expect(Array.from(panel.querySelectorAll('a')).map((link) => link.textContent)).toEqual([
      'Home',
      'Library',
      'Publishing',
      'Conversation',
      'Settings',
    ]);
  });

  it('includes the current project in the menu on a project page', () => {
    stubPhone(true);
    renderHeader('/projects/p1/versions', {
      ...EMPTY,
      activeProjects: [
        { id: 'p1', name: 'Lookup tables', state: 'ready', needsYou: false, hasVideo: true },
      ],
    });
    fireEvent.click(screen.getByTestId('phone-menu-button'));
    const link = screen.getByRole('link', { name: 'Lookup tables' });
    expect(link.getAttribute('href')).toBe('/projects/p1/review');
  });

  it('never prints a raw project id in the breadcrumb', () => {
    stubPhone(false);
    renderHeader('/projects/00000000-0000-0000-0000-000000000000/review');
    expect(screen.getByLabelText('Breadcrumb').textContent).not.toContain('00000000');
    expect(screen.getByLabelText('Breadcrumb').textContent).toContain('Project');
  });

  it('uses the first active project as current away from a project route', () => {
    stubPhone(true);
    renderHeader('/conversation', {
      ...EMPTY,
      activeProjects: [
        { id: 'p1', name: 'Growing shelf', state: 'ready', needsYou: false, hasVideo: true },
      ],
    });
    fireEvent.click(screen.getByTestId('phone-menu-button'));
    expect(screen.getByRole('link', { name: 'Growing shelf' }).getAttribute('href')).toBe(
      '/projects/p1/review',
    );
  });

  it('shows a compact running count and the narration page title', () => {
    stubPhone(true);
    renderHeader('/projects/p1/narrate', {
      ...EMPTY,
      runningTasks: [
        { id: 't1', goal: '', projectName: '', state: 'running' },
        { id: 't2', goal: '', projectName: '', state: 'running' },
      ],
    });
    expect(screen.getByTestId('running-pill').textContent).toBe('2');
    expect(screen.getByTestId('running-pill').getAttribute('aria-label')).toBe('2 running');
    expect(screen.getByText('Record narration')).toBeTruthy();
  });

  it('shows the menu on phone Home too', () => {
    stubPhone(true);
    renderHeader('/');
    expect(screen.getByTestId('phone-menu-button')).toBeTruthy();
  });

  it('hides the header on the full-screen phone review route', () => {
    stubPhone(true);
    renderHeader('/projects/p1/review');
    expect(screen.queryByTestId('shell-header')).toBeNull();
  });

  it('raises the header for a screen that overrode the title (project not found)', () => {
    /* Walk-fixes1: the review route's not-found state raises the normal
     * phone header — title "Project not found", back to Home, menu. */
    stubPhone(true);
    renderHeaderWith('/projects/00000000-0000-0000-0000-000000000000/review', {
      title: 'Project not found',
      backTo: '/',
    });
    expect(screen.getByTestId('shell-header')).toBeTruthy();
    expect(screen.getByText('Project not found')).toBeTruthy();
    const back = screen.getByTestId('header-back');
    expect(back.getAttribute('href')).toBe('/');
    expect(screen.getByTestId('phone-menu-button')).toBeTruthy();
    /* The menu offers no link to the project that does not exist. */
    fireEvent.click(screen.getByTestId('phone-menu-button'));
    const panel = screen.getByTestId('phone-menu-panel');
    expect(panel.textContent).not.toContain('00000000');
    expect(panel.textContent).not.toContain('Current project');
  });

  it('titles an unknown route "Not found" instead of the raw path', () => {
    /* Walk-fixes1: the phone header used to print the raw path segment. */
    stubPhone(true);
    renderHeaderWith('/no-such-page', { title: 'Not found', backTo: '/' });
    expect(screen.getByText('Not found')).toBeTruthy();
    expect(screen.getByTestId('header-back').getAttribute('href')).toBe('/');
    expect(screen.queryByText('no-such-page')).toBeNull();
  });
});
