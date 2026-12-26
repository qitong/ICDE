import { authenticatedFetch } from '../utils/clientAuth';
import type { SurvivalRequestV1, SurvivalResultV1 } from '../types/survivalResult';

const API_BASE_URL = ((import.meta.env.VITE_API_BASE_URL as string | undefined) ?? '').replace(/\/$/, '');

export async function getSurvivalResult(
  payload: SurvivalRequestV1,
  signal?: AbortSignal,
): Promise<SurvivalResultV1> {
  if (!payload.project_id.trim() || !payload.dataset_id.trim() || !payload.file_id.trim()) {
    throw new Error('必须明确选择项目、数据集和文件');
  }
  const response = await authenticatedFetch(
    `${API_BASE_URL}/api/datasets/${encodeURIComponent(payload.dataset_id)}/survival-results`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal,
    },
  );
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const detail = body?.detail;
    if (typeof detail === 'string') {
      throw new Error(detail);
    }
    if (Array.isArray(detail) && detail.length > 0) {
      const messages = detail
        .map((item: { msg?: string; loc?: unknown[] }) => item?.msg || JSON.stringify(item))
        .join('; ');
      throw new Error(messages);
    }
    throw new Error(detail?.message || body?.code || `生存分析请求失败 (${response.status})`);
  }
  return response.json() as Promise<SurvivalResultV1>;
}
