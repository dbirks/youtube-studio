/**
 * A small, safe Markdown renderer for task findings ("Show all"). Exactly
 * these elements: headings (#..######), lists (-, *, +, 1.), bold,
 * emphasis, inline code, fenced code blocks and links. Rendering builds
 * React elements — never innerHTML, so no HTML from the text can run.
 * Links only ever point at http(s) URLs; anything else stays plain text.
 * The project has no Markdown dependency, so this is the small renderer the
 * usage review asked for.
 */

import type { ReactNode } from 'react';

const SAFE_URL = /^https?:\/\//i;

/** Heading levels map into h3–h6 so they sit under the page's section labels. */
function headingTag(level: number): 'h3' | 'h4' | 'h5' | 'h6' {
  const clamped = Math.min(6, Math.max(3, level + 2));
  return `h${clamped}` as 'h3' | 'h4' | 'h5' | 'h6';
}

/** One inline token found by renderInline's scanner. */
interface InlineToken {
  kind: 'bold' | 'emphasis' | 'code' | 'link';
  text: string;
  url?: string;
}

const INLINE_PATTERN = /(\*\*([^*]+)\*\*)|(\*([^*]+)\*)|(`([^`]+)`)|(\[([^\]]*)\]\(([^)\s]+)\))/g;

/** Scan one line into plain text and inline tokens. */
function scanInline(text: string): { plain: string; tokens: InlineToken[] } {
  const plain: string[] = [];
  const tokens: InlineToken[] = [];
  let last = 0;
  INLINE_PATTERN.lastIndex = 0;
  let match = INLINE_PATTERN.exec(text);
  while (match !== null) {
    const at = match.index;
    const whole = match[0];
    if (at > last) plain.push(text.slice(last, at));
    if (match[2] !== undefined) tokens.push({ kind: 'bold', text: match[2] });
    else if (match[4] !== undefined) tokens.push({ kind: 'emphasis', text: match[4] });
    else if (match[6] !== undefined) tokens.push({ kind: 'code', text: match[6] });
    else tokens.push({ kind: 'link', text: match[8] ?? '', url: match[9] ?? '' });
    last = at + whole.length;
    match = INLINE_PATTERN.exec(text);
  }
  if (last < text.length) plain.push(text.slice(last));
  return { plain: plain.join('\u0000'), tokens };
}

/** Inline Markdown to React nodes: bold, emphasis, code and safe links. */
export function renderInline(text: string, keyBase: string): ReactNode[] {
  const { plain, tokens } = scanInline(text);
  const chunks = plain.split('\u0000');
  const nodes: ReactNode[] = [];
  for (let i = 0; i < tokens.length; i += 1) {
    const token = tokens[i];
    const chunk = chunks[i] ?? '';
    if (chunk !== '') nodes.push(chunk);
    const key = `${keyBase}-${i}`;
    if (token === undefined) continue;
    if (token.kind === 'bold')
      nodes.push(<strong key={key}>{renderInline(token.text, key)}</strong>);
    else if (token.kind === 'emphasis')
      nodes.push(<em key={key}>{renderInline(token.text, key)}</em>);
    else if (token.kind === 'code') nodes.push(<code key={key}>{token.text}</code>);
    else {
      const url = token.url ?? '';
      nodes.push(
        SAFE_URL.test(url) ? (
          <a key={key} href={url} target="_blank" rel="noreferrer">
            {renderInline(token.text, key)}
          </a>
        ) : (
          token.text
        ),
      );
    }
  }
  const tail = chunks[tokens.length] ?? '';
  if (tail !== '') nodes.push(tail);
  return nodes;
}

interface ListBlock {
  ordered: boolean;
  items: string[];
}

const UNORDERED_MARKER = /^\s*[-*+]\s+/;
const ORDERED_MARKER = /^\s*\d+[.)]\s+/;

function isListItem(line: string): boolean {
  return UNORDERED_MARKER.test(line) || ORDERED_MARKER.test(line.replace(/^\s+/, ''));
}

function listMarker(line: string): RegExp {
  return UNORDERED_MARKER.test(line) ? UNORDERED_MARKER : ORDERED_MARKER;
}

/** Consecutive list lines at *start*, or null. */
function readList(lines: string[], start: number): { block: ListBlock; next: number } | null {
  const first = lines[start];
  if (first === undefined || !isListItem(first)) return null;
  const ordered = ORDERED_MARKER.test(first.replace(/^\s+/, ''));
  const items: string[] = [];
  let next = start;
  while (next < lines.length) {
    const line = lines[next];
    if (line === undefined || !isListItem(line)) break;
    const marker = listMarker(line);
    items.push(line.replace(marker, ''));
    next += 1;
    // A following indented continuation line joins the item's text.
    while (next < lines.length) {
      const continuation = lines[next];
      if (
        continuation === undefined ||
        !/^\s{2,}\S/.test(continuation) ||
        isListItem(continuation)
      ) {
        break;
      }
      const lastItem = items[items.length - 1];
      if (lastItem !== undefined) items[items.length - 1] = `${lastItem} ${continuation.trim()}`;
      next += 1;
    }
  }
  return { block: { ordered, items }, next };
}

const FENCE = /^\s*(```|~~~)/;
const FENCE_END = /^\s*(```|~~~)\s*$/;
const HEADING = /^\s*(#{1,6})\s+(.*)$/;
const RULE = /^(-{3,}|\*{3,}|_{3,})\s*$/;

/** The whole finding, rendered safely. */
export function Markdown({ text }: { text: string }) {
  const lines = text.split(/\r?\n/);
  const blocks: ReactNode[] = [];
  let key = 0;
  let i = 0;
  while (i < lines.length) {
    const line = lines[i] ?? '';
    const trimmed = line.trim();
    if (FENCE.test(line)) {
      // Fenced code block: everything until the closing fence, verbatim.
      const code: string[] = [];
      i += 1;
      while (i < lines.length && !FENCE_END.test(lines[i] ?? '')) {
        code.push(lines[i] ?? '');
        i += 1;
      }
      i += 1; // the closing fence, if any
      blocks.push(
        <pre key={`b${key}`} data-testid="md-code">
          <code>{code.join('\n')}</code>
        </pre>,
      );
      key += 1;
      continue;
    }
    const heading = line.match(HEADING);
    if (heading !== null) {
      const Tag = headingTag((heading[1] ?? '#').length);
      blocks.push(<Tag key={`b${key}`}>{renderInline(heading[2] ?? '', `b${key}`)}</Tag>);
      key += 1;
      i += 1;
      continue;
    }
    if (RULE.test(trimmed)) {
      blocks.push(<hr key={`b${key}`} />);
      key += 1;
      i += 1;
      continue;
    }
    if (trimmed === '') {
      i += 1;
      continue;
    }
    const list = readList(lines, i);
    if (list !== null) {
      const { block, next } = list;
      const items = block.items.map((item, itemIndex) => (
        // Static Markdown text: the list never reorders, so the index is
        // a stable key.
        // biome-ignore lint/suspicious/noArrayIndexKey: static list, no reorder
        <li key={`li${itemIndex}`}>{renderInline(item, `b${key}-${itemIndex}`)}</li>
      ));
      blocks.push(
        block.ordered ? <ol key={`b${key}`}>{items}</ol> : <ul key={`b${key}`}>{items}</ul>,
      );
      key += 1;
      i = next;
      continue;
    }
    // Paragraph: consecutive plain and quote lines (a "> " keeps its words).
    const paragraph: string[] = [];
    while (i < lines.length) {
      const current = lines[i] ?? '';
      if (
        current.trim() === '' ||
        HEADING.test(current) ||
        FENCE.test(current) ||
        RULE.test(current.trim()) ||
        readList(lines, i) !== null
      ) {
        break;
      }
      paragraph.push(current.replace(/^\s*>\s?/, ''));
      i += 1;
    }
    blocks.push(<p key={`b${key}`}>{renderInline(paragraph.join(' '), `b${key}`)}</p>);
    key += 1;
  }
  return <div className="research__markdown">{blocks}</div>;
}
