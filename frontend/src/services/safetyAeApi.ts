import type { SafetyAeRequest, SafetyAeSummary } from '../types/safetyAe';
import { authenticatedFetch } from '../utils/clientAuth';

const API_BASE = ((import.meta.env.VITE_API_BASE_URL as string | undefined) ?? '').replace(/\/$/, '');

async function readResponse<T>(response: Response): Promise<T> {
  if (response.ok) return response.json() as Promise<T>;
  const detail = (await response.json().catch(() => ({}))).detail;
  const message = Array.isArray(detail) ? detail[0]?.msg : detail?.message;
  throw new Error(typeof detail === 'string' ? detail : message || `Safety AE 请求失败 (${response.status})`);
}

export async function getSafetyAeColumns(projectId: string, datasetId: string, fileId: string, signal: AbortSignal) {
  const params = new URLSearchParams({ project_id: projectId, file_id: fileId });
  return readResponse<string[]>(await authenticatedFetch(
    `${API_BASE}/api/datasets/${encodeURIComponent(datasetId)}/safety-ae-columns?${params}`, { signal },
  ));
}

export async function getSafetyAeSummary(
  projectId: string, datasetId: string, payload: SafetyAeRequest, signal: AbortSignal,
) {
  const params = new URLSearchParams({ project_id: projectId });
  return readResponse<SafetyAeSummary>(await authenticatedFetch(
    `${API_BASE}/api/datasets/${encodeURIComponent(datasetId)}/safety-ae-summary?${params}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal,
    },
  ));
}
