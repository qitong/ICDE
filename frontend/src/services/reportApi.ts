import { authenticatedFetch } from '../utils/clientAuth';
import type { Table1Request, Table1ResultV1 } from '../types/table1Result';
import type { SurvivalRequestV1, SurvivalResultV1 } from '../types/survivalResult';

const base = ((import.meta.env.VITE_API_BASE_URL as string | undefined) ?? '').replace(/\/$/, '');
const path = (projectId: string) => `${base}/api/projects/${encodeURIComponent(projectId)}`;

export interface ReportToken {
  display: string;
  source: string;
  kind: string;
  raw_value: number | string | boolean | null;
  status: string;
  method: string | null;
  denominator: number | null;
  source_cell_set_digest: string;
  source_cell_count: number;
  denominator_cell_set_digest: string | null;
}
export interface ReportDetail {
  id: string; project_id: string; title: string; locale: 'zh' | 'en';
  body: string; rendered_body: string | null; revision: number;
  status: 'draft' | 'invalid' | 'stale' | 'verified';
  verified_revision: number | null; source_digest: string;
  template_version: string; format_version: string;
  cohort: { snapshot_id: string; source_sha256: string; derived_sha256: string; n0: number; n_final: number };
  table1: Pick<Table1ResultV1, 'result_id' | 'total_n'> & {
    configuration: Pick<Table1ResultV1['configuration'], 'variable_options'>;
  };
  catalog: Record<string, ReportToken>;
  table: { caption: string; headers: string[]; rows: Array<{ label: string; cells: string[] }> };
  binding_allowances: Record<string, number>;
  report_type: 'table1' | 'survival';
  survival?: SurvivalResultV1;
  chart_spec?: { digest: string; version: string; result_id: string; style: ReportChartStyle };
  chart_style?: ReportChartStyle;
  chart_titles?: ReportChartTitles;
}
export type ReportChartStyle = 'standard' | 'accessible' | 'monochrome';
export interface ReportChartTitles { km_risk: string; cox_coefficients: string }
export interface ReportSummary {
  id: string; title: string; locale: string; status: string; revision: number;
  dataset_id: string; file_id: string; cohort_draft_id: string;
  report_type: 'table1' | 'survival'; created_at: string;
}
export interface ReportSource {
  draft_id: string; name: string; confirmed_dataset_id: string; confirmed_at: string;
}

async function checked(response: Response): Promise<Response> {
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(typeof body.detail === 'string' ? body.detail : `Report request failed (${response.status})`);
  }
  return response;
}
function json(body: unknown): RequestInit {
  return { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}
export const reportApi = {
  sources: async (projectId: string, datasetId: string, signal?: AbortSignal): Promise<ReportSource[]> =>
    (await checked(await authenticatedFetch(`${path(projectId)}/report-sources?dataset_id=${encodeURIComponent(datasetId)}`, { signal }))).json(),
  create: async (projectId: string, draftId: string, table1Request: Table1Request, locale: 'zh' | 'en', title: string): Promise<ReportDetail> =>
    (await checked(await authenticatedFetch(`${path(projectId)}/reports`, {
      method: 'POST', ...json({ cohort_draft_id: draftId, table1_request: table1Request, locale, title }),
    }))).json(),
  createSurvivalExtension: async (projectId: string, baseReportId: string,
    survivalRequest: SurvivalRequestV1, locale: 'zh' | 'en', title: string,
    chartStyle: ReportChartStyle = 'standard'): Promise<ReportDetail> =>
    (await checked(await authenticatedFetch(`${path(projectId)}/reports/${encodeURIComponent(baseReportId)}/survival-extension`, {
      method: 'POST', ...json({ survival_request: survivalRequest, locale, title, chart_style: chartStyle }),
    }))).json(),
  list: async (projectId: string, signal?: AbortSignal): Promise<ReportSummary[]> =>
    (await checked(await authenticatedFetch(`${path(projectId)}/reports`, { signal, cache: 'no-store' }))).json(),
  get: async (projectId: string, reportId: string, signal?: AbortSignal): Promise<ReportDetail> =>
    (await checked(await authenticatedFetch(`${path(projectId)}/reports/${encodeURIComponent(reportId)}`, { signal, cache: 'no-store' }))).json(),
  save: async (projectId: string, reportId: string, expectedRevision: number, body: string,
    chartStyle?: ReportChartStyle, chartTitles?: ReportChartTitles): Promise<ReportDetail> =>
    (await checked(await authenticatedFetch(`${path(projectId)}/reports/${encodeURIComponent(reportId)}`, {
      method: 'PATCH', ...json({ expected_revision: expectedRevision, body,
        ...(chartStyle ? { chart_style: chartStyle } : {}), ...(chartTitles ? { chart_titles: chartTitles } : {}) }),
    }))).json(),
  bind: async (projectId: string, reportId: string, expectedRevision: number, tokenId: string): Promise<ReportDetail> =>
    (await checked(await authenticatedFetch(`${path(projectId)}/reports/${encodeURIComponent(reportId)}/bind`, {
      method: 'POST', ...json({ expected_revision: expectedRevision, token_id: tokenId }),
    }))).json(),
  verify: async (projectId: string, reportId: string): Promise<ReportDetail> =>
    (await checked(await authenticatedFetch(`${path(projectId)}/reports/${encodeURIComponent(reportId)}/verify`, { method: 'POST' }))).json(),
  cells: async (projectId: string, reportId: string, tokenId: string): Promise<{
    source_cell_set_digest: string; cells: Array<{ subject_id: string; column_name: string }>;
    denominator_cell_set_digest: string | null;
    denominator_cells: Array<{ subject_id: string; column_name: string }>;
  }> => (await checked(await authenticatedFetch(`${path(projectId)}/reports/${encodeURIComponent(reportId)}/tokens/${encodeURIComponent(tokenId)}/cells`))).json(),
  export: async (projectId: string, reportId: string, format: 'docx' | 'pdf'): Promise<Blob> =>
    (await checked(await authenticatedFetch(`${path(projectId)}/reports/${encodeURIComponent(reportId)}/export?format=${format}`))).blob(),
  chart: async (projectId: string, reportId: string, kind: 'km-risk' | 'cox-coefficients', signal?: AbortSignal): Promise<Blob> =>
    (await checked(await authenticatedFetch(`${path(projectId)}/reports/${encodeURIComponent(reportId)}/charts/${kind}.png`,
      { signal, cache: 'no-store' }))).blob(),
};
