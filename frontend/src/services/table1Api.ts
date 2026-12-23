import { authenticatedFetch } from '../utils/clientAuth';
import type { Table1Request, Table1ResultV1 } from '../types/table1Result';

const API_BASE_URL = ((import.meta.env.VITE_API_BASE_URL as string | undefined) ?? '').replace(/\/$/, '');

export async function getTable1Result(payload: Table1Request, signal?: AbortSignal): Promise<Table1ResultV1> {
  if (!payload.project_id.trim() || !payload.dataset_id.trim() || !payload.file_id.trim()) {
    throw new Error('必须明确选择项目、数据集和文件');
  }
  const response = await authenticatedFetch(
    `${API_BASE_URL}/api/datasets/${encodeURIComponent(payload.dataset_id)}/table1-results`,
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
    throw new Error(typeof detail === 'string' ? detail : detail?.message || body?.code || `Table 1 请求失败 (${response.status})`);
  }
  return response.json() as Promise<Table1ResultV1>;
}
