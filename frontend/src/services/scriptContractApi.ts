/**
 * Read-only C23 script contract inspection client.
 * Uses shared trial/basic auth helpers and never writes script metadata.
 */
import { authenticatedFetch, buildAuthenticatedRequestInit } from '../utils/clientAuth';
import type { ScriptContractInspection } from '../utils/scriptRevisions';

const API_BASE_URL = (
  (typeof import.meta !== 'undefined' &&
  (import.meta as ImportMeta & { env?: { VITE_API_BASE_URL?: string } }).env?.VITE_API_BASE_URL) ||
  ''
).replace(/\/$/, '');

export class ScriptContractApiError extends Error {
  status: number;
  code?: string;

  constructor(status: number, message: string, code?: string) {
    super(message);
    this.name = 'ScriptContractApiError';
    this.status = status;
    this.code = code;
  }
}

/**
 * Compatibility helper matching the C23 fetch contract: attach trial auth headers
 * without mutating caller-supplied Authorization.
 */
export function buildClientAuthHeaders(headersInit?: HeadersInit): HeadersInit {
  const init = buildAuthenticatedRequestInit({ headers: headersInit });
  return init.headers ?? {};
}

function formatHttpErrorMessage(status: number, errorData: Record<string, unknown>): string {
  const detail = errorData.detail;
  if (typeof detail === 'string' && detail.trim()) {
    return detail;
  }
  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0] as Record<string, unknown>;
    if (first && typeof first.msg === 'string') {
      return first.msg;
    }
  }
  if (detail && typeof detail === 'object') {
    const obj = detail as Record<string, unknown>;
    if (typeof obj.message === 'string') {
      return obj.message;
    }
  }
  return `HTTP error ${status}`;
}

async function parseError(response: Response): Promise<ScriptContractApiError> {
  const errorData = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  const detailObj =
    errorData.detail && typeof errorData.detail === 'object' && !Array.isArray(errorData.detail)
      ? (errorData.detail as Record<string, unknown>)
      : undefined;
  const code =
    typeof errorData.code === 'string'
      ? errorData.code
      : detailObj && typeof detailObj.code === 'string'
        ? detailObj.code
        : undefined;
  return new ScriptContractApiError(
    response.status,
    formatHttpErrorMessage(response.status, errorData),
    code
  );
}

export async function fetchScriptContractInspection(
  scriptId: string,
  projectId: string,
  options?: {
    revisionNumber?: number | null;
    signal?: AbortSignal;
  }
): Promise<ScriptContractInspection> {
  const scopedProjectId = (projectId ?? '').trim();
  if (!scopedProjectId) {
    throw new ScriptContractApiError(422, 'PROJECT_SCOPE_REQUIRED: Explicit project_id is required');
  }
  const params = new URLSearchParams({ project_id: scopedProjectId });
  if (typeof options?.revisionNumber === 'number' && options.revisionNumber >= 1) {
    params.set('revision_number', String(Math.trunc(options.revisionNumber)));
  }
  const response = await authenticatedFetch(
    `${API_BASE_URL}/api/scripts/${encodeURIComponent(scriptId)}/contract-inspection?${params.toString()}`,
    {
      method: 'GET',
      signal: options?.signal,
      headers: buildClientAuthHeaders(),
    }
  );
  if (!response.ok) {
    throw await parseError(response);
  }
  return (await response.json()) as ScriptContractInspection;
}
