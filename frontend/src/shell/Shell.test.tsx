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

  it('opens the shortcuts overlay with the ? button', async () => {
    renderShell();
    const user = await import('@testing-library/user-event');
    await user.default.click(screen.getByLabelText('Keyboard shortcuts'));
    expect(screen.getByRole('dialog', { name: 'Keyboard shortcuts' })).toBeTruthy();
  });
});
