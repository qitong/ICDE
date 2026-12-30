import { authenticatedFetch } from '../utils/clientAuth';

export interface QualityGateRequest {
  file_id?: string;
  key_columns?: string[];
  date_order_rules?: Array<{ start_col: string; end_col: string }>;
  numeric_range_rules?: Array<{ column: string; min?: number; max?: number }>;
}

export interface QualityCheck {
  rule_id: string;
  dimension: 'conformance' | 'completeness' | 'plausibility';
  status: 'passed' | 'warning' | 'failed' | 'not_configured';
  column: string | null;
  related_column: string | null;
  checked_count: number;
  violation_count: number;
  missing_count: number;
  missing_rate: number | null;
  null_count: number;
  declared_missing_count: number;
  valid_date_count: number;
  partial_date_count: number;
  invalid_date_count: number;
  skipped_count: number;
}

export interface QualityGateResponse {
  dataset_id: string;
  project_id: string;
  file_id: string;
  row_count: number;
  columns: Array<{ name: string; data_type: string; clinical_role: string }>;
  checks: QualityCheck[];
  governance_notice: string;
}

const base = ((import.meta.env.VITE_API_BASE_URL as string | undefined) ?? '').replace(/\/$/, '');

export async function runDataQualityGate(
  datasetId: string,
  projectId: string,
  payload: QualityGateRequest,
  signal?: AbortSignal,
): Promise<QualityGateResponse> {
  const response = await authenticatedFetch(
    `${base}/api/datasets/${encodeURIComponent(datasetId)}/quality-gate?project_id=${encodeURIComponent(projectId)}`,
    { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload), signal },
  );
  if (!response.ok) {
    const data = await response.json().catch(() => ({})) as { detail?: string | { message?: string } | Array<{ msg?: string }> };
    const detail = data.detail;
    const message = Array.isArray(detail)
      ? detail.map((item) => item.msg).filter(Boolean).join('；')
      : typeof detail === 'string' ? detail : detail?.message;
    throw new Error(message || `HTTP ${response.status}`);
  }
  return response.json() as Promise<QualityGateResponse>;
}
