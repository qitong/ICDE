import type { ApprovalItem, HarnessStatus } from '../types';
import type {
  Dataset,
  DatasetCatalogUpdateRequest,
  DatasetFile,
  DatasetPreviewQueryOptions,
  DatasetRawDownloadResult,
  FilePreview,
  Script,
  ScriptCreate,
  DeriveDatasetRequest,
  DatasetLineage,
  ProjectLineageGraph,
  SeedLineageDemoResponse,
  Project,
  ProjectCreate,
  ProjectTree,
  SeedSyntheticDemoResponse,
  UnassignedAssets,
  SetRelationshipRequest,
  ChatRequest,
  ChatResponse,
  StreamChunk,
  Conversation,
  ConversationWithMessages,
  LLMSettings,
  LLMSettingsUpdate,
  ApiKeyValidation,
  MentionablesResponse,
  CodebookExportFormat,
  DatasetVariableUpdateItem,
  DatasetVariablesResponse,
  BaselinePreviewResponse,
  CohortConfirmRequest,
  CohortConfirmResponse,
  CohortConsortSummary,
  CohortCriterionInput,
  CohortDateAdjudicationInput,
  CohortDraftCompareResponse,
  CohortDraftDetail,
  CohortDraftSummary,
  CohortNLParseResponse,
  DatasetDiffOptions,
  DatasetDiffResponse,
  LineageManifestExportResult,
  ReDeriveDatasetOptions,
  ScriptRevisionDetail,
  ScriptRevisionDiffResponse,
  ScriptRevisionSummary,
  ScriptRollbackResponse,
  SessionAuditExportDownload,
  SessionAuditResponse,
  ReferenceDocumentDetail,
  ReferenceDocumentSummary,
  ReferenceSearchResponse,
  UsdmProtocolDiffResponse,
  UsdmProtocolStructureResponse,
} from '../types';
import {
  authenticatedFetch,
  buildAuthenticatedRequestInit,
  configureEnvTrialAuthToken,
  getTrialAuthToken,
  setTrialAuthToken,
  TRIAL_AUTH_SESSION_STORAGE_KEY,
} from '../utils/clientAuth';
import { parseContentDispositionFilename } from '../utils/datasetPreviewPagination';

const API_BASE_URL = ((import.meta.env.VITE_API_BASE_URL as string | undefined) ?? '').replace(/\/$/, '');
configureEnvTrialAuthToken(import.meta.env.VITE_ICDE_AUTH_TOKEN as string | undefined);

class ApiError extends Error {
  status: number;
  code?: string;
  opId?: string;
  reconciliationStatus?: string;
  details?: Record<string, unknown>;

  constructor(
    status: number,
    message: string,
    extra?: {
      code?: string;
      opId?: string;
      reconciliationStatus?: string;
      details?: Record<string, unknown>;
    }
  ) {
    super(message);
    this.status = status;
    this.name = 'ApiError';
    this.code = extra?.code;
    this.opId = extra?.opId;
    this.reconciliationStatus = extra?.reconciliationStatus;
    this.details = extra?.details;
  }
}

function formatErrorMessage(status: number, errorData: Record<string, unknown>): string {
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
    if (typeof obj.message === 'string') return obj.message;
    return JSON.stringify(detail);
  }
  return `HTTP error ${status}`;
}

async function handleResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const errorData = (await response.json().catch(() => ({}))) as Record<string, unknown>;
    const detailObj =
      errorData.detail && typeof errorData.detail === 'object' && !Array.isArray(errorData.detail)
        ? (errorData.detail as Record<string, unknown>)
        : undefined;
    const resolvedCode =
      typeof errorData.code === 'string'
        ? errorData.code
        : detailObj && typeof detailObj.code === 'string'
        ? detailObj.code
        : undefined;
    throw new ApiError(response.status, formatErrorMessage(response.status, errorData), {
      code: resolvedCode,
      opId: typeof errorData.op_id === 'string' ? errorData.op_id : undefined,
      reconciliationStatus:
        typeof errorData.reconciliation_status === 'string'
          ? errorData.reconciliation_status
          : undefined,
      details: detailObj ?? errorData,
    });
  }

  // Handle 204 No Content
  if (response.status === 204) {
    return undefined as T;
  }

  return response.json();
}

async function request<T>(input: RequestInfo | URL, init?: RequestInit): Promise<T> {
  const response = await authenticatedFetch(input, init);
  return handleResponse<T>(response);
}

function requireClientProjectScope(projectId: string | null | undefined, operation: string): string {
  const trimmed = (projectId ?? '').trim();
  if (!trimmed) {
    throw new ApiError(
      422,
      `PROJECT_SCOPE_REQUIRED: Explicit project_id is required for ${operation}`,
      { code: 'PROJECT_SCOPE_REQUIRED' }
    );
  }
  return trimmed;
}

interface CreateDatasetOptions {
  name: string;
  description?: string;
  parent_dataset_id?: string;
  crf_version?: string;
  patient_id_column?: string;
  project_id: string;
  study_name?: string;
  version_name?: string;
  ephemeral_upload_shell?: boolean;
}

interface ScopedListOptions {
  projectId?: string;
  unassignedOnly?: boolean;
}

