/**
 * The safe Markdown renderer behind "Show all": exactly headings, lists,
 * bold, emphasis, code and http(s) links; never HTML from the text.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Markdown } from './Markdown';

describe('Markdown', () => {
  it('renders headings, lists, bold, code and links', () => {
    const { container } = render(
      <Markdown
        text={[
          '## Final summary',
          '',
          '**Newest official release** is the flagship.',
          '',
          '- 4-bit fits a 24 GB card.',
          '- 8-bit needs 48 GB.',
          '',
          'See [the demo](https://example.org/demo) with `n_embed / n_head`.',
        ].join('\n')}
      />,
    );
    expect(container.querySelector('h4')?.textContent).toBe('Final summary');
    expect(container.querySelector('strong')?.textContent).toBe('Newest official release');
    expect(container.querySelectorAll('ul li')).toHaveLength(2);
    const link = container.querySelector('a');
    expect(link?.getAttribute('href')).toBe('https://example.org/demo');
    expect(link?.getAttribute('target')).toBe('_blank');
    expect(link?.getAttribute('rel')).toBe('noreferrer');
    expect(container.querySelector('code')?.textContent).toBe('n_embed / n_head');
  });

  it('never renders HTML from the text', () => {
    const { container } = render(
      <Markdown text={'<script>alert(1)</script>\n\n<img src=x onerror=alert(1)>'} />,
    );
    expect(container.querySelector('script')).toBeNull();
    expect(container.querySelector('img')).toBeNull();
    expect(container.textContent).toContain('<script>alert(1)</script>');
  });

  it('links only http(s): other URLs stay plain text', () => {
    const { container } = render(
      <Markdown text={'[danger](javascript:alert(1)) and [ok](https://x.test)'} />,
    );
    const links = container.querySelectorAll('a');
    expect(links).toHaveLength(1);
    expect(links[0]?.getAttribute('href')).toBe('https://x.test');
    expect(container.textContent).toContain('danger');
  });

  it('renders fenced code blocks verbatim', () => {
    const { container } = render(<Markdown text={'```\nconfig = {\n  "heads": 8,\n}\n```\n'} />);
    const pre = container.querySelector('pre code');
    expect(pre?.textContent).toBe('config = {\n  "heads": 8,\n}');
  });

  it('renders ordered lists', () => {
    const { container } = render(<Markdown text={'1. First.\n2. Second.'} />);
    expect(container.querySelector('ol li')).not.toBeNull();
    expect(container.querySelectorAll('ol li')).toHaveLength(2);
  });

  it('says something when asked for the whole finding', () => {
    render(<Markdown text="A plain paragraph." />);
    expect(screen.getByText('A plain paragraph.')).not.toBeNull();
  });
});
