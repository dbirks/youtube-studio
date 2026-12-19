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
  it('gives Library a back link to Home and a menu with Home, Library, Settings', () => {
    stubPhone(true);
    renderHeader('/library');
    const back = screen.getByTestId('header-back');
    expect(back.getAttribute('href')).toBe('/');
    fireEvent.click(screen.getByTestId('phone-menu-button'));
    const panel = screen.getByTestId('phone-menu-panel');
    expect(panel.textContent).toContain('Home');
    expect(panel.textContent).toContain('Library');
    expect(panel.textContent).toContain('Settings');
    expect(panel.querySelectorAll('a').length).toBe(3);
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

  it('shows the menu on phone Home too', () => {
    stubPhone(true);
    renderHeader('/');
    expect(screen.getByTestId('phone-menu-button')).toBeTruthy();
  });
});