export const api = {
  // Projects
  async createProject(project: ProjectCreate): Promise<Project> {
    const response = await authenticatedFetch(`${API_BASE_URL}/api/projects`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(project),
    });
    return handleResponse<Project>(response);
  },

  async listProjects(signal?: AbortSignal): Promise<Project[]> {
    const response = await authenticatedFetch(`${API_BASE_URL}/api/projects`, { signal });
    return handleResponse<Project[]>(response);
  },

  async listUnassignedAssets(signal?: AbortSignal): Promise<UnassignedAssets> {
    const response = await authenticatedFetch(`${API_BASE_URL}/api/projects/unassigned`, { signal });
    return handleResponse<UnassignedAssets>(response);
  },

  async getProject(id: string, signal?: AbortSignal): Promise<Project> {
    const response = await authenticatedFetch(`${API_BASE_URL}/api/projects/${id}`, { signal });
    return handleResponse<Project>(response);
  },

  async updateProject(id: string, data: Partial<ProjectCreate>): Promise<Project> {
    const response = await authenticatedFetch(`${API_BASE_URL}/api/projects/${id}`, {
      method: 'PUT',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(data),
    });
    return handleResponse<Project>(response);
  },

  async deleteProject(id: string): Promise<void> {
    const response = await authenticatedFetch(`${API_BASE_URL}/api/projects/${id}`, {
      method: 'DELETE',
    });
    return handleResponse<void>(response);
  },

  async getProjectTree(projectId: string, signal?: AbortSignal): Promise<ProjectTree> {
    const scopedId = requireClientProjectScope(projectId, 'getProjectTree');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/projects/${encodeURIComponent(scopedId)}/tree`,
      { signal }
    );
    return handleResponse<ProjectTree>(response);
  },

  async seedSyntheticDemo(signal?: AbortSignal): Promise<SeedSyntheticDemoResponse> {
    const response = await authenticatedFetch(`${API_BASE_URL}/api/projects/seed-synthetic-demo`, {
      method: 'POST',
      signal,
    });
    return handleResponse<SeedSyntheticDemoResponse>(response);
  },

  // Datasets
  async createDataset(options: CreateDatasetOptions, signal?: AbortSignal): Promise<Dataset> {
    const scopedId = requireClientProjectScope(options.project_id, 'createDataset');
    const response = await authenticatedFetch(`${API_BASE_URL}/api/datasets`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ ...options, project_id: scopedId }),
      signal,
    });
    return handleResponse<Dataset>(response);
  },

  async listDatasets(options: ScopedListOptions, signal?: AbortSignal): Promise<Dataset[]> {
    const params = new URLSearchParams();
    if (options.unassignedOnly) {
      params.set('unassigned_only', 'true');
    } else {
      const scopedId = requireClientProjectScope(options.projectId, 'listDatasets');
      params.set('project_id', scopedId);
    }
    const response = await authenticatedFetch(`${API_BASE_URL}/api/datasets?${params.toString()}`, {
      signal,
    });
    return handleResponse<Dataset[]>(response);
  },

  async getDataset(id: string, projectId: string, signal?: AbortSignal): Promise<Dataset> {
    const scopedId = requireClientProjectScope(projectId, 'getDataset');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${id}?project_id=${encodeURIComponent(scopedId)}`,
      { signal }
    );
    return handleResponse<Dataset>(response);
  },

  async updateDatasetCatalog(
    datasetId: string,
    payload: DatasetCatalogUpdateRequest,
    projectId: string,
    signal?: AbortSignal
  ): Promise<Dataset> {
    const scopedId = requireClientProjectScope(projectId, 'updateDatasetCatalog');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}?project_id=${encodeURIComponent(scopedId)}`,
      {
        method: 'PATCH',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          ...payload,
          project_id: scopedId,
        }),
        signal,
      }
    );
    return handleResponse<Dataset>(response);
  },

  async deleteDataset(
    id: string,
    projectId: string,
    options?: { uploadCleanupToken?: string | null }
  ): Promise<void> {
    const scopedId = requireClientProjectScope(projectId, 'deleteDataset');
    const cleanupToken = (options?.uploadCleanupToken ?? '').trim();
    const headers: Record<string, string> = {};
    if (cleanupToken) {
      headers['X-ICDE-Upload-Cleanup-Token'] = cleanupToken;
    }
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(id)}?project_id=${encodeURIComponent(scopedId)}`,
      {
        method: 'DELETE',
        ...(cleanupToken ? { headers } : {}),
      }
    );
    return handleResponse<void>(response);
  },

  async assignDatasetToProject(datasetId: string, projectId: string): Promise<Dataset> {
    const scopedId = requireClientProjectScope(projectId, 'assignDatasetToProject');
    const response = await authenticatedFetch(`${API_BASE_URL}/api/datasets/${datasetId}/assign-project`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ project_id: scopedId }),
    });
    return handleResponse<Dataset>(response);
  },

  async updateDatasetRelationship(
    datasetId: string,
    request: SetRelationshipRequest,
    projectId: string,
    signal?: AbortSignal
  ): Promise<Dataset> {
    const scopedId = requireClientProjectScope(projectId, 'updateDatasetRelationship');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/relationship?project_id=${encodeURIComponent(scopedId)}`,
      {
        method: 'PUT',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          ...request,
          project_id: scopedId,
        }),
        signal,
      }
    );
    return handleResponse<Dataset>(response);
  },

  async setDatasetRelationship(
    datasetId: string,
    request: SetRelationshipRequest,
    projectId: string,
    signal?: AbortSignal
  ): Promise<Dataset> {
    return this.updateDatasetRelationship(datasetId, request, projectId, signal);
  },

  // Files
  async uploadFiles(
    datasetId: string,
    files: File[],
    projectId: string,
    signal?: AbortSignal,
    options?: { patientIdColumn?: string; uploadCleanupToken?: string | null }
  ): Promise<DatasetFile[]> {
    const scopedId = requireClientProjectScope(projectId, 'uploadFiles');
    const formData = new FormData();
    files.forEach((file) => {
      formData.append('files', file);
    });

    const query = new URLSearchParams({ project_id: scopedId });
    const trimmedPk = (options?.patientIdColumn ?? '').trim();
    if (trimmedPk) {
      query.set('patient_id_column', trimmedPk);
    }
    const cleanupToken = (options?.uploadCleanupToken ?? '').trim();
    const headers: Record<string, string> = {};
    if (cleanupToken) {
      headers['X-ICDE-Upload-Cleanup-Token'] = cleanupToken;
    }

    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/files?${query.toString()}`,
      {
        method: 'POST',
        ...(cleanupToken ? { headers } : {}),
        body: formData,
        signal,
      }
    );
    return handleResponse<DatasetFile[]>(response);
  },

  async getDatasetPreview(
    datasetId: string,
    projectId: string,
    options?: DatasetPreviewQueryOptions,
    signal?: AbortSignal
  ): Promise<FilePreview> {
    const scopedId = requireClientProjectScope(projectId, 'getDatasetPreview');
    const params = new URLSearchParams({ project_id: scopedId });
    if (options?.fileId && options.fileId.trim()) {
      params.set('file_id', options.fileId.trim());
    }
    if (typeof options?.offset === 'number') {
      params.set('offset', String(options.offset));
    }
    if (typeof options?.limit === 'number') {
      params.set('limit', String(options.limit));
    }
    if (options?.columnFilter && options.columnFilter.trim()) {
      params.set('column_filter', options.columnFilter.trim());
    }
    options?.projectedColumns?.forEach((name) => params.append('projected_columns', name));
    if (options?.metadataOnly) params.set('metadata_only', 'true');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/preview?${params.toString()}`,
      { signal }
    );
    return handleResponse<FilePreview>(response);
  },

  async getFilePreview(
    datasetId: string,
    fileId: string,
    projectId: string,
    signalOrOptions?: AbortSignal | Omit<DatasetPreviewQueryOptions, 'fileId'>,
    maybeSignal?: AbortSignal
  ): Promise<FilePreview> {
    const scopedId = requireClientProjectScope(projectId, 'getFilePreview');
    const isSignal =
      signalOrOptions !== undefined &&
      signalOrOptions !== null &&
      typeof (signalOrOptions as AbortSignal).aborted === 'boolean';
    const options = isSignal
      ? undefined
      : (signalOrOptions as Omit<DatasetPreviewQueryOptions, 'fileId'> | undefined);
    const signal = isSignal ? (signalOrOptions as AbortSignal) : maybeSignal;

    const params = new URLSearchParams({ project_id: scopedId });
    if (typeof options?.offset === 'number') {
      params.set('offset', String(options.offset));
    }
    if (typeof options?.limit === 'number') {
      params.set('limit', String(options.limit));
    }
    if (options?.columnFilter && options.columnFilter.trim()) {
      params.set('column_filter', options.columnFilter.trim());
    }
    options?.projectedColumns?.forEach((name) => params.append('projected_columns', name));
    if (options?.metadataOnly) params.set('metadata_only', 'true');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/files/${encodeURIComponent(fileId)}/preview?${params.toString()}`,
      { signal }
    );
    return handleResponse<FilePreview>(response);
  },

  async downloadDatasetFile(
    datasetId: string,
    projectId: string,
    options?: {
      fileId?: string;
      fallbackFilename?: string;
    },
    signal?: AbortSignal
  ): Promise<DatasetRawDownloadResult> {
    const scopedId = requireClientProjectScope(projectId, 'downloadDatasetFile');
    const params = new URLSearchParams({ project_id: scopedId });
    const hasFileId = Boolean(options?.fileId && options.fileId.trim());
    const path = hasFileId
      ? `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/files/${encodeURIComponent(options!.fileId!.trim())}/download?${params.toString()}`
      : `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/download?${params.toString()}`;

    const response = await authenticatedFetch(path, { signal });
    if (!response.ok) {
      await handleResponse<never>(response);
    }

    const contentDisposition = response.headers.get('Content-Disposition');
    const fallbackName = (options?.fallbackFilename || '').trim() || `${datasetId}_raw`;
    const filename = parseContentDispositionFilename(contentDisposition, fallbackName);
    const contentType = response.headers.get('Content-Type') || 'application/octet-stream';
    const blob = await response.blob();

    return {
      blob,
      filename,
      contentType,
    };
  },

  async reparseFile(datasetId: string, fileId: string, projectId: string): Promise<DatasetFile> {
    const scopedId = requireClientProjectScope(projectId, 'reparseFile');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${datasetId}/files/${fileId}/reparse?project_id=${encodeURIComponent(scopedId)}`,
      { method: 'POST' }
    );
    return handleResponse<DatasetFile>(response);
  },

  async reparseAllFiles(datasetId: string, projectId: string): Promise<DatasetFile[]> {
    const scopedId = requireClientProjectScope(projectId, 'reparseAllFiles');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${datasetId}/reparse-all?project_id=${encodeURIComponent(scopedId)}`,
      { method: 'POST' }
    );
    return handleResponse<DatasetFile[]>(response);
  },

  // Dataset Versioning & Single-Column PK Diff (PIS-F05 / ICDE#5)
  async getDatasetVersions(
    datasetId: string,
    projectId: string,
    signal?: AbortSignal
  ): Promise<Dataset[]> {
    const scopedId = requireClientProjectScope(projectId, 'getDatasetVersions');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${datasetId}/versions?project_id=${encodeURIComponent(scopedId)}`,
      { signal }
    );
    return handleResponse<Dataset[]>(response);
  },

  async getDatasetVersionDiff(
    targetDatasetId: string,
    projectId: string,
    options?: DatasetDiffOptions,
    signal?: AbortSignal
  ): Promise<DatasetDiffResponse> {
    const scopedId = requireClientProjectScope(projectId, 'getDatasetVersionDiff');
    const params = new URLSearchParams({ project_id: scopedId });
    if (options?.baseDatasetId && options.baseDatasetId.trim()) {
      params.set('base_dataset_id', options.baseDatasetId.trim());
    }
    if (options?.keyColumn && options.keyColumn.trim()) {
      params.set('key_column', options.keyColumn.trim());
    }
    options?.keyColumns?.forEach((column) => params.append('key_columns', column));
    if (typeof options?.limit === 'number') {
      params.set('limit', String(options.limit));
    }
    if (typeof options?.offset === 'number') {
      params.set('offset', String(options.offset));
    }
    const effectiveCol = (options?.column ?? options?.columnFilter ?? '').trim();
    if (effectiveCol) {
      params.set('column', effectiveCol);
    }
    if (options?.search && options.search.trim()) {
      params.set('search', options.search.trim());
    }
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(targetDatasetId)}/diff?${params.toString()}`,
      { signal }
    );
    return handleResponse<DatasetDiffResponse>(response);
  },

  async reDeriveDataset(
    datasetId: string,
    projectId: string,
    options?: ReDeriveDatasetOptions,
    signal?: AbortSignal
  ): Promise<Dataset> {
    const scopedId = requireClientProjectScope(projectId, 'reDeriveDataset');
    const body: Record<string, unknown> = {
      project_id: scopedId,
      cascade_upstream: Boolean(options?.cascadeUpstream),
    };
    if (options?.sourceDatasetId && options.sourceDatasetId.trim()) {
      body.source_dataset_id = options.sourceDatasetId.trim();
    }
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/re-derive?project_id=${encodeURIComponent(scopedId)}`,
      {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(body),
        signal,
      }
    );
    return handleResponse<Dataset>(response);
  },

  // Dataset Derivation
  async deriveDataset(
    sourceDatasetId: string,
    request: DeriveDatasetRequest,
    projectId: string
  ): Promise<Dataset> {
    const scopedId = requireClientProjectScope(projectId, 'deriveDataset');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${sourceDatasetId}/derive?project_id=${encodeURIComponent(scopedId)}`,
      {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(request),
      }
    );
    return handleResponse<Dataset>(response);
  },

  async getDerivedDatasets(
    datasetId: string,
    projectId: string,
    signal?: AbortSignal
  ): Promise<Dataset[]> {
    const scopedId = requireClientProjectScope(projectId, 'getDerivedDatasets');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${datasetId}/derived?project_id=${encodeURIComponent(scopedId)}`,
      { signal }
    );
    return handleResponse<Dataset[]>(response);
  },

  // Dataset Lineage
  async getDatasetLineage(
    datasetId: string,
    projectId: string,
    signal?: AbortSignal
  ): Promise<DatasetLineage> {
    const scopedId = requireClientProjectScope(projectId, 'getDatasetLineage');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${datasetId}/lineage?project_id=${encodeURIComponent(scopedId)}`,
      { signal }
    );
    return handleResponse<DatasetLineage>(response);
  },

  async seedLineageDemo(signal?: AbortSignal): Promise<SeedLineageDemoResponse> {
    const response = await authenticatedFetch(`${API_BASE_URL}/api/projects/seed-lineage-demo`, {
      method: 'POST',
      signal,
    });
    return handleResponse<SeedLineageDemoResponse>(response);
  },

  async getProjectLineage(
    projectId: string,
    focusDatasetId?: string | null,
    signal?: AbortSignal
  ): Promise<ProjectLineageGraph> {
    const scopedId = requireClientProjectScope(projectId, 'getProjectLineage');
    const params = new URLSearchParams();
    if (focusDatasetId && focusDatasetId.trim()) {
      params.set('focus_dataset_id', focusDatasetId.trim());
    }
    const qs = params.toString();
    const url = `${API_BASE_URL}/api/projects/${encodeURIComponent(scopedId)}/lineage${
      qs ? `?${qs}` : ''
    }`;
    const response = await authenticatedFetch(url, { signal });
    return handleResponse<ProjectLineageGraph>(response);
  },

  // Dataset Clinical Variable Codebook (S2 / ICDE#17)
  async getBaselinePreview(
    datasetId: string,
    projectId: string,
    payload: { group_column: string; analysis_columns: string[]; file_id: string },
    signal?: AbortSignal
  ): Promise<BaselinePreviewResponse> {
    const scopedId = requireClientProjectScope(projectId, 'getBaselinePreview');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/baseline-preview?project_id=${encodeURIComponent(scopedId)}`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        signal,
      }
    );
    return handleResponse<BaselinePreviewResponse>(response);
  },

  async getDatasetVariables(
    datasetId: string,
    projectId: string,
    options?: { fileId?: string },
    signal?: AbortSignal
  ): Promise<DatasetVariablesResponse> {
    const scopedId = requireClientProjectScope(projectId, 'getDatasetVariables');
    const params = new URLSearchParams({ project_id: scopedId });
    if (options?.fileId) {
      params.set('file_id', options.fileId);
    }
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/variables?${params.toString()}`,
      { signal }
    );
    return handleResponse<DatasetVariablesResponse>(response);
  },

  async updateDatasetVariables(
    datasetId: string,
    variables: DatasetVariableUpdateItem[],
    projectId: string,
    options?: { fileId?: string },
    signal?: AbortSignal
  ): Promise<DatasetVariablesResponse> {
    const scopedId = requireClientProjectScope(projectId, 'updateDatasetVariables');
    const params = new URLSearchParams({ project_id: scopedId });
    if (options?.fileId) {
      params.set('file_id', options.fileId);
    }
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/variables?${params.toString()}`,
      {
        method: 'PATCH',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({ variables }),
        signal,
      }
    );
    return handleResponse<DatasetVariablesResponse>(response);
  },

  async resetDatasetVariables(
    datasetId: string,
    projectId: string,
    options?: {
      columnNames?: string[];
      resetTypeOnly?: boolean;
      fileId?: string;
    },
    signal?: AbortSignal
  ): Promise<DatasetVariablesResponse> {
    const scopedId = requireClientProjectScope(projectId, 'resetDatasetVariables');
    const params = new URLSearchParams({ project_id: scopedId });
    if (options?.fileId) {
      params.set('file_id', options.fileId);
    }
    const bodyPayload: Record<string, unknown> = {
      reset_type_only: Boolean(options?.resetTypeOnly),
    };
    if (options?.columnNames && options.columnNames.length > 0) {
      bodyPayload.column_names = options.columnNames;
    }
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/variables/reset?${params.toString()}`,
      {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(bodyPayload),
        signal,
      }
    );
    return handleResponse<DatasetVariablesResponse>(response);
  },

  async importDatasetVariables(
    datasetId: string,
    payload: File | { format: CodebookExportFormat; content: string },
    projectId: string,
    options?: { fileId?: string },
    signal?: AbortSignal
  ): Promise<DatasetVariablesResponse> {
    const scopedId = requireClientProjectScope(projectId, 'importDatasetVariables');
    const params = new URLSearchParams({ project_id: scopedId });
    if (options?.fileId) {
      params.set('file_id', options.fileId);
    }

    let response: Response;
    if (typeof File !== 'undefined' && payload instanceof File) {
      const formData = new FormData();
      formData.append('file', payload);
      response = await authenticatedFetch(
        `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/variables/import?${params.toString()}`,
        {
          method: 'POST',
          body: formData,
          signal,
        }
      );
    } else {
      const textPayload = payload as { format: CodebookExportFormat; content: string };
      params.set('format', textPayload.format);
      response = await authenticatedFetch(
        `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/variables/import?${params.toString()}`,
        {
          method: 'POST',
          headers: {
            'Content-Type':
              textPayload.format === 'csv'
                ? 'text/csv; charset=utf-8'
                : 'application/json; charset=utf-8',
          },
          body: textPayload.content,
          signal,
        }
      );
    }
    return handleResponse<DatasetVariablesResponse>(response);
  },

  async exportDatasetVariables(
    datasetId: string,
    format: CodebookExportFormat,
    projectId: string,
    options?: { fileId?: string },
    signal?: AbortSignal
  ): Promise<{ content: string; filename: string; contentType: string }> {
    const scopedId = requireClientProjectScope(projectId, 'exportDatasetVariables');
    const params = new URLSearchParams({
      project_id: scopedId,
      format,
    });
    if (options?.fileId) {
      params.set('file_id', options.fileId);
    }
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/variables/export?${params.toString()}`,
      { signal }
    );
    if (!response.ok) {
      await handleResponse<never>(response);
    }
    const content = await response.text();
    const disposition = response.headers.get('Content-Disposition') || '';
    const match = disposition.match(/filename="?([^";]+)"?/i);
    const filename = match?.[1] || `${datasetId}_codebook.${format}`;
    const contentType =
      response.headers.get('Content-Type') ||
      (format === 'csv' ? 'text/csv; charset=utf-8' : 'application/json; charset=utf-8');
    return { content, filename, contentType };
  },

  // Structured Cohort Builder, CONSORT Waterfall & Partial-Date Adjudication (PIS-F06 / ICDE#6)
  async parseCohortNaturalLanguage(
    datasetId: string,
    payload: { prompt: string; file_id?: string; subject_key?: string },
    projectId: string,
    signal?: AbortSignal
  ): Promise<CohortNLParseResponse> {
    const scopedId = requireClientProjectScope(projectId, 'parseCohortNaturalLanguage');
    const params = new URLSearchParams({ project_id: scopedId });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/cohorts/nl-parse?${params.toString()}`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...payload, project_id: scopedId }),
        signal,
      }
    );
    return handleResponse<CohortNLParseResponse>(response);
  },

  async previewDatasetCohort(
    datasetId: string,
    payload: {
      criteria: CohortCriterionInput[];
      file_id?: string;
      subject_key?: string;
      adjudications?: Array<Record<string, unknown>>;
    },
    projectId: string,
    signal?: AbortSignal
  ): Promise<CohortConsortSummary> {
    const scopedId = requireClientProjectScope(projectId, 'previewDatasetCohort');
    const params = new URLSearchParams({ project_id: scopedId });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/cohorts/preview?${params.toString()}`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...payload, project_id: scopedId }),
        signal,
      }
    );
    return handleResponse<CohortConsortSummary>(response);
  },

  async createCohortDraft(
    datasetId: string,
    payload: {
      name: string;
      description?: string;
      nl_prompt?: string;
      file_id?: string;
      subject_key?: string;
      criteria: CohortCriterionInput[];
    },
    projectId: string,
    signal?: AbortSignal
  ): Promise<CohortDraftDetail> {
    const scopedId = requireClientProjectScope(projectId, 'createCohortDraft');
    const params = new URLSearchParams({ project_id: scopedId });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/cohorts/drafts?${params.toString()}`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...payload, project_id: scopedId }),
        signal,
      }
    );
    return handleResponse<CohortDraftDetail>(response);
  },

  async listCohortDrafts(
    datasetId: string,
    projectId: string,
    options?: { fileId?: string },
    signal?: AbortSignal
  ): Promise<CohortDraftSummary[]> {
    const scopedId = requireClientProjectScope(projectId, 'listCohortDrafts');
    const params = new URLSearchParams({ project_id: scopedId });
    if (options?.fileId) {
      params.set('file_id', options.fileId);
    }
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/cohorts/drafts?${params.toString()}`,
      { signal }
    );
    return handleResponse<CohortDraftSummary[]>(response);
  },

  async getCohortDraft(
    draftId: string,
    projectId: string,
    signal?: AbortSignal
  ): Promise<CohortDraftDetail> {
    const scopedId = requireClientProjectScope(projectId, 'getCohortDraft');
    const params = new URLSearchParams({ project_id: scopedId });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/cohorts/drafts/${encodeURIComponent(draftId)}?${params.toString()}`,
      { signal }
    );
    return handleResponse<CohortDraftDetail>(response);
  },

  async updateCohortDraft(
    draftId: string,
    payload: {
      name?: string;
      description?: string;
      nl_prompt?: string;
      file_id?: string;
      subject_key?: string;
      criteria?: CohortCriterionInput[];
    },
    projectId: string,
    signal?: AbortSignal
  ): Promise<CohortDraftDetail> {
    const scopedId = requireClientProjectScope(projectId, 'updateCohortDraft');
    const params = new URLSearchParams({ project_id: scopedId });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/cohorts/drafts/${encodeURIComponent(draftId)}?${params.toString()}`,
      {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...payload, project_id: scopedId }),
        signal,
      }
    );
    return handleResponse<CohortDraftDetail>(response);
  },

  async deleteCohortDraft(
    draftId: string,
    projectId: string,
    signal?: AbortSignal
  ): Promise<void> {
    const scopedId = requireClientProjectScope(projectId, 'deleteCohortDraft');
    const params = new URLSearchParams({ project_id: scopedId });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/cohorts/drafts/${encodeURIComponent(draftId)}?${params.toString()}`,
      {
        method: 'DELETE',
        signal,
      }
    );
    return handleResponse<void>(response);
  },

  async upsertCohortDateAdjudications(
    draftId: string,
    items: CohortDateAdjudicationInput[],
    projectId: string,
    signal?: AbortSignal
  ): Promise<CohortDraftDetail> {
    const scopedId = requireClientProjectScope(projectId, 'upsertCohortDateAdjudications');
    const params = new URLSearchParams({ project_id: scopedId });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/cohorts/drafts/${encodeURIComponent(draftId)}/adjudications?${params.toString()}`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ project_id: scopedId, items }),
        signal,
      }
    );
    return handleResponse<CohortDraftDetail>(response);
  },

  async compareCohortDrafts(
    v1DraftId: string,
    v2DraftId: string,
    projectId: string,
    signal?: AbortSignal
  ): Promise<CohortDraftCompareResponse> {
    const scopedId = requireClientProjectScope(projectId, 'compareCohortDrafts');
    const params = new URLSearchParams({ project_id: scopedId });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/cohorts/drafts/${encodeURIComponent(v1DraftId)}/compare/${encodeURIComponent(v2DraftId)}?${params.toString()}`,
      { signal }
    );
    return handleResponse<CohortDraftCompareResponse>(response);
  },

  async confirmCohortDraft(
    draftId: string,
    payload: CohortConfirmRequest,
    projectId: string,
    signal?: AbortSignal
  ): Promise<CohortConfirmResponse> {
    const scopedId = requireClientProjectScope(projectId, 'confirmCohortDraft');
    const params = new URLSearchParams({ project_id: scopedId });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/cohorts/drafts/${encodeURIComponent(draftId)}/confirm?${params.toString()}`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...payload, project_id: scopedId }),
        signal,
      }
    );
    return handleResponse<CohortConfirmResponse>(response);
  },

  // Scripts
  async createScript(script: ScriptCreate, signal?: AbortSignal): Promise<Script> {
    const scopedId = requireClientProjectScope(script.project_id, 'createScript');
    const response = await authenticatedFetch(`${API_BASE_URL}/api/scripts`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ ...script, project_id: scopedId }),
      signal,
    });
    return handleResponse<Script>(response);
  },

  async listScripts(options: ScopedListOptions, signal?: AbortSignal): Promise<Script[]> {
    const params = new URLSearchParams();
    if (options.unassignedOnly) {
      params.set('unassigned_only', 'true');
    } else {
      const scopedId = requireClientProjectScope(options.projectId, 'listScripts');
      params.set('project_id', scopedId);
    }
    const response = await authenticatedFetch(`${API_BASE_URL}/api/scripts?${params.toString()}`, {
      signal,
    });
    return handleResponse<Script[]>(response);
  },

  async getScript(id: string, projectId: string, signal?: AbortSignal): Promise<Script> {
    const scopedId = requireClientProjectScope(projectId, 'getScript');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/scripts/${id}?project_id=${encodeURIComponent(scopedId)}`,
      { signal }
    );
    return handleResponse<Script>(response);
  },

  async searchScripts(query: string, projectId: string, signal?: AbortSignal): Promise<Script[]> {
    const scopedId = requireClientProjectScope(projectId, 'searchScripts');
    const params = new URLSearchParams({ q: query, project_id: scopedId });
    const response = await authenticatedFetch(`${API_BASE_URL}/api/scripts/search?${params}`, { signal });
    return handleResponse<Script[]>(response);
  },

  async updateScript(id: string, data: Partial<ScriptCreate>, projectId: string): Promise<Script> {
    const scopedId = requireClientProjectScope(projectId, 'updateScript');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/scripts/${id}?project_id=${encodeURIComponent(scopedId)}`,
      {
        method: 'PUT',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(data),
      }
    );
    return handleResponse<Script>(response);
  },

  async deleteScript(id: string, projectId: string): Promise<void> {
    const scopedId = requireClientProjectScope(projectId, 'deleteScript');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/scripts/${id}?project_id=${encodeURIComponent(scopedId)}`,
      {
        method: 'DELETE',
      }
    );
    return handleResponse<void>(response);
  },

  async assignScriptToProject(scriptId: string, projectId: string): Promise<Script> {
    const scopedId = requireClientProjectScope(projectId, 'assignScriptToProject');
    const response = await authenticatedFetch(`${API_BASE_URL}/api/scripts/${scriptId}/assign-project`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ project_id: scopedId }),
    });
    return handleResponse<Script>(response);
  },

  // ============== Chat ==============

  async sendMessage(request: ChatRequest, signal?: AbortSignal): Promise<ChatResponse> {
    const scopedId = requireClientProjectScope(request.project_id, 'sendMessage');
    const response = await authenticatedFetch(`${API_BASE_URL}/api/chat/message`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ ...request, project_id: scopedId }),
      signal,
    });
    return handleResponse<ChatResponse>(response);
  },

  async listConversations(
    projectId: string,
    limit = 50,
    signal?: AbortSignal
  ): Promise<Conversation[]> {
    const scopedId = requireClientProjectScope(projectId, 'listConversations');
    const params = new URLSearchParams({
      project_id: scopedId,
      limit: String(limit),
    });

    const response = await authenticatedFetch(`${API_BASE_URL}/api/chat/conversations?${params}`, {
      signal,
    });
    return handleResponse<Conversation[]>(response);
  },

  async getConversation(
    conversationId: string,
    projectId: string,
    signal?: AbortSignal
  ): Promise<ConversationWithMessages> {
    const scopedId = requireClientProjectScope(projectId, 'getConversation');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/chat/conversations/${conversationId}?project_id=${encodeURIComponent(scopedId)}`,
      { signal }
    );
    return handleResponse<ConversationWithMessages>(response);
  },

  async deleteConversation(conversationId: string, projectId: string): Promise<void> {
    const scopedId = requireClientProjectScope(projectId, 'deleteConversation');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/chat/conversations/${conversationId}?project_id=${encodeURIComponent(scopedId)}`,
      { method: 'DELETE' }
    );
    return handleResponse<void>(response);
  },

  async getConversationAudit(
    conversationId: string,
    projectId: string,
    signal?: AbortSignal
  ): Promise<SessionAuditResponse> {
    const scopedId = requireClientProjectScope(projectId, 'getConversationAudit');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/chat/conversations/${encodeURIComponent(conversationId)}/audit?project_id=${encodeURIComponent(scopedId)}`,
      { signal }
    );
    return handleResponse<SessionAuditResponse>(response);
  },

  async exportConversationAudit(
    conversationId: string,
    projectId: string,
    signal?: AbortSignal
  ): Promise<SessionAuditExportDownload> {
    const scopedId = requireClientProjectScope(projectId, 'exportConversationAudit');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/chat/conversations/${encodeURIComponent(conversationId)}/audit/export?project_id=${encodeURIComponent(scopedId)}`,
      { signal }
    );
    if (!response.ok) {
      await handleResponse<never>(response);
    }
    const content = await response.text();
    const disposition = response.headers.get('Content-Disposition') || '';
    const match = disposition.match(/filename="?([^";]+)"?/i);
    const safeConvId = conversationId.replace(/[^A-Za-z0-9._-]/g, '_') || 'session';
    const filename = match?.[1] || `session-audit-${safeConvId}.json`;
    const contentType = response.headers.get('Content-Type') || 'application/json; charset=utf-8';
    return { content, filename, contentType };
  },

  // ============== LLM Settings ==============

  async getLLMSettings(): Promise<LLMSettings> {
    const response = await authenticatedFetch(`${API_BASE_URL}/api/settings/llm`);
    return handleResponse<LLMSettings>(response);
  },

  async updateLLMSettings(settings: LLMSettingsUpdate): Promise<LLMSettings> {
    const response = await authenticatedFetch(`${API_BASE_URL}/api/settings/llm`, {
      method: 'PUT',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(settings),
    });
    return handleResponse<LLMSettings>(response);
  },

  async validateLLMApiKey(provider: string): Promise<ApiKeyValidation> {
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/settings/llm/${provider}/validate`,
      { method: 'POST' }
    );
    return handleResponse<ApiKeyValidation>(response);
  },

  // ============== Agent Harness ==============

  async getHarnessStatus(
    projectId?: string | null,
    signal?: AbortSignal
  ): Promise<HarnessStatus> {
    const trimmed = (projectId ?? '').trim();
    const query = trimmed ? `?project_id=${encodeURIComponent(trimmed)}` : '';
    const response = await authenticatedFetch(`${API_BASE_URL}/api/harness/status${query}`, { signal });
    return handleResponse<HarnessStatus>(response);
  },

  async resolveHarnessApproval(
    approvalId: string,
    payload: {
      decision: 'approved' | 'rejected';
      selected_option?: string;
      comment?: string;
    },
    projectId: string,
    signal?: AbortSignal
  ): Promise<ApprovalItem> {
    const scopedId = requireClientProjectScope(projectId, 'resolveHarnessApproval');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/harness/approvals/${encodeURIComponent(approvalId)}?project_id=${encodeURIComponent(scopedId)}`,
      {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({ ...payload, project_id: scopedId }),
        signal,
      }
    );
    return handleResponse<ApprovalItem>(response);
  },

  // ============== Script Revisions, Myers Diff, Rollback & Lineage Manifest (PIS-F18) ==============

  async listScriptRevisions(
    scriptId: string,
    projectId: string,
    signal?: AbortSignal
  ): Promise<ScriptRevisionSummary[]> {
    const scopedId = requireClientProjectScope(projectId, 'listScriptRevisions');
    const params = new URLSearchParams({ project_id: scopedId });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/scripts/${encodeURIComponent(scriptId)}/revisions?${params.toString()}`,
      { signal }
    );
    return handleResponse<ScriptRevisionSummary[]>(response);
  },

  async getScriptRevisionDetail(
    scriptId: string,
    revisionNumber: number,
    projectId: string,
    signal?: AbortSignal
  ): Promise<ScriptRevisionDetail> {
    const scopedId = requireClientProjectScope(projectId, 'getScriptRevisionDetail');
    const params = new URLSearchParams({ project_id: scopedId });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/scripts/${encodeURIComponent(scriptId)}/revisions/${encodeURIComponent(
        String(revisionNumber)
      )}?${params.toString()}`,
      { signal }
    );
    return handleResponse<ScriptRevisionDetail>(response);
  },

  async diffScriptRevisions(
    scriptId: string,
    fromRevision: number,
    toRevision: number,
    projectId: string,
    signal?: AbortSignal
  ): Promise<ScriptRevisionDiffResponse> {
    const scopedId = requireClientProjectScope(projectId, 'diffScriptRevisions');
    const params = new URLSearchParams({
      project_id: scopedId,
      from_revision: String(fromRevision),
      to_revision: String(toRevision),
    });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/scripts/${encodeURIComponent(scriptId)}/revisions/diff?${params.toString()}`,
      { signal }
    );
    return handleResponse<ScriptRevisionDiffResponse>(response);
  },

  async rollbackScriptRevision(
    scriptId: string,
    targetRevision: number,
    projectId: string,
    signal?: AbortSignal
  ): Promise<ScriptRollbackResponse> {
    const scopedId = requireClientProjectScope(projectId, 'rollbackScriptRevision');
    const params = new URLSearchParams({ project_id: scopedId });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/scripts/${encodeURIComponent(scriptId)}/revisions/${encodeURIComponent(
        String(targetRevision)
      )}/rollback?${params.toString()}`,
      {
        method: 'POST',
        signal,
      }
    );
    return handleResponse<ScriptRollbackResponse>(response);
  },

  async exportProjectLineageManifest(
    projectId: string,
    signal?: AbortSignal
  ): Promise<LineageManifestExportResult> {
    const scopedId = requireClientProjectScope(projectId, 'exportProjectLineageManifest');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/projects/${encodeURIComponent(scopedId)}/lineage-manifest?download=1`,
      { signal }
    );
    if (!response.ok) {
      await handleResponse<never>(response);
    }
    const content = await response.text();
    const disposition = response.headers.get('Content-Disposition') || '';
    const match = disposition.match(/filename="?([^";]+)"?/i);
    const filename = match?.[1] || `icde-lineage-manifest-${scopedId}.json`;
    const contentType =
      response.headers.get('Content-Type') || 'application/json; charset=utf-8';
    return { content, filename, contentType };
  },

  // Protocol & SAP References & Pure Local Okapi BM25 (PIS-F15 / ICDE#15)
  async uploadReference(
    file: File,
    projectId: string,
    signal?: AbortSignal
  ): Promise<ReferenceDocumentDetail> {
    const scopedId = requireClientProjectScope(projectId, 'uploadReference');
    const formData = new FormData();
    formData.append('file', file);
    formData.append('project_id', scopedId);
    const params = new URLSearchParams({ project_id: scopedId });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/references/upload?${params.toString()}`,
      {
        method: 'POST',
        body: formData,
        signal,
      }
    );
    return handleResponse<ReferenceDocumentDetail>(response);
  },

  async listReferences(
    projectId: string,
    signal?: AbortSignal
  ): Promise<ReferenceDocumentSummary[]> {
    const scopedId = requireClientProjectScope(projectId, 'listReferences');
    const params = new URLSearchParams({ project_id: scopedId });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/references?${params.toString()}`,
      { signal }
    );
    return handleResponse<ReferenceDocumentSummary[]>(response);
  },

  async getReference(
    referenceId: string,
    projectId: string,
    signal?: AbortSignal
  ): Promise<ReferenceDocumentDetail> {
    const scopedId = requireClientProjectScope(projectId, 'getReference');
    const params = new URLSearchParams({ project_id: scopedId });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/references/${encodeURIComponent(referenceId)}?${params.toString()}`,
      { signal }
    );
    return handleResponse<ReferenceDocumentDetail>(response);
  },

  async searchReferences(
    options: {
      projectId: string;
      query: string;
      referenceId?: string | null;
      topK?: number;
      maxTotalChars?: number;
    },
    signal?: AbortSignal
  ): Promise<ReferenceSearchResponse> {
    const scopedId = requireClientProjectScope(options.projectId, 'searchReferences');
    const body: Record<string, unknown> = {
      project_id: scopedId,
      query: options.query,
      top_k: options.topK ?? 5,
      max_total_chars: options.maxTotalChars ?? 4000,
    };
    if (options.referenceId) {
      body.reference_id = options.referenceId;
    }
    const response = await authenticatedFetch(`${API_BASE_URL}/api/references/search`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(body),
      signal,
    });
    return handleResponse<ReferenceSearchResponse>(response);
  },

  async deleteReference(referenceId: string, projectId: string): Promise<void> {
    const scopedId = requireClientProjectScope(projectId, 'deleteReference');
    const params = new URLSearchParams({ project_id: scopedId });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/references/${encodeURIComponent(referenceId)}?${params.toString()}`,
      {
        method: 'DELETE',
      }
    );
    return handleResponse<void>(response);
  },

  // CDISC USDM v4.0 Digital Protocol Read-Only View & Structural Diff (PIS-C30 / ICDE#58)
  async getReferenceUsdm(
    referenceId: string,
    projectId: string,
    signal?: AbortSignal
  ): Promise<UsdmProtocolStructureResponse> {
    const scopedId = requireClientProjectScope(projectId, 'getReferenceUsdm');
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/projects/${encodeURIComponent(scopedId)}/references/${encodeURIComponent(referenceId)}/usdm`,
      { signal }
    );
    return handleResponse<UsdmProtocolStructureResponse>(response);
  },

  async diffReferenceUsdm(
    projectId: string,
    baseId: string,
    targetId: string,
    signal?: AbortSignal
  ): Promise<UsdmProtocolDiffResponse> {
    const scopedId = requireClientProjectScope(projectId, 'diffReferenceUsdm');
    const params = new URLSearchParams({
      base_id: baseId,
      target_id: targetId,
    });
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/projects/${encodeURIComponent(scopedId)}/references/usdm-diff?${params.toString()}`,
      { signal }
    );
    return handleResponse<UsdmProtocolDiffResponse>(response);
  },
};

// ============== Streaming Chat ==============

export async function* streamChatMessage(
  request: ChatRequest,
  signal?: AbortSignal
): AsyncGenerator<StreamChunk, void, unknown> {
  const scopedId = requireClientProjectScope(request.project_id, 'streamChatMessage');
  if (signal?.aborted) {
    return;
  }

  const response = await authenticatedFetch(`${API_BASE_URL}/api/chat/stream`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ ...request, project_id: scopedId }),
    signal,
  });

  if (!response.ok) {
    const errorData = (await response.json().catch(() => ({}))) as Record<string, unknown>;
    throw new ApiError(response.status, formatErrorMessage(response.status, errorData), {
      code: typeof errorData.code === 'string' ? errorData.code : undefined,
    });
  }

  const reader = response.body?.getReader();
  if (!reader) {
    throw new Error('No response body');
  }

  const onAbort = () => {
    void reader.cancel().catch(() => {});
  };
  signal?.addEventListener('abort', onAbort, { once: true });

  const decoder = new TextDecoder();
  let buffer = '';
  let receivedTerminalFrame = false;

  const parseSseLine = (rawLine: string): StreamChunk | null => {
    const line = rawLine.replace(/\r$/, '');
    if (!line || line.startsWith(':')) {
      return null;
    }
    if (!line.startsWith('data:')) {
      return null;
    }
    const data = line.slice(5).trim();
    if (!data) {
      return null;
    }
    try {
      return JSON.parse(data) as StreamChunk;
    } catch {
      if (signal?.aborted) {
        return null;
      }
      throw new ApiError(
        502,
        'SSE stream terminated with malformed or truncated data frame before completion.',
        { code: 'STREAM_TRUNCATED' }
      );
    }
  };

  try {
    while (true) {
      if (signal?.aborted) {
        return;
      }
      const { done, value } = await reader.read();
      if (signal?.aborted) {
        return;
      }
      if (done) {
        buffer += decoder.decode();
        if (buffer.trim()) {
          const trailingLines = buffer.split('\n');
          buffer = '';
          for (const trailingLine of trailingLines) {
            if (signal?.aborted) {
              return;
            }
            const chunk = parseSseLine(trailingLine);
            if (chunk) {
              if (chunk.type === 'done' || chunk.type === 'error') {
                receivedTerminalFrame = true;
              }
              yield chunk;
            }
          }
        }
        break;
      }

      buffer += decoder.decode(value, { stream: true });

      const lines = buffer.split('\n');
      buffer = lines.pop() || '';

      for (const line of lines) {
        if (signal?.aborted) {
          return;
        }
        const chunk = parseSseLine(line);
        if (chunk) {
          if (signal?.aborted) {
            return;
          }
          if (chunk.type === 'done' || chunk.type === 'error') {
            receivedTerminalFrame = true;
          }
          yield chunk;
        }
      }
    }

    if (!signal?.aborted && !receivedTerminalFrame) {
      throw new ApiError(
        502,
        'SSE stream closed unexpectedly before receiving completion frame (response may be truncated).',
        { code: 'STREAM_TRUNCATED' }
      );
    }
  } finally {
    signal?.removeEventListener('abort', onAbort);
    reader.releaseLock();
  }
}

// ============== Mentionable Items ==============

export async function getMentionableItems(
  projectId: string,
  query?: string,
  signal?: AbortSignal
): Promise<MentionablesResponse> {
  const scopedId = requireClientProjectScope(projectId, 'getMentionableItems');
  const params = new URLSearchParams({ project_id: scopedId });
  if (query) params.append('query', query);

  const response = await authenticatedFetch(`${API_BASE_URL}/api/chat/mentionables?${params}`, {
    signal,
  });
  return handleResponse<MentionablesResponse>(response);
}

export const projectsApi = {
  seedLineageDemo: (signal?: AbortSignal) => api.seedLineageDemo(signal),
  getLineage: (
    projectId: string,
    focusDatasetId?: string | null,
    signal?: AbortSignal
  ) => api.getProjectLineage(projectId, focusDatasetId, signal),
};

export {
  ApiError,
  authenticatedFetch,
  buildAuthenticatedRequestInit,
  getTrialAuthToken,
  request,
  setTrialAuthToken,
  TRIAL_AUTH_SESSION_STORAGE_KEY,
};
