import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';
import { Shell } from './Shell';

function renderShell(initialEntry = '/') {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Shell>
        <p>content</p>
      </Shell>
    </MemoryRouter>,
  );
}

describe('Shell', () => {
  it('renders header, side menu, main and panel slot', () => {
    renderShell();
    expect(screen.getByTestId('shell-header')).toBeTruthy();
    expect(screen.getByTestId('shell-side')).toBeTruthy();
    expect(screen.getByTestId('shell-main')).toBeTruthy();
    expect(screen.getByTestId('shell-panel')).toBeTruthy();
  });

  it('shows the empty Active list without inventing projects', () => {
    renderShell();
    expect(screen.getByText('No active projects yet.')).toBeTruthy();
    expect(screen.queryByText(/tasks running/)).toBeNull();
  });

  it('renders the STUDIO wordmark and search link', () => {
    renderShell();
    expect(screen.getByText('STUDIO')).toBeTruthy();
    expect(screen.getByLabelText('Search').tagName).toBe('A');
  });

  it('builds breadcrumbs from the path', () => {
    renderShell('/projects/p1/review');
    const nav = screen.getByLabelText('Breadcrumb');
    expect(nav.textContent).toContain('Projects');
    expect(nav.textContent).toContain('Review');
  });

  it('names settings sections by their menu label, not the slug', () => {
    /* "Settings › Guidance", never "Settings › guidance" (usage review
     * 2026-12); every section is named, and the phone title uses the same
     * crumb label. */
    renderShell('/settings/guidance');
    const nav = screen.getByLabelText('Breadcrumb');
    expect(nav.textContent).toContain('Settings');
    expect(nav.textContent).toContain('Guidance');
    expect(nav.textContent).not.toContain('guidance');
  });

  it('names every settings section in the breadcrumb', () => {
    for (const section of [
      ['voices', 'Voices'],
      ['models', 'Models and endpoints'],
      ['guidance', 'Guidance'],
      ['proactive', 'Proactive work'],
      ['limits', 'Limits and queues'],
      ['channel', 'YouTube channel'],
    ] as const) {
      const { unmount } = renderShell(`/settings/${section[0]}`);
      const nav = screen.getByLabelText('Breadcrumb');
      expect(nav.textContent).toContain(section[1]);
      unmount();
    }
  });

  it('opens the shortcuts overlay with the ? button', async () => {
    renderShell();
    const user = await import('@testing-library/user-event');
    await user.default.click(screen.getByLabelText('Keyboard shortcuts'));
    expect(screen.getByRole('dialog', { name: 'Keyboard shortcuts' })).toBeTruthy();
  });

  function navLink(label: string): HTMLAnchorElement | undefined {
    const side = screen.getByTestId('shell-side');
    return Array.from(side.querySelectorAll('a')).find(
      (link) => link.textContent?.startsWith(label) === true,
    ) as HTMLAnchorElement | undefined;
  }

  it('marks Publishing, not Projects, on a revision publish page (handoff 06)', () => {
    /* Canvas R2-publish imports the nav with active="Publishing": a
       revision's publish page belongs to Publishing in the menu, while
       "Projects" stays highlighted on the other project pages. */
    renderShell('/projects/p1/publish');
    expect(navLink('Publishing')?.className).toContain('active');
    expect(navLink('Publishing')?.getAttribute('aria-current')).toBe('page');
    expect(navLink('Projects')?.className).not.toContain('active');
  });

  it('still marks Projects on the other project pages and on /publishing marks Publishing', () => {
    const { unmount } = renderShell('/projects/p1/review');
    expect(navLink('Projects')?.className).toContain('active');
    expect(navLink('Publishing')?.className).not.toContain('active');
    unmount();

    renderShell('/publishing');
    expect(navLink('Publishing')?.className).toContain('active');
    expect(navLink('Projects')?.className).not.toContain('active');
  });
});
