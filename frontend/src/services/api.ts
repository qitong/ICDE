import type { ApprovalItem, HarnessStatus } from '../types';
import type {
  Dataset,
  DatasetFile,
  FilePreview,
  Script,
  ScriptCreate,
  DeriveDatasetRequest,
  DatasetLineage,
  Project,
  ProjectCreate,
  ProjectTree,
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
} from '../types';

const API_BASE_URL = ((import.meta.env.VITE_API_BASE_URL as string | undefined) ?? '').replace(/\/$/, '');

class ApiError extends Error {
  status: number;
  code?: string;
  opId?: string;
  reconciliationStatus?: string;

  constructor(
    status: number,
    message: string,
    extra?: { code?: string; opId?: string; reconciliationStatus?: string }
  ) {
    super(message);
    this.status = status;
    this.name = 'ApiError';
    this.code = extra?.code;
    this.opId = extra?.opId;
    this.reconciliationStatus = extra?.reconciliationStatus;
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
    throw new ApiError(response.status, formatErrorMessage(response.status, errorData), {
      code: typeof errorData.code === 'string' ? errorData.code : undefined,
      opId: typeof errorData.op_id === 'string' ? errorData.op_id : undefined,
      reconciliationStatus:
        typeof errorData.reconciliation_status === 'string'
          ? errorData.reconciliation_status
          : undefined,
    });
  }

  // Handle 204 No Content
  if (response.status === 204) {
    return undefined as T;
  }

  return response.json();
}

interface CreateDatasetOptions {
  name: string;
  description?: string;
  parent_dataset_id?: string;
  crf_version?: string;
  patient_id_column?: string;
  project_id?: string;
  study_name?: string;
  version_name?: string;
}

interface ScopedListOptions {
  projectId?: string;
  unassignedOnly?: boolean;
}

