import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { Banner } from './Banner';
import { Button } from './Button';
import { Card } from './Card';
import { Chip } from './Chip';
import { MicButton } from './MicButton';
import { ProgressBar } from './ProgressBar';
import { ProjectNotFound } from './ProjectNotFound';
import { Sheet } from './Sheet';
import { Tag } from './Tag';

describe('Button', () => {
  it('renders a real button with variant classes', () => {
    render(<Button variant="primary">Watch latest</Button>);
    const button = screen.getByRole('button', { name: 'Watch latest' });
    expect(button.tagName).toBe('BUTTON');
    expect(button.className).toContain('btn--primary');
  });

  it('renders a real link when href is given', () => {
    render(<Button href="/library">Library</Button>);
    const link = screen.getByRole('link', { name: 'Library' });
    expect(link.tagName).toBe('A');
    expect(link.getAttribute('href')).toBe('/library');
  });

  it('supports the disabled state', () => {
    render(<Button disabled>Save</Button>);
    expect(screen.getByRole('button', { name: 'Save' }).hasAttribute('disabled')).toBe(true);
  });

  it('fires click handlers', async () => {
    const onClick = vi.fn();
    render(<Button onClick={onClick}>Go</Button>);
    const user = await import('@testing-library/user-event');
    await user.default.click(screen.getByRole('button', { name: 'Go' }));
    expect(onClick).toHaveBeenCalledOnce();
  });
});

describe('Chip', () => {
  it('renders a span when not interactive and a button when clickable', () => {
    render(
      <>
        <Chip>Bytes per token · 0:41</Chip>
        <Chip onClick={() => {}}>Filter</Chip>
      </>,
    );
    expect(screen.getByText('Bytes per token · 0:41').tagName).toBe('SPAN');
    expect(screen.getByRole('button', { name: 'Filter' }).tagName).toBe('BUTTON');
  });
});

describe('Tag', () => {
  it('renders source and assumed kinds', () => {
    render(
      <>
        <Tag kind="source" />
        <Tag kind="assumed">Assumed</Tag>
      </>,
    );
    expect(screen.getByText('source').className).toContain('tag--source');
    expect(screen.getByText('Assumed').className).toContain('tag--assumed');
  });
});

describe('MicButton', () => {
  it('sizes 56/64/80 and announces recording state', () => {
    render(<MicButton size={80} recording />);
    const button = screen.getByRole('button', { name: 'Stop recording' });
    expect(button.className).toContain('mic--80');
    expect(button.getAttribute('aria-pressed')).toBe('true');
  });
});

describe('ProgressBar', () => {
  it('clamps and exposes progressbar semantics', () => {
    render(<ProgressBar value={140} label="Render progress" />);
    const bar = screen.getByRole('progressbar', { name: 'Render progress' });
    expect(bar.getAttribute('aria-valuenow')).toBe('100');
  });
});

describe('Banner', () => {
  it('announces itself as status', () => {
    render(<Banner title="I'm not hearing anything">Check the microphone.</Banner>);
    expect(screen.getByRole('status').textContent).toContain("I'm not hearing anything");
  });
});

describe('Card', () => {
  it('supports the emphasised border', () => {
    render(<Card emphasised>Ready for you</Card>);
    expect(screen.getByText('Ready for you').className).toContain('card--emphasised');
  });
});

describe('Sheet', () => {
  it('renders nothing when closed and a dialog when open', () => {
    const { rerender } = render(
      <Sheet open={false} onClose={() => {}}>
        body
      </Sheet>,
    );
    expect(screen.queryByRole('dialog')).toBeNull();
    rerender(
      <Sheet open onClose={() => {}} title="Context">
        body
      </Sheet>,
    );
    expect(screen.getByRole('dialog', { name: 'Context' })).toBeTruthy();
  });
});

/* Walk-fixes1: the phone review route's not-found state raises the phone
 * header itself, so the body skips its heading there (phone rule 1). */
describe('ProjectNotFound', () => {
  it('shows the heading and the library link by default', () => {
    render(<ProjectNotFound />);
    expect(screen.getByRole('heading', { name: 'Project not found' })).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Go to Library' }).getAttribute('href')).toBe(
      '/library',
    );
  });

  it('skips the heading when the header already carries the title', () => {
    render(<ProjectNotFound hideHeading />);
    expect(screen.queryByRole('heading')).toBeNull();
    expect(screen.getByTestId('project-not-found').textContent).toContain(
      'The link may be old, or the project was removed.',
    );
  });
});
