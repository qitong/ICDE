import { authenticatedFetch } from '../utils/clientAuth';
import type { Table1Request } from '../types/table1Result';

const base = ((import.meta.env.VITE_API_BASE_URL as string | undefined) ?? '').replace(/\/$/, '');

export const ARS_SHELL_MAX_BYTES = 5 * 1024 * 1024;

export type ArsSource = {
  source_kind: 'table1_result';
  cohort_draft_id: string;
  cohort_snapshot_id: string;
  table1_request: Table1Request;
  result_id: string;
} | {
  source_kind: 'verified_report';
  report_id: string;
  revision: number;
};

export interface ArsPackage {
  reporting_event: Record<string, unknown>;
  sidecar: Record<string, unknown>;
}

type ComparisonStatus = 'matched' | 'method_mismatch' | 'missing_analysis';
export interface ArsComparison {
  counts: Record<ComparisonStatus, number>;
  rows: Array<{
    shell_position: number;
    variable: string | null;
    expected_method: string | null;
    actual_method: string | null;
    status: ComparisonStatus;
  }>;
}

async function post<T>(projectId: string, action: string, body: unknown, signal: AbortSignal): Promise<T> {
  const response = await authenticatedFetch(`${base}/api/projects/${encodeURIComponent(projectId)}/ars/${action}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, signal, body: JSON.stringify(body),
  });
  if (!response.ok) {
    if (response.status === 409) throw new Error('来源已变化或尚未确认。请重新计算 Table 1 或核验报告。');
    if (response.status === 404) throw new Error('当前课题中没有可用的 ARS 来源。');
    if (response.status === 422) throw new Error('请求或 SAP 壳不符合 CDISC ARS v1.0 规范。');
    throw new Error(`ARS 请求失败（${response.status}）`);
  }
  return response.json() as Promise<T>;
}

export const arsApi = {
  export: (projectId: string, source: ArsSource, signal: AbortSignal) =>
    post<ArsPackage>(projectId, 'export', source, signal),
  compare: (projectId: string, source: ArsSource, shell: string, signal: AbortSignal) =>
    post<ArsComparison>(projectId, 'compare-shell', { source, shell_json: shell }, signal),
};