export const api = {
  // Projects
  async createProject(project: ProjectCreate): Promise<Project> {
    const response = await fetch(`${API_BASE_URL}/api/projects`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(project),
    });
    return handleResponse<Project>(response);
  },

  async listProjects(): Promise<Project[]> {
    const response = await fetch(`${API_BASE_URL}/api/projects`);
    return handleResponse<Project[]>(response);
  },

  async listUnassignedAssets(): Promise<UnassignedAssets> {
    const response = await fetch(`${API_BASE_URL}/api/projects/unassigned`);
    return handleResponse<UnassignedAssets>(response);
  },

  async getProject(id: string): Promise<Project> {
    const response = await fetch(`${API_BASE_URL}/api/projects/${id}`);
    return handleResponse<Project>(response);
  },

  async updateProject(id: string, data: Partial<ProjectCreate>): Promise<Project> {
    const response = await fetch(`${API_BASE_URL}/api/projects/${id}`, {
      method: 'PUT',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(data),
    });
    return handleResponse<Project>(response);
  },

  async deleteProject(id: string): Promise<void> {
    const response = await fetch(`${API_BASE_URL}/api/projects/${id}`, {
      method: 'DELETE',
    });
    return handleResponse<void>(response);
  },

  async getProjectTree(projectId: string): Promise<ProjectTree> {
    const response = await fetch(`${API_BASE_URL}/api/projects/${projectId}/tree`);
    return handleResponse<ProjectTree>(response);
  },

  // Datasets
  async createDataset(options: CreateDatasetOptions): Promise<Dataset> {
    const response = await fetch(`${API_BASE_URL}/api/datasets`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(options),
    });
    return handleResponse<Dataset>(response);
  },

  async listDatasets(options?: ScopedListOptions): Promise<Dataset[]> {
    const params = new URLSearchParams();
    if (options?.unassignedOnly) {
      params.set('unassigned_only', 'true');
    } else if (options?.projectId) {
      params.set('project_id', options.projectId);
    }
    const qs = params.toString();
    const response = await fetch(`${API_BASE_URL}/api/datasets${qs ? `?${qs}` : ''}`);
    return handleResponse<Dataset[]>(response);
  },

  async getDataset(id: string, projectId?: string): Promise<Dataset> {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    const response = await fetch(`${API_BASE_URL}/api/datasets/${id}${qs}`);
    return handleResponse<Dataset>(response);
  },

  async deleteDataset(id: string, projectId?: string): Promise<void> {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    const response = await fetch(`${API_BASE_URL}/api/datasets/${id}${qs}`, {
      method: 'DELETE',
    });
    return handleResponse<void>(response);
  },

  async assignDatasetToProject(datasetId: string, projectId: string): Promise<Dataset> {
    const response = await fetch(`${API_BASE_URL}/api/datasets/${datasetId}/assign-project`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ project_id: projectId }),
    });
    return handleResponse<Dataset>(response);
  },

  async setDatasetRelationship(
    datasetId: string,
    request: SetRelationshipRequest,
    projectId?: string
  ): Promise<Dataset> {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    const response = await fetch(
      `${API_BASE_URL}/api/datasets/${datasetId}/relationship${qs}`,
      {
        method: 'PUT',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(request),
      }
    );
    return handleResponse<Dataset>(response);
  },

  // Files
  async uploadFiles(datasetId: string, files: File[]): Promise<DatasetFile[]> {
    const formData = new FormData();
    files.forEach((file) => {
      formData.append('files', file);
    });

    const response = await fetch(
      `${API_BASE_URL}/api/datasets/${datasetId}/files`,
      {
        method: 'POST',
        body: formData,
      }
    );
    return handleResponse<DatasetFile[]>(response);
  },

  async getFilePreview(datasetId: string, fileId: string, projectId?: string): Promise<FilePreview> {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    const response = await fetch(
      `${API_BASE_URL}/api/datasets/${datasetId}/files/${fileId}/preview${qs}`
    );
    return handleResponse<FilePreview>(response);
  },

  async reparseFile(datasetId: string, fileId: string): Promise<DatasetFile> {
    const response = await fetch(
      `${API_BASE_URL}/api/datasets/${datasetId}/files/${fileId}/reparse`,
      { method: 'POST' }
    );
    return handleResponse<DatasetFile>(response);
  },

  async reparseAllFiles(datasetId: string): Promise<DatasetFile[]> {
    const response = await fetch(
      `${API_BASE_URL}/api/datasets/${datasetId}/reparse-all`,
      { method: 'POST' }
    );
    return handleResponse<DatasetFile[]>(response);
  },

  // Dataset Versioning
  async getDatasetVersions(datasetId: string, projectId?: string): Promise<Dataset[]> {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    const response = await fetch(
      `${API_BASE_URL}/api/datasets/${datasetId}/versions${qs}`
    );
    return handleResponse<Dataset[]>(response);
  },

  // Dataset Derivation
  async deriveDataset(
    sourceDatasetId: string,
    request: DeriveDatasetRequest,
    projectId?: string
  ): Promise<Dataset> {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    const response = await fetch(
      `${API_BASE_URL}/api/datasets/${sourceDatasetId}/derive${qs}`,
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

  async getDerivedDatasets(datasetId: string, projectId?: string): Promise<Dataset[]> {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    const response = await fetch(
      `${API_BASE_URL}/api/datasets/${datasetId}/derived${qs}`
    );
    return handleResponse<Dataset[]>(response);
  },

  // Dataset Lineage
  async getDatasetLineage(datasetId: string, projectId?: string): Promise<DatasetLineage> {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    const response = await fetch(
      `${API_BASE_URL}/api/datasets/${datasetId}/lineage${qs}`
    );
    return handleResponse<DatasetLineage>(response);
  },

  // Scripts
  async createScript(script: ScriptCreate): Promise<Script> {
    const response = await fetch(`${API_BASE_URL}/api/scripts`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(script),
    });
    return handleResponse<Script>(response);
  },

  async listScripts(options?: ScopedListOptions): Promise<Script[]> {
    const params = new URLSearchParams();
    if (options?.unassignedOnly) {
      params.set('unassigned_only', 'true');
    } else if (options?.projectId) {
      params.set('project_id', options.projectId);
    }
    const qs = params.toString();
    const response = await fetch(`${API_BASE_URL}/api/scripts${qs ? `?${qs}` : ''}`);
    return handleResponse<Script[]>(response);
  },

  async getScript(id: string, projectId?: string): Promise<Script> {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    const response = await fetch(`${API_BASE_URL}/api/scripts/${id}${qs}`);
    return handleResponse<Script>(response);
  },

  async searchScripts(query: string, projectId?: string): Promise<Script[]> {
    const params = new URLSearchParams({ q: query });
    if (projectId) params.set('project_id', projectId);
    const response = await fetch(`${API_BASE_URL}/api/scripts/search?${params}`);
    return handleResponse<Script[]>(response);
  },

  async updateScript(id: string, data: Partial<ScriptCreate>, projectId?: string): Promise<Script> {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    const response = await fetch(`${API_BASE_URL}/api/scripts/${id}${qs}`, {
      method: 'PUT',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(data),
    });
    return handleResponse<Script>(response);
  },

  async deleteScript(id: string, projectId?: string): Promise<void> {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    const response = await fetch(`${API_BASE_URL}/api/scripts/${id}${qs}`, {
      method: 'DELETE',
    });
    return handleResponse<void>(response);
  },

  async assignScriptToProject(scriptId: string, projectId: string): Promise<Script> {
    const response = await fetch(`${API_BASE_URL}/api/scripts/${scriptId}/assign-project`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ project_id: projectId }),
    });
    return handleResponse<Script>(response);
  },

  // ============== Chat ==============

  async sendMessage(request: ChatRequest): Promise<ChatResponse> {
    const response = await fetch(`${API_BASE_URL}/api/chat/message`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(request),
    });
    return handleResponse<ChatResponse>(response);
  },

  async listConversations(projectId?: string, limit = 50): Promise<Conversation[]> {
    const params = new URLSearchParams();
    if (projectId) params.append('project_id', projectId);
    params.append('limit', String(limit));

    const response = await fetch(
      `${API_BASE_URL}/api/chat/conversations?${params}`
    );
    return handleResponse<Conversation[]>(response);
  },

  async getConversation(
    conversationId: string,
    projectId?: string
  ): Promise<ConversationWithMessages> {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    const response = await fetch(
      `${API_BASE_URL}/api/chat/conversations/${conversationId}${qs}`
    );
    return handleResponse<ConversationWithMessages>(response);
  },

  async deleteConversation(conversationId: string, projectId?: string): Promise<void> {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    const response = await fetch(
      `${API_BASE_URL}/api/chat/conversations/${conversationId}${qs}`,
      { method: 'DELETE' }
    );
    return handleResponse<void>(response);
  },

  // ============== LLM Settings ==============

  async getLLMSettings(): Promise<LLMSettings> {
    const response = await fetch(`${API_BASE_URL}/api/settings/llm`);
    return handleResponse<LLMSettings>(response);
  },

  async updateLLMSettings(settings: LLMSettingsUpdate): Promise<LLMSettings> {
    const response = await fetch(`${API_BASE_URL}/api/settings/llm`, {
      method: 'PUT',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(settings),
    });
    return handleResponse<LLMSettings>(response);
  },

  async validateLLMApiKey(provider: string): Promise<ApiKeyValidation> {
    const response = await fetch(
      `${API_BASE_URL}/api/settings/llm/${provider}/validate`,
      { method: 'POST' }
    );
    return handleResponse<ApiKeyValidation>(response);
  },

  // ============== Agent Harness ==============

  async getHarnessStatus(): Promise<HarnessStatus> {
    const response = await fetch(`${API_BASE_URL}/api/harness/status`);
    return handleResponse<HarnessStatus>(response);
  },

  async resolveHarnessApproval(
    approvalId: string,
    payload: {
      decision: 'approved' | 'rejected';
      selected_option?: string;
      comment?: string;
    }
  ): Promise<ApprovalItem> {
    const response = await fetch(
      `${API_BASE_URL}/api/harness/approvals/${encodeURIComponent(approvalId)}`,
      {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(payload),
      }
    );
    return handleResponse<ApprovalItem>(response);
  },
};

