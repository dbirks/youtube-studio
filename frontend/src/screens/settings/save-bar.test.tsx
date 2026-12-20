/**
 * Rule 7 save bar (handoff "Phone page rules", screen 25) and the phone
 * settings index (screen 24, rule 8). The bar appears only when the draft
 * differs from what the section loaded with, counts the changed fields,
 * Undo restores the loaded values and Save posts exactly one PUT.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { PhoneSettingsIndex } from './PhoneSettingsIndex';
import { LimitsSection } from './SectionBodies';

const LIMITS_DATA = {
  max_concurrent_tasks: 3,
  max_depth: 2,
  silence_warning_s: 8,
  silence_autopause_s: 30,
  max_chunk_bytes: 26214400,
};

interface FetchLogEntry {
  method: string;
  url: string;
  body?: { data?: Record<string, unknown> };
}

function requestPath(input: RequestInfo | URL): string {
  if (typeof input === 'string') return new URL(input).pathname;
  if (input instanceof URL) return input.pathname;
  return new URL(input.url).pathname;
}

function jsonResponse(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

/**
 * Answers GET/PUT /api/settings/{section} like the backend contract and
 * records every call. `putStatus` drives the failed-save state.
 */
function mockSettingsFetch(putStatus = 200): { log: FetchLogEntry[] } {
  const log: FetchLogEntry[] = [];
  const store = new Map<string, Record<string, unknown>>();
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const path = requestPath(input);
    const method = init?.method ?? 'GET';
    const match = /^\/api\/settings\/([^/]+)$/.exec(path);
    if (match === null) {
      throw new Error(`unexpected fetch ${method} ${path}`);
    }
    const section = match[1] ?? '';
    log.push({
      method,
      url: path,
      body:
        init?.body === undefined
          ? undefined
          : (JSON.parse(String(init.body)) as FetchLogEntry['body']),
    });
    if (method === 'PUT') {
      if (putStatus !== 200) {
        return jsonResponse({ error: { code: 'internal', message: 'down' } }, putStatus);
      }
      const body = JSON.parse(String(init?.body ?? '{}')) as { data?: Record<string, unknown> };
      const current = store.get(section) ?? { section, data: {}, secrets: {}, updated_at: null };
      const merged = {
        ...current,
        data: { ...(current.data as Record<string, unknown>), ...(body.data ?? {}) },
        updated_at: '2026-12-16T18:00:00Z',
      };
      store.set(section, merged);
      return jsonResponse(merged);
    }
    if (section === 'limits') {
      const stored = store.get('limits');
      if (stored !== undefined) return jsonResponse(stored);
      return jsonResponse({
        section,
        data: LIMITS_DATA,
        secrets: {},
        updated_at: '2026-12-15T10:00:00Z',
      });
    }
    return jsonResponse({ section, data: {}, secrets: {}, updated_at: null });
  });
  return { log };
}

