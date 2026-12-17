/**
 * Typed fetch wrapper for the studio backend.
 *
 * Errors are parsed from the backend contract `{"error": {code, message}}`
 * into an ApiError. Base path is /api; the Vite dev server proxies /api and
 * /healthz to VITE_BACKEND_URL (default http://127.0.0.1:8000).
 */

const BASE_PATH = '/api';

export class ApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly details: unknown;

  constructor(code: string, message: string, status: number, details?: unknown) {
    super(message);
    this.name = 'ApiError';
    this.code = code;
    this.status = status;
    this.details = details;
  }
}

interface ErrorBody {
  error?: { code?: unknown; message?: unknown };
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

async function toApiError(response: Response): Promise<ApiError> {
  let parsed: ErrorBody | null = null;
  try {
    const body: unknown = await response.json();
    if (isObject(body)) parsed = body as ErrorBody;
  } catch {
    parsed = null;
  }
  const error = parsed?.error;
  const code = typeof error?.code === 'string' ? error.code : `http_${response.status}`;
  const message =
    typeof error?.message === 'string' && error.message.length > 0
      ? error.message
      : `Request failed with status ${response.status}`;
  return new ApiError(code, message, response.status, error);
}

export interface ApiRequestInit extends RequestInit {
  /** Query parameters appended to the path. */
  query?: Record<string, string | number | boolean>;
}

/**
 * Perform a request against /api and parse the JSON body.
 * Throws ApiError for non-2xx responses, unparseable bodies and network
 * failures. 204/empty bodies resolve to undefined.
 */
export async function apiRequest<T>(path: string, init: ApiRequestInit = {}): Promise<T> {
  const { query, headers, ...rest } = init;
  const url = new URL(
    `${BASE_PATH}${path.startsWith('/') ? path : `/${path}`}`,
    window.location.origin,
  );
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      url.searchParams.set(key, String(value));
    }
  }

  let response: Response;
  try {
    response = await fetch(url.toString(), {
      ...rest,
      headers: { Accept: 'application/json', ...headers },
    });
  } catch (cause) {
    throw new ApiError('network_error', 'Could not reach the server', 0, cause);
  }

  if (!response.ok) {
    throw await toApiError(response);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  try {
    return (await response.json()) as T;
  } catch {
    throw new ApiError(
      'invalid_json',
      'Server returned a body that is not valid JSON',
      response.status,
    );
  }
}

/** Convenience helpers mirroring the common verbs. */
export function apiGet<T>(path: string, init?: ApiRequestInit): Promise<T> {
  return apiRequest<T>(path, { ...init, method: 'GET' });
}

export function apiPost<T>(path: string, body?: unknown, init?: ApiRequestInit): Promise<T> {
  return apiRequest<T>(path, {
    ...init,
    method: 'POST',
    ...(body === undefined
      ? {}
      : {
          body: JSON.stringify(body),
          headers: { 'Content-Type': 'application/json', ...init?.headers },
        }),
  });
}