// ============== Streaming Chat ==============

export async function* streamChatMessage(
  request: ChatRequest
): AsyncGenerator<StreamChunk, void, unknown> {
  const response = await fetch(`${API_BASE_URL}/api/chat/stream`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(request),
  });

  if (!response.ok) {
    const errorData = (await response.json().catch(() => ({}))) as Record<string, unknown>;
    throw new ApiError(response.status, formatErrorMessage(response.status, errorData));
  }

  const reader = response.body?.getReader();
  if (!reader) {
    throw new Error('No response body');
  }

  const decoder = new TextDecoder();
  let buffer = '';

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });

      const lines = buffer.split('\n');
      buffer = lines.pop() || '';

      for (const line of lines) {
        if (line.startsWith('data: ')) {
          const data = line.slice(6).trim();
          if (data) {
            try {
              const chunk = JSON.parse(data) as StreamChunk;
              yield chunk;
            } catch (e) {
              console.error('Failed to parse SSE data:', data, e);
            }
          }
        }
      }
    }
  } finally {
    reader.releaseLock();
  }
}

// ============== Mentionable Items ==============

export async function getMentionableItems(
  projectId?: string,
  query?: string
): Promise<MentionablesResponse> {
  const params = new URLSearchParams();
  if (projectId) params.append('project_id', projectId);
  if (query) params.append('query', query);

  const response = await fetch(
    `${API_BASE_URL}/api/chat/mentionables?${params}`
  );
  return handleResponse<MentionablesResponse>(response);
}

export { ApiError };
