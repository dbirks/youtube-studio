import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';
import type { Card } from '../api/types';
import { CardView } from './CardView';
import { fallbackText, validateCard } from './schemas';

function card(overrides: Partial<Card> & Pick<Card, 'kind'>): Card {
  return {
    id: 'card-1',
    version: 1,
    project_id: null,
    state: 'open',
    payload: {},
    answer: null,
    created_at: '2026-12-16T17:00:00Z',
    ...overrides,
  };
}

describe('validateCard', () => {
  it('accepts a well-formed question card', () => {
    const result = validateCard(
      card({
        kind: 'question',
        payload: {
          prompt: 'INT4 weight-only or W8A8?',
          choices: [
            { id: 'int4', label: 'INT4 weight-only' },
            { id: 'w8a8', label: 'W8A8' },
          ],
          assumption_so_far: 'I started research with INT4 weight-only.',
        },
      }),
    );
    expect(result?.kind).toBe('question');
    if (result?.kind === 'question') {
      expect(result.payload.choices).toHaveLength(2);
      expect(result.payload.blocking).toBe(false);
    }
  });

  it('rejects a question card without choices', () => {
    expect(validateCard(card({ kind: 'question', payload: { prompt: 'Pick one.' } }))).toBeNull();
  });

  it('rejects a card the server already marked invalid', () => {
    expect(
      validateCard(
        card({ kind: 'idea', state: 'invalid', payload: { summary: 'Draft the videos.' } }),
      ),
    ).toBeNull();
  });

  it('rejects an evidence card with an unknown status', () => {
    expect(
      validateCard(card({ kind: 'evidence', payload: { claim: 'x', status: 'guessed' } })),
    ).toBeNull();
  });

  it('accepts change_to_approve with items and kept fields', () => {
    const result = validateCard(
      card({
        kind: 'change_to_approve',
        payload: {
          target: 'Channel',
          summary: 'Append a sources line.',
          items: [
            {
              video: 'Why the KV cache only grows',
              field: 'description',
              before: '…',
              after: '+ Notes',
            },
          ],
          kept_fields: ['title', 'tags'],
          skipped: [],
        },
      }),
    );
    expect(result?.kind).toBe('change_to_approve');
  });

  it('falls back to readable payload text when validation fails', () => {
    const broken = card({ kind: 'question', payload: { prompt: 'Director: compare the orders.' } });
    expect(validateCard(broken)).toBeNull();
    expect(fallbackText(broken)).toContain('compare the orders');
  });

  it('accepts the server fallback shape { text } for a plain-text card', () => {
    /* The server writes { text: string } (services/cards.py degrades to the
     * same shape); a bare string is accepted too. Before the fix the
     * validator only accepted a bare string, so every real fallback card
     * failed validation and rendered "couldn't be displayed". */
    const result = validateCard(
      card({
        kind: 'fallback',
        payload: { text: 'Director: Comparison of the two scene orders is ready.' },
      }),
    );
    expect(result?.kind).toBe('fallback');
    if (result?.kind === 'fallback') {
      expect(result.payload.text).toContain('Comparison of the two scene orders');
    }
    const bareString = 'Plain string.' as unknown as Record<string, unknown>;
    expect(validateCard(card({ kind: 'fallback', payload: bareString }))).not.toBeNull();
    expect(validateCard(card({ kind: 'fallback', payload: { text: '' } }))).toBeNull();
  });
});

describe('CardView', () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

  function renderCard(c: Card) {
    return render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <CardView card={c} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it('renders an invalid card as fallback text with no actions', () => {
    renderCard(card({ kind: 'question', payload: { choices: [] } }));
    expect(screen.getByText("Shown as text: this card couldn't be displayed")).toBeTruthy();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('renders a valid fallback card as plain text, without the warning', () => {
    /* A plain-text announcement is a valid card (contract: fallback = plain
     * text, no actions). Only a card that failed validation gets the
     * "couldn't be displayed" note (usage review 2026-12). */
    renderCard(
      card({
        kind: 'fallback',
        payload: { text: 'Director: Comparison of the two scene orders is ready.' },
      }),
    );
    expect(screen.getByText('Director: Comparison of the two scene orders is ready.')).toBeTruthy();
    expect(screen.queryByText("Shown as text: this card couldn't be displayed")).toBeNull();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('keeps the warning for a card the server marked invalid', () => {
    renderCard(card({ kind: 'fallback', state: 'invalid', payload: { text: 'Broken.' } }));
    expect(screen.getByText("Shown as text: this card couldn't be displayed")).toBeTruthy();
  });

  it('renders choices for a valid question card', () => {
    renderCard(
      card({
        kind: 'question',
        payload: {
          prompt: 'INT4 or W8A8?',
          choices: [
            { id: 'int4', label: 'INT4 weight-only' },
            { id: 'w8a8', label: 'W8A8' },
          ],
        },
      }),
    );
    expect(screen.getByRole('button', { name: 'INT4 weight-only' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Answer by voice' })).toBeTruthy();
  });

  it('does not repeat "Idea from the director" when the idea title matches the eyebrow', () => {
    renderCard(
      card({
        kind: 'idea',
        payload: {
          title: 'Idea from the director',
          summary: 'Why a long prompt delays the first token.',
          source: null,
          brief_ref: 'p4',
        },
      }),
    );
    expect(screen.getAllByText('Idea from the director')).toHaveLength(1);
    expect(screen.getByText('Why a long prompt delays the first token.')).toBeTruthy();
  });
});
