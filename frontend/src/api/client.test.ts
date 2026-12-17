import { describe, expect, it, vi } from 'vitest';
import { ApiError, apiGet, apiPost, apiRequest } from './client';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

type FetchLike = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

function stubFetch(impl: FetchLike) {
  const fetchMock = vi.fn(impl);
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

describe('apiRequest', () => {
  it('requests under /api and parses JSON', async () => {
    const fetchMock = stubFetch(async () => jsonResponse({ ok: true }));

    const result = await apiRequest<{ ok: boolean }>('/health');

    expect(result).toEqual({ ok: true });
    const url = String(fetchMock.mock.calls[0]?.[0]);
    expect(url).toContain('/api/health');
  });

  it('appends query parameters', async () => {
    const fetchMock = stubFetch(async () => jsonResponse({}));

    await apiGet('/tasks', { query: { state: 'running', limit: 5 } });

    const url = String(fetchMock.mock.calls[0]?.[0]);
    expect(url).toContain('state=running');
    expect(url).toContain('limit=5');
  });

  it('parses {"error":{code,message}} into ApiError', async () => {
    stubFetch(async () =>
      jsonResponse({ error: { code: 'not_found', message: 'No such project' } }, 404),
    );

    const error = await apiRequest('/projects/missing').catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).code).toBe('not_found');
    expect((error as ApiError).message).toBe('No such project');
    expect((error as ApiError).status).toBe(404);
  });

  it('falls back to http_<status> when the body is not the error contract', async () => {
    stubFetch(async () => new Response('boom', { status: 500 }));

    const error = await apiRequest('/x').catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).code).toBe('http_500');
    expect((error as ApiError).status).toBe(500);
  });

  it('wraps network failures', async () => {
    stubFetch(async () => {
      throw new TypeError('Failed to fetch');
    });

    const error = await apiRequest('/x').catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).code).toBe('network_error');
  });

  it('resolves undefined for 204', async () => {
    stubFetch(async () => new Response(null, { status: 204 }));
    await expect(apiRequest('/tasks/t1', { method: 'DELETE' })).resolves.toBeUndefined();
  });

  it('apiPost sends a JSON body', async () => {
    const fetchMock = stubFetch(async () => jsonResponse({ id: 't2' }));

    await apiPost<{ id: string }>('/tasks', { goal: 'render' });

    const init = fetchMock.mock.calls[0]?.[1];
    expect(init?.method).toBe('POST');
    expect(init?.body).toBe(JSON.stringify({ goal: 'render' }));
  });
});