function renderWith(ui: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

function inputValue(testid: string): string {
  const element = screen.getByTestId(testid) as HTMLInputElement;
  return element.value;
}

describe('settings save bar (rule 7)', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('has no Save button until something changed, then appears with the change count', async () => {
    mockSettingsFetch();
    renderWith(<LimitsSection />);
    await screen.findByTestId('settings-max-concurrent');
    expect(inputValue('settings-max-concurrent')).toBe('3');
    // No disabled grey Save under the form: the bar is not there at all.
    expect(screen.queryByTestId('settings-save-bar')).toBeNull();

    fireEvent.change(screen.getByTestId('settings-max-concurrent'), { target: { value: '5' } });
    let bar = screen.getByTestId('settings-save-bar');
    expect(within(bar).getByTestId('settings-save-count').textContent).toContain(
      '1 unsaved change',
    );

    fireEvent.change(screen.getByTestId('settings-max-depth'), { target: { value: '4' } });
    bar = screen.getByTestId('settings-save-bar');
    expect(within(bar).getByTestId('settings-save-count').textContent).toContain(
      '2 unsaved changes',
    );
  });

  it('Undo restores the loaded values and hides the bar', async () => {
    mockSettingsFetch();
    renderWith(<LimitsSection />);
    await screen.findByTestId('settings-max-concurrent');
    fireEvent.change(screen.getByTestId('settings-max-concurrent'), { target: { value: '5' } });
    fireEvent.change(screen.getByTestId('settings-max-depth'), { target: { value: '4' } });
    fireEvent.click(screen.getByTestId('settings-save-undo'));
    expect(screen.queryByTestId('settings-save-bar')).toBeNull();
    expect(inputValue('settings-max-concurrent')).toBe('3');
    expect(inputValue('settings-max-depth')).toBe('2');
  });

  it('Save posts once, hides the bar and says Saved', async () => {
    const { log } = mockSettingsFetch();
    renderWith(<LimitsSection />);
    await screen.findByTestId('settings-max-concurrent');
    fireEvent.change(screen.getByTestId('settings-max-concurrent'), { target: { value: '5' } });
    fireEvent.click(screen.getByTestId('settings-save'));

    await waitFor(() => {
      expect(log.filter((entry) => entry.method === 'PUT')).toHaveLength(1);
    });
    const put = log.find((entry) => entry.method === 'PUT');
    expect(put?.url).toBe('/api/settings/limits');
    expect(put?.body?.data).toMatchObject({ max_concurrent_tasks: 5 });
    await screen.findByTestId('settings-save-note');
    await waitFor(() => {
      expect(screen.queryByTestId('settings-save-bar')).toBeNull();
    });
  });

  it('a failed save keeps the bar and reports the error', async () => {
    mockSettingsFetch(500);
    renderWith(<LimitsSection />);
    await screen.findByTestId('settings-max-concurrent');
    fireEvent.change(screen.getByTestId('settings-max-concurrent'), { target: { value: '5' } });
    fireEvent.click(screen.getByTestId('settings-save'));
    const error = await screen.findByTestId('settings-save-error');
    expect(error.textContent).toContain('down');
    // The draft is untouched: the bar stays so Save can be retried.
    expect(inputValue('settings-max-concurrent')).toBe('5');
    expect(screen.getByTestId('settings-save-bar')).toBeTruthy();
  });
});

describe('phone settings index (screen 24)', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  function mockIndexFetch(): void {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = requestPath(input);
      if (path === '/api/guidance') {
        return jsonResponse({
          current: { id: 'g7', version: 7 },
          versions: [],
          proposals: [],
        });
      }
      const section = path.replace('/api/settings/', '');
      const data: Record<string, Record<string, unknown>> = {
        voices: { default_voice: 'af_heart' },
        proactive: { enabled: false, cadence_minutes: 60 },
        models: { inference_base_url: 'http://127.0.0.1:8080/v1' },
        limits: { max_concurrent_tasks: 3 },
        channel: { channel_id: '', channel_title: '' },
      };
      const values = data[section];
      if (values === undefined) throw new Error(`unexpected fetch ${path}`);
      return jsonResponse({ section, data: values, secrets: {}, updated_at: null });
    });
  }

  it('lists the six sections in three groups with their current values', async () => {
    mockIndexFetch();
    renderWith(<PhoneSettingsIndex />);

    for (const label of ['Making videos', 'Machines', 'Publishing']) {
      expect(screen.getByText(label)).toBeTruthy();
    }
    for (const slug of ['voices', 'guidance', 'proactive', 'models', 'limits', 'channel']) {
      expect(screen.getByTestId(`settings-index-row-${slug}`)).toBeTruthy();
    }
    const expectations: [string, string][] = [
      ['voices', 'af_heart'],
      ['guidance', 'v7'],
      ['proactive', 'ask first'],
      ['models', 'local'],
      ['limits', '3 at once'],
      ['channel', 'not connected'],
    ];
    for (const [slug, value] of expectations) {
      const element = screen.getByTestId(`settings-index-value-${slug}`);
      await waitFor(() => {
        expect(element.textContent).toBe(value);
      });
    }
  });

  it('uses needs-you colour only for the channel that needs the owner (rule 8)', async () => {
    mockIndexFetch();
    renderWith(<PhoneSettingsIndex />);
    const channel = await screen.findByTestId('settings-index-value-channel');
    await waitFor(() => {
      expect(channel.className).toContain('settings-index__value--needs-you');
    });
    expect(screen.getByTestId('settings-index-value-voices').className).not.toContain('needs-you');
    expect(screen.getByTestId('settings-index-value-limits').className).not.toContain('needs-you');
  });
});
