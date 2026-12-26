import { authenticatedFetch } from '../utils/clientAuth';
import type { DatasetVariableProfile } from '../types';

const API_BASE_URL = ((import.meta.env.VITE_API_BASE_URL as string | undefined) ?? '').replace(/\/$/, '');

export interface DefineXmlOriginInfo {
  type: string;
  source: string | null;
  description: string | null;
  badge: string;
}

export interface DefineXmlCodeListSummary {
  oid: string;
  name: string;
  data_type: string | null;
  coded_values: Record<string, string>;
  declared_code_count: number;
}

export interface DefineXmlItemGroupOption {
  oid: string;
  name: string;
  sas_dataset_name: string | null;
  description: string | null;
  variable_count: number;
}

export type DefineXmlAlignmentStatus = 'matched' | 'dataset_only' | 'define_only';

export interface DefineXmlVariableAlignment {
  column_name: string;
  define_name: string | null;
  item_oid: string | null;
  alignment_status: DefineXmlAlignmentStatus;
  dataset_label: string | null;
  define_label: string | null;
  label_differs: boolean;
  define_data_type: string | null;
  suggested_icde_data_type: string | null;
  origin: DefineXmlOriginInfo | null;
  codelist: DefineXmlCodeListSummary | null;
  current_value_labels: Record<string, string> | null;
  codelist_differs: boolean;
  checked_non_missing_count: number;
  unmapped_code_count: number;
  has_manual_override: boolean;
  manual_override_fields: string[];
  can_apply: boolean;
}

export interface DefineXmlInspectResponse {
  schema_version: 'icde.define-xml-inspect.v1';
  read_only: true;
  project_id: string;
  dataset_id: string;
  file_id: string;
  filename: string;
  define_filename: string;
  define_sha256: string;
  spec_version: 'v2.1' | 'v2.0';
  define_version_attr: string | null;
  odm_namespace: string;
  def_namespace: string;
  matched_item_group_oid: string;
  matched_item_group_name: string;
  available_item_groups: DefineXmlItemGroupOption[];
  codebook_revision: string;
  matched_count: number;
  dataset_only_count: number;
  dataset_only_columns: string[];
  define_only_count: number;
  define_only_columns: string[];
  label_diff_count: number;
  codelist_column_count: number;
  total_unmapped_code_count: number;
  manual_override_count: number;
  variables: DefineXmlVariableAlignment[];
  governance_notice: string;
}

export interface DefineXmlAppliedColumnResult {
  column_name: string;
  updated_fields: string[];
  skipped_manual_override_fields: string[];
}

export interface DefineXmlApplyResponse {
  schema_version: 'icde.define-xml-apply.v1';
  project_id: string;
  dataset_id: string;
  file_id: string;
  filename: string;
  define_filename: string;
  define_sha256: string;
  spec_version: 'v2.1' | 'v2.0';
  matched_item_group_oid: string;
  matched_item_group_name: string;
  preserve_manual_overrides: boolean;
  applied_columns: DefineXmlAppliedColumnResult[];
  applied_count: number;
  preserved_manual_override_count: number;
  previous_codebook_revision: string;
  codebook_revision: string;
  codebook_revision_changed: boolean;
  variables: DatasetVariableProfile[];
  governance_notice: string;
}

export interface InspectDefineXmlParams {
  projectId: string;
  datasetId: string;
  fileId?: string;
  file: File;
  itemGroupOid?: string;
  signal?: AbortSignal;
}

export interface ApplyDefineXmlParams {
  projectId: string;
  datasetId: string;
  fileId?: string;
  file: File;
  selectedColumns: string[];
  preserveManualOverrides?: boolean;
  itemGroupOid?: string;
  signal?: AbortSignal;
}

async function parseErrorMessage(response: Response, fallbackPrefix: string): Promise<string> {
  const body = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  const detail = body.detail;
  const detailMessage =
    detail && typeof detail === 'object' && !Array.isArray(detail)
      ? (detail as Record<string, unknown>).message
      : undefined;
  if (typeof detailMessage === 'string' && detailMessage.trim()) {
    return detailMessage;
  }
  if (typeof body.message === 'string' && body.message.trim()) {
    return body.message;
  }
  if (typeof detail === 'string' && detail.trim()) {
    return detail;
  }
  if (typeof body.code === 'string' && body.code.trim()) {
    return body.code;
  }
  return `${fallbackPrefix} (${response.status})`;
}

function buildQuery(params: { projectId: string; fileId?: string; itemGroupOid?: string }): string {
  const sp = new URLSearchParams();
  sp.set('project_id', params.projectId);
  if (params.fileId) {
    sp.set('file_id', params.fileId);
  }
  if (params.itemGroupOid) {
    sp.set('item_group_oid', params.itemGroupOid);
  }
  return sp.toString();
}

export async function inspectDefineXml(
  params: InspectDefineXmlParams
): Promise<DefineXmlInspectResponse> {
  if (!params.projectId.trim() || !params.datasetId.trim()) {
    throw new Error('必须明确选择项目与数据集后再核验 Define-XML');
  }
  const form = new FormData();
  form.append('file', params.file, params.file.name || 'define.xml');
  if (params.itemGroupOid) {
    form.append('item_group_oid', params.itemGroupOid);
  }
  const query = buildQuery({
    projectId: params.projectId,
    fileId: params.fileId,
    itemGroupOid: params.itemGroupOid,
  });
  const response = await authenticatedFetch(
    `${API_BASE_URL}/api/datasets/${encodeURIComponent(params.datasetId)}/define-xml/inspect?${query}`,
    {
      method: 'POST',
      body: form,
      signal: params.signal,
    }
  );
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, 'Define-XML 核验失败'));
  }
  return (await response.json()) as DefineXmlInspectResponse;
}

export async function applyDefineXml(
  params: ApplyDefineXmlParams
): Promise<DefineXmlApplyResponse> {
  if (!params.projectId.trim() || !params.datasetId.trim()) {
    throw new Error('必须明确选择项目与数据集后再回填 Define-XML');
  }
  if (params.selectedColumns.length === 0) {
    throw new Error('请至少勾选一列已匹配变量后再回填字典');
  }
  const form = new FormData();
  form.append('file', params.file, params.file.name || 'define.xml');
  form.append('selected_columns', JSON.stringify(params.selectedColumns));
  form.append(
    'preserve_manual_overrides',
    params.preserveManualOverrides === false ? 'false' : 'true'
  );
  if (params.itemGroupOid) {
    form.append('item_group_oid', params.itemGroupOid);
  }
  const query = buildQuery({
    projectId: params.projectId,
    fileId: params.fileId,
    itemGroupOid: params.itemGroupOid,
  });
  const response = await authenticatedFetch(
    `${API_BASE_URL}/api/datasets/${encodeURIComponent(params.datasetId)}/define-xml/apply?${query}`,
    {
      method: 'POST',
      body: form,
      signal: params.signal,
    }
  );
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, 'Define-XML 回填失败'));
  }
  return (await response.json()) as DefineXmlApplyResponse;
}

/** Generation + AbortController guard ensuring project/dataset/file switches never publish stale results. */
export class DefineXmlRequestGuard {
  private generation = 0;
  private controller: AbortController | null = null;

  invalidate(): void {
    this.generation += 1;
    this.controller?.abort();
    this.controller = null;
  }

  begin(): { signal: AbortSignal; isCurrent: () => boolean } {
    this.invalidate();
    const gen = this.generation;
    const controller = new AbortController();
    this.controller = controller;
    return {
      signal: controller.signal,
      isCurrent: () => gen === this.generation && !controller.signal.aborted,
    };
  }
}
