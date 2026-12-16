/**
 * Centralized client authentication token management & shared `authenticatedFetch`
 * helper for ICDE token-only trial mode (`ICDE_TRIAL_MODE=1`) and HTTP Basic Auth.
 *
 * - Never hardcodes or logs secrets.
 * - Resolves Bearer token in priority order:
 *   1. Explicit programmatic token configured via `setTrialAuthToken(token)`
 *   2. Browser `sessionStorage.getItem('icde_auth_token')` (when available)
 *   3. Optional build/runtime environment token registered via `configureEnvTrialAuthToken`
 * - Always defaults `credentials` to `'same-origin'` and omits `Authorization`
 *   when no token is configured so standard browser HTTP Basic Auth works seamlessly.
 */

export const TRIAL_AUTH_SESSION_STORAGE_KEY = 'icde_auth_token';

let inMemoryTrialAuthToken: string | null = null;
let envFallbackTrialAuthToken: string | null = null;
let envTokenSuppressedByClear = false;

function normalizeToken(raw: string | null | undefined): string | null {
  if (typeof raw !== 'string') {
    return null;
  }
  const trimmed = raw.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function readSessionStorageTrialToken(): string | null {
  try {
    const storage =
      typeof globalThis !== 'undefined' && 'sessionStorage' in globalThis
        ? (globalThis as { sessionStorage?: Storage }).sessionStorage
        : undefined;
    if (!storage) {
      return null;
    }
    return normalizeToken(storage.getItem(TRIAL_AUTH_SESSION_STORAGE_KEY));
  } catch {
    return null;
  }
}

function clearSessionStorageTrialToken(): void {
  try {
    const storage =
      typeof globalThis !== 'undefined' && 'sessionStorage' in globalThis
        ? (globalThis as { sessionStorage?: Storage }).sessionStorage
        : undefined;
    storage?.removeItem(TRIAL_AUTH_SESSION_STORAGE_KEY);
  } catch {
    // Ignore storage access errors in restricted/non-browser environments.
  }
}

/**
 * Register optional environment-provided default token (`import.meta.env.VITE_ICDE_AUTH_TOKEN`).
 */
export function configureEnvTrialAuthToken(rawEnvToken: string | null | undefined): void {
  envFallbackTrialAuthToken = normalizeToken(rawEnvToken);
}

/**
 * Configure or clear the client Bearer token for `ICDE_TRIAL_MODE=1` requests.
 * Passing `null` or empty/whitespace string clears the in-memory token and any
 * persisted `sessionStorage` entry under `icde_auth_token`.
 */
export function setTrialAuthToken(token: string | null): void {
  const normalized = normalizeToken(token);
  if (normalized !== null) {
    inMemoryTrialAuthToken = normalized;
    envTokenSuppressedByClear = false;
  } else {
    inMemoryTrialAuthToken = null;
    envTokenSuppressedByClear = true;
    clearSessionStorageTrialToken();
  }
}

/**
 * Return the active Bearer token if configured, or `null` when running unauthenticated
 * or under browser-managed HTTP Basic Auth.
 */
export function getTrialAuthToken(): string | null {
  if (inMemoryTrialAuthToken !== null) {
    return inMemoryTrialAuthToken;
  }
  const sessionToken = readSessionStorageTrialToken();
  if (sessionToken !== null) {
    return sessionToken;
  }
  if (!envTokenSuppressedByClear && envFallbackTrialAuthToken !== null) {
    return envFallbackTrialAuthToken;
  }
  return null;
}

function normalizeHeadersRecord(headersInit?: HeadersInit): Record<string, string> {
  const out: Record<string, string> = {};
  if (!headersInit) {
    return out;
  }
  if (typeof Headers !== 'undefined' && headersInit instanceof Headers) {
    headersInit.forEach((value, key) => {
      out[key] = value;
    });
    return out;
  }
  if (Array.isArray(headersInit)) {
    for (const entry of headersInit) {
      if (Array.isArray(entry) && entry.length >= 2) {
        out[String(entry[0])] = String(entry[1]);
      }
    }
    return out;
  }
  for (const [key, value] of Object.entries(headersInit as Record<string, string>)) {
    if (value !== undefined) {
      out[key] = String(value);
    }
  }
  return out;
}

/**
 * Build a normalized `RequestInit` merging `credentials: 'same-origin'` and
 * `Authorization: Bearer <token>` (only when a trial token is configured and the caller
 * did not supply an explicit `Authorization` header).
 */
export function buildAuthenticatedRequestInit(init?: RequestInit): RequestInit {
  const mergedHeaders = normalizeHeadersRecord(init?.headers);
  const hasExplicitAuthorization = Object.keys(mergedHeaders).some(
    (key) => key.toLowerCase() === 'authorization'
  );

  const token = getTrialAuthToken();
  if (!hasExplicitAuthorization && token !== null) {
    mergedHeaders.Authorization = `Bearer ${token}`;
  }

  const nextInit: RequestInit = {
    ...init,
    credentials: init?.credentials ?? 'same-origin',
  };

  if (Object.keys(mergedHeaders).length > 0) {
    nextInit.headers = mergedHeaders;
  } else {
    delete nextInit.headers;
  }

  return nextInit;
}

/**
 * Shared authenticated `fetch` wrapper used across 100% of `api.ts` endpoints
 * (JSON REST, multipart uploads, SSE chat streaming, and raw `Blob` file downloads).
 */
export async function authenticatedFetch(
  input: RequestInfo | URL,
  init?: RequestInit,
  fetchImpl?: typeof fetch
): Promise<Response> {
  const targetFetch = fetchImpl ?? globalThis.fetch;
  const finalInit = buildAuthenticatedRequestInit(init);
  return targetFetch(input, finalInit);
}
