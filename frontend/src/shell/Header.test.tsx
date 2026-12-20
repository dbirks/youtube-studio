import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';
import { breadcrumbsFor, Header } from './Header';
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
});
