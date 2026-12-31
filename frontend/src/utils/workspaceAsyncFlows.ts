import type {
  AppAction,
  ChatRequest,
  ColumnInfo,
  Conversation,
  ConversationWithMessages,
  Dataset,
  DatasetCatalogUpdateRequest,
  DatasetFile,
  DatasetLineage,
  FilePreview,
  HarnessStatus,
  MentionableItem,
  MentionablesResponse,
  MentionRef,
  Message,
  Project,
  ProjectTree,
  ReferenceDocumentSummary,
  Script,
  ScriptCreate,
  SeedSyntheticDemoResponse,
  StreamChunk,
  ToolCallStatus,
  UnassignedAssets,
} from '../types';
import {
  executeTwoStepDelete,
  isAbortError,
  ProjectEpochCoordinator,
} from './workspaceState';
import { rehydrateConversationDetail } from './sessionAudit';

export interface ScopedWorkspaceApi {
  listProjects: (signal?: AbortSignal) => Promise<Project[]>;
  deleteProject: (id: string) => Promise<void>;
  listUnassignedAssets: (signal?: AbortSignal) => Promise<UnassignedAssets>;
  listDatasets: (
    options: { projectId?: string; unassignedOnly?: boolean },
    signal?: AbortSignal
  ) => Promise<Dataset[]>;
  listScripts: (
    options: { projectId?: string; unassignedOnly?: boolean },
    signal?: AbortSignal
  ) => Promise<Script[]>;
  listReferences?: (
    projectId: string,
    signal?: AbortSignal
  ) => Promise<ReferenceDocumentSummary[]>;
  getProjectTree: (projectId: string, signal?: AbortSignal) => Promise<ProjectTree>;
  getDatasetLineage: (
    datasetId: string,
    projectId: string,
    signal?: AbortSignal
  ) => Promise<DatasetLineage>;
  listConversations: (
    projectId: string,
    limit?: number,
    signal?: AbortSignal
  ) => Promise<Conversation[]>;
  getConversation: (
    conversationId: string,
    projectId: string,
    signal?: AbortSignal
  ) => Promise<ConversationWithMessages>;
  deleteConversation: (conversationId: string, projectId: string) => Promise<void>;
}

export type StreamChatFn = (
  request: ChatRequest,
  signal?: AbortSignal
) => AsyncIterable<StreamChunk>;

export type FetchMentionablesFn = (
  projectId: string,
  query?: string,
  signal?: AbortSignal
) => Promise<MentionablesResponse>;

export class ChatStreamError extends Error {
  code?: string;

  constructor(message: string, code?: string) {
    super(message);
    this.name = 'ChatStreamError';
    this.code = code;
  }
}

/**
 * Monotonic sequence + `AbortController` coordinator for `GET /api/harness/status`
 * ensuring out-of-order / stale responses from Project A never overwrite Project B's
 * `CapabilitiesDrawer` or header harness state after a project switch.
 */
export class HarnessStatusRequestTracker {
  private seq = 0;
  private activeController: AbortController | null = null;
  private lastProjectId: string | null | undefined = undefined;

  abortActive(): void {
    if (this.activeController) {
      this.activeController.abort();
      this.activeController = null;
    }
  }

  async fetchLatest(params: {
    projectId: string | null;
    getActiveProjectId: () => string | null;
    fetchStatus: (projectId: string | null, signal: AbortSignal) => Promise<HarnessStatus>;
    onLoading: (loading: boolean) => void;
    onResolved: (status: HarnessStatus) => void;
    onReset?: () => void;
    onError?: (errorMessage: string | null) => void;
  }): Promise<void> {
    const {
      projectId,
      getActiveProjectId,
      fetchStatus,
      onLoading,
      onResolved,
      onReset,
      onError,
    } = params;
    this.abortActive();
    this.seq += 1;
    const capturedSeq = this.seq;
    const projectChanged =
      this.lastProjectId !== undefined && this.lastProjectId !== projectId;
    this.lastProjectId = projectId;
    const controller = new AbortController();
    this.activeController = controller;

    const isLatest = () =>
      !controller.signal.aborted &&
      this.seq === capturedSeq &&
      getActiveProjectId() === projectId;

    await Promise.resolve();
    if (!isLatest()) {
      return;
    }
    if (projectChanged) {
      onReset?.();
    }
    onError?.(null);
    onLoading(true);

    try {
      const status = await fetchStatus(projectId, controller.signal);
      if (!isLatest()) {
        return;
      }
      onError?.(null);
      onResolved(status);
    } catch (error) {
      if (!isLatest() || isAbortError(error)) {
        return;
      }
      onReset?.();
      const message =
        error instanceof Error && error.message.trim()
          ? error.message.trim()
          : '获取工具底座状态失败，请稍后重试';
      onError?.(message);
    } finally {
      if (this.activeController === controller) {
        this.activeController = null;
      }
      if (this.seq === capturedSeq && getActiveProjectId() === projectId) {
        onLoading(false);
      }
    }
  }
}

export async function runSeedSyntheticDemoFlow(params: {
  coordinator: ProjectEpochCoordinator;
  dispatch: (action: AppAction) => void;
  api: Pick<
    ScopedWorkspaceApi,
    | 'listProjects'
    | 'listDatasets'
    | 'listScripts'
    | 'getProjectTree'
    | 'listConversations'
    | 'listUnassignedAssets'
  > &
    Partial<Pick<ScopedWorkspaceApi, 'listReferences'>> & {
      seedSyntheticDemo: (signal?: AbortSignal) => Promise<SeedSyntheticDemoResponse>;
    };
  persistProjectId?: (projectId: string | null) => void;
}): Promise<SeedSyntheticDemoResponse> {
  const { coordinator, dispatch, api, persistProjectId } = params;
  const op = coordinator.beginOperation('seedSyntheticDemo', coordinator.currentProjectId);
  const createAbortError = () =>
    typeof DOMException !== 'undefined'
      ? new DOMException('The operation was aborted.', 'AbortError')
      : Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' });

  let seeded: SeedSyntheticDemoResponse;
  let projects: Project[];
  try {
    if (!op.isCurrent()) {
      throw createAbortError();
    }
    seeded = await api.seedSyntheticDemo(op.signal);
    if (!op.isCurrent()) {
      throw createAbortError();
    }
    projects = await api.listProjects(op.signal);
    if (!op.isCurrent()) {
      throw createAbortError();
    }
  } finally {
    op.release();
  }

  dispatch({ type: 'SET_PROJECTS', payload: projects });
  await runSwitchProjectFlow({
    projectId: seeded.project.id,
    coordinator,
    dispatch,
    api,
    persistProjectId,
  });
  return seeded;
}

export async function runSwitchProjectFlow(params: {
  projectId: string | null;
  coordinator: ProjectEpochCoordinator;
  dispatch: (action: AppAction) => void;
  api: Pick<
    ScopedWorkspaceApi,
    | 'listDatasets'
    | 'listScripts'
    | 'getProjectTree'
    | 'listConversations'
    | 'listUnassignedAssets'
  > &
    Partial<Pick<ScopedWorkspaceApi, 'getConversation' | 'listReferences'>>;
  persistProjectId?: (projectId: string | null) => void;
  preferredConversationId?: string | null;
  persistActiveConversationId?: (projectId: string, conversationId: string | null) => void;
}): Promise<void> {
  const {
    projectId,
    coordinator,
    dispatch,
    api,
    persistProjectId,
    preferredConversationId,
    persistActiveConversationId,
  } = params;
  const op = coordinator.advanceAndBeginSwitch(projectId);
  dispatch({ type: 'RESET_PROJECT_WORKSPACE', payload: projectId });
  persistProjectId?.(projectId);

  try {
    if (!projectId) {
      const unassigned = await api.listUnassignedAssets(op.signal);
      if (!op.isCurrent()) return;
      dispatch({
        type: 'SET_UNASSIGNED_ASSETS',
        payload: {
          datasets: unassigned.datasets,
          scripts: unassigned.scripts,
        },
      });
      return;
    }

    const [datasetsRes, scriptsRes, refsRes, treeRes, convsRes, unassignedRes] =
      await Promise.allSettled([
        api.listDatasets({ projectId }, op.signal),
        api.listScripts({ projectId }, op.signal),
        typeof api.listReferences === 'function'
          ? api.listReferences(projectId, op.signal)
          : Promise.resolve([] as ReferenceDocumentSummary[]),
        api.getProjectTree(projectId, op.signal),
        api.listConversations(projectId, 50, op.signal),
        api.listUnassignedAssets(op.signal),
      ]);

    if (!op.isCurrent()) {
      return;
    }

    if (datasetsRes.status === 'fulfilled') {
      dispatch({ type: 'SET_DATASETS', payload: datasetsRes.value });
    }
    if (scriptsRes.status === 'fulfilled') {
      dispatch({ type: 'SET_SCRIPTS', payload: scriptsRes.value });
    }
    if (refsRes.status === 'fulfilled') {
      dispatch({ type: 'SET_REFERENCES', payload: refsRes.value });
    }
    if (treeRes.status === 'fulfilled') {
      dispatch({ type: 'SET_PROJECT_TREE', payload: treeRes.value });
    }
    if (convsRes.status === 'fulfilled') {
      dispatch({ type: 'SET_CONVERSATIONS', payload: convsRes.value });
      if (
        preferredConversationId &&
        typeof api.getConversation === 'function' &&
        convsRes.value.some((c) => c.id === preferredConversationId)
      ) {
        await runRestoreConversationFlow({
          conversationId: preferredConversationId,
          activeProjectId: projectId,
          coordinator,
          dispatch,
          api: { getConversation: api.getConversation },
          persistActiveConversationId,
        });
      }
    }
    if (unassignedRes.status === 'fulfilled') {
      dispatch({
        type: 'SET_UNASSIGNED_ASSETS',
        payload: {
          datasets: unassignedRes.value.datasets,
          scripts: unassignedRes.value.scripts,
        },
      });
    }
  } catch (error) {
    if (!op.isCurrent() || isAbortError(error)) return;
    console.error('Failed to switch project workspace:', error);
  } finally {
    op.release();
  }
}

export async function runLoadConversationsFlow(params: {
  targetProjectId: string | null;
  coordinator: ProjectEpochCoordinator;
  dispatch: (action: AppAction) => void;
  api: Pick<ScopedWorkspaceApi, 'listConversations'>;
}): Promise<void> {
  const { targetProjectId, coordinator, dispatch, api } = params;
  if (!targetProjectId) {
    if (coordinator.currentProjectId === null) {
      dispatch({ type: 'SET_CONVERSATIONS', payload: [] });
    }
    return;
  }

  const op = coordinator.beginOperation('conversations', targetProjectId);
  if (!op.isCurrent()) {
    op.release();
    return;
  }

  dispatch({ type: 'SET_CONVERSATIONS_LOADING', payload: true });
  try {
    const list = await api.listConversations(targetProjectId, 50, op.signal);
    if (!op.isCurrent()) return;
    dispatch({ type: 'SET_CONVERSATIONS', payload: list });
  } catch (error) {
    if (!op.isCurrent() || isAbortError(error)) return;
    console.error('Failed to load conversations:', error);
  } finally {
    if (op.isCurrent()) {
      dispatch({ type: 'SET_CONVERSATIONS_LOADING', payload: false });
    }
    op.release();
  }
}

export async function runRestoreConversationFlow(params: {
  conversationId: string;
  activeProjectId: string | null;
  coordinator: ProjectEpochCoordinator;
  dispatch: (action: AppAction) => void;
  api: Pick<ScopedWorkspaceApi, 'getConversation'>;
  persistActiveConversationId?: (projectId: string, conversationId: string | null) => void;
}): Promise<void> {
  const {
    conversationId,
    activeProjectId,
    coordinator,
    dispatch,
    api,
    persistActiveConversationId,
  } = params;
  if (!activeProjectId) {
    throw new Error('请先选择课题项目后再恢复历史会话');
  }

  // Abort any streaming chat or stale audit fetch before restoring another conversation
  coordinator.abortKeys(['chatStream', 'sessionAudit']);
  const op = coordinator.beginOperation('restoreConversation', activeProjectId);
  if (!op.isCurrent()) {
    op.release();
    return;
  }

  try {
    const detail = await api.getConversation(
      conversationId,
      activeProjectId,
      op.signal
    );
    if (!op.isCurrent()) return;
    if (detail.id !== conversationId) return;
    if (detail.project_id && detail.project_id !== activeProjectId) return;

    const restoredMessages = rehydrateConversationDetail(detail);
    dispatch({
      type: 'RESTORE_CONVERSATION',
      payload: {
        conversationId: detail.id,
        messages: restoredMessages,
      },
    });
    persistActiveConversationId?.(activeProjectId, detail.id);
  } catch (error) {
    if (!op.isCurrent() || isAbortError(error)) {
      return;
    }
    throw error;
  } finally {
    op.release();
  }
}

export async function runSendMessageStreamFlow(params: {
  content: string;
  mentions?: MentionRef[];
  activeProjectId: string | null;
  currentConversationId: string | null;
  currentProvider: string;
  selectedDatasetId: string | null;
  coordinator: ProjectEpochCoordinator;
  dispatch: (action: AppAction) => void;
  api: Pick<
    ScopedWorkspaceApi,
    'listDatasets' | 'getProjectTree' | 'getDatasetLineage' | 'listScripts'
  >;
  streamChat: StreamChatFn;
  onTurnSettled?: (projectId: string) => void;
}): Promise<void> {
  const {
    content,
    mentions = [],
    activeProjectId,
    currentConversationId,
    currentProvider,
    selectedDatasetId,
    coordinator,
    dispatch,
    api,
    streamChat,
    onTurnSettled,
  } = params;

  if (!activeProjectId) {
    const noticeText = '请先在顶栏选择或创建一个课题项目空间（Project）后再发起分析对话。';
    const systemNotice: Message = {
      id: Date.now().toString(),
      role: 'assistant',
      content: noticeText,
      timestamp: new Date(),
      status: 'error',
      errorCode: 'PROJECT_SCOPE_REQUIRED',
      errorDetail: noticeText,
    };
    dispatch({ type: 'ADD_MESSAGE', payload: systemNotice });
    return;
  }

  const op = coordinator.beginOperation('chatStream', activeProjectId);
  if (!op.isCurrent()) {
    op.release();
    return;
  }

  const userMessage: Message = {
    id: Date.now().toString(),
    role: 'user',
    content,
    timestamp: new Date(),
    status: 'complete',
  };
  dispatch({ type: 'ADD_MESSAGE', payload: userMessage });
  dispatch({ type: 'SET_PROCESSING', payload: true });

  const assistantMessage: Message = {
    id: (Date.now() + 1).toString(),
    role: 'assistant',
    content: '',
    timestamp: new Date(),
    status: 'pending',
  };
  dispatch({ type: 'ADD_MESSAGE', payload: assistantMessage });

  try {
    const stream = streamChat(
      {
        message: content,
        mentions,
        conversation_id: currentConversationId || undefined,
        provider: currentProvider,
        project_id: activeProjectId,
        stream: true,
        mode: 'harness',
      },
      op.signal
    );

    let resolvedConversationId = currentConversationId;
    let receivedDoneFrame = false;

    for await (const chunk of stream) {
      if (!op.isCurrent()) {
        return;
      }

      if (chunk.conversation_id && !resolvedConversationId) {
        resolvedConversationId = chunk.conversation_id;
        dispatch({ type: 'SET_CONVERSATION_ID', payload: chunk.conversation_id });
      }

      if (
        chunk.type === 'execution_mode' &&
        (chunk.execution_mode === 'opencode_harness' ||
          chunk.execution_mode === 'direct_llm_fallback')
      ) {
        dispatch({
          type: 'SET_LAST_MESSAGE_EXECUTION_MODE',
          payload: {
            executionMode: chunk.execution_mode,
            degradedReason: chunk.degraded_reason ?? null,
          },
        });
      } else if (
        (chunk.type === 'content' || chunk.type === 'text_delta') &&
        (chunk.content || chunk.delta)
      ) {
        dispatch({
          type: 'UPDATE_LAST_MESSAGE',
          payload: { content: (chunk.content ?? chunk.delta) || '' },
        });
      } else if (chunk.type === 'tool_call' && chunk.call_id && chunk.tool_name) {
        const normStatus: ToolCallStatus =
          chunk.status === 'completed'
            ? 'completed'
            : chunk.status === 'error'
            ? 'error'
            : 'started';
        dispatch({
          type: 'UPSERT_LAST_MESSAGE_TOOL_CALL',
          payload: {
            call_id: chunk.call_id,
            tool_name: chunk.tool_name,
            status: normStatus,
            summary: chunk.summary || `${chunk.tool_name} (${normStatus})`,
            arguments: chunk.arguments,
            output: chunk.output,
            duration_ms: chunk.duration_ms,
          },
        });
      } else if (chunk.type === 'approval_required' && chunk.approval_id) {
        dispatch({
          type: 'UPSERT_LAST_MESSAGE_APPROVAL',
          payload: {
            approval_id: chunk.approval_id,
            action: chunk.action || 'clinical_confirmation',
            title: chunk.title || 'Confirmation Required',
            summary: chunk.summary || '',
            options:
              chunk.options && chunk.options.length > 0
                ? chunk.options
                : ['Approve', 'Reject'],
            status: 'pending',
          },
        });
      } else if (chunk.type === 'workspace_event') {
        if (
          chunk.event_name === 'dataset_derived' ||
          chunk.event_name === 'lineage_updated' ||
          chunk.event_name === 'canvas_updated'
        ) {
          const dsSubOp = coordinator.beginOperation(undefined, activeProjectId);
          void api
            .listDatasets({ projectId: activeProjectId }, dsSubOp.signal)
            .then((datasets) => {
              if (dsSubOp.isCurrent()) {
                dispatch({ type: 'SET_DATASETS', payload: datasets });
              }
            })
            .catch(() => {})
            .finally(() => dsSubOp.release());

          const treeSubOp = coordinator.beginOperation(undefined, activeProjectId);
          void api
            .getProjectTree(activeProjectId, treeSubOp.signal)
            .then((tree) => {
              if (treeSubOp.isCurrent()) {
                dispatch({ type: 'SET_PROJECT_TREE', payload: tree });
              }
            })
            .catch(() => {})
            .finally(() => treeSubOp.release());

          const lineageTarget = selectedDatasetId || chunk.dataset_id;
          if (lineageTarget) {
            const linSubOp = coordinator.beginOperation(undefined, activeProjectId);
            void api
              .getDatasetLineage(lineageTarget, activeProjectId, linSubOp.signal)
              .then((meta) => {
                if (
                  linSubOp.isCurrent() &&
                  (!selectedDatasetId || selectedDatasetId === lineageTarget)
                ) {
                  dispatch({ type: 'SET_METADATA_DATA', payload: meta });
                }
              })
              .catch(() => {})
              .finally(() => linSubOp.release());
          }
        }
        if (chunk.event_name === 'script_saved' || chunk.event_name === 'canvas_updated') {
          const scSubOp = coordinator.beginOperation(undefined, activeProjectId);
          void api
            .listScripts({ projectId: activeProjectId }, scSubOp.signal)
            .then((scripts) => {
              if (scSubOp.isCurrent()) {
                dispatch({ type: 'SET_SCRIPTS', payload: scripts });
              }
            })
            .catch(() => {})
            .finally(() => scSubOp.release());
        }
      } else if (chunk.type === 'done') {
        receivedDoneFrame = true;
        if (chunk.conversation_id && !resolvedConversationId) {
          resolvedConversationId = chunk.conversation_id;
          dispatch({ type: 'SET_CONVERSATION_ID', payload: chunk.conversation_id });
        }
        dispatch({ type: 'COMPLETE_LAST_MESSAGE' });
      } else if (chunk.type === 'error') {
        throw new ChatStreamError(chunk.error || 'Streaming error', chunk.code);
      }
    }

    if (!op.isCurrent()) {
      return;
    }

    if (!receivedDoneFrame) {
      throw new ChatStreamError(
        'SSE stream closed unexpectedly before receiving completion frame (response may be truncated).',
        'STREAM_TRUNCATED'
      );
    }

    dispatch({ type: 'COMPLETE_LAST_MESSAGE' });
    dispatch({ type: 'SET_PROCESSING', payload: false });
    onTurnSettled?.(activeProjectId);
  } catch (error) {
    if (!op.isCurrent() || isAbortError(error)) {
      return;
    }
    const errorMessage =
      error instanceof Error ? error.message : 'An unexpected API error occurred';
    const rawCode = (error as { code?: unknown } | null)?.code;
    const errorCode = typeof rawCode === 'string' && rawCode.trim() ? rawCode.trim() : undefined;

    dispatch({
      type: 'FAIL_LAST_MESSAGE',
      payload: {
        content:
          `Unable to complete AI assistant request: ${errorMessage}.\n\n` +
          `Zero-Mock Policy: ICDE never fabricates clinical trial statistics when the LLM service is unavailable. ` +
          `Please configure a valid LLM API key in Settings or retry after checking connectivity.`,
        errorCode,
        errorDetail: errorMessage,
        retryPayload: {
          content,
          mentions: [...mentions],
        },
      },
    });
    dispatch({ type: 'SET_PROCESSING', payload: false });
    onTurnSettled?.(activeProjectId);
  } finally {
    op.release();
  }
}

export function flattenMentionablesResponse(
  result: MentionablesResponse
): MentionableItem[] {
  return [
    ...result.datasets.map((d) => ({
      type: 'dataset' as const,
      id: d.id,
      name: d.name,
      path: d.path,
      metadata: {
        row_count: d.row_count,
        column_count: d.column_count,
        study_name: d.study_name,
        version_name: d.version_name,
      },
    })),
    ...result.files.map((f) => ({
      type: 'file' as const,
      id: f.id,
      name: f.name,
      path: f.path,
      metadata: {
        row_count: f.row_count,
        column_count: f.column_count,
        file_type: f.file_type,
      },
    })),
    ...result.scripts.map((s) => ({
      type: 'script' as const,
      id: s.id,
      name: s.display_name || s.name,
      path: s.path,
      metadata: {
        description: s.description,
        language: s.language,
      },
    })),
    ...(result.references || []).map((r) => ({
      type: 'reference' as const,
      id: r.id,
      name: r.name,
      path: r.path,
      metadata: {
        title: r.title,
        file_type: r.file_type,
        page_count: r.page_count,
        section_count: r.section_count,
        has_text_layer: r.has_text_layer,
        parse_status: r.parse_status,
        description: r.title && r.title !== r.name ? r.title : undefined,
      },
    })),
  ];
}

export function runFetchMentionablesFlow(params: {
  activeProjectId: string;
  query: string;
  coordinator: ProjectEpochCoordinator;
  fetchMentionables: FetchMentionablesFn;
  onLoading: (loading: boolean) => void;
  onResolved: (items: MentionableItem[]) => void;
  onError?: (error: unknown) => void;
}): { promise: Promise<void>; abort: () => void } {
  const {
    activeProjectId,
    query,
    coordinator,
    fetchMentionables,
    onLoading,
    onResolved,
    onError,
  } = params;

  const op = coordinator.beginOperation('mentionables', activeProjectId);

  const promise = (async () => {
    if (!op.isCurrent()) {
      op.release();
      return;
    }
    onLoading(true);
    try {
      const result = await fetchMentionables(activeProjectId, query, op.signal);
      if (!op.isCurrent()) return;
      onResolved(flattenMentionablesResponse(result));
    } catch (error) {
      if (!op.isCurrent() || isAbortError(error)) return;
      onError?.(error);
      onResolved([]);
    } finally {
      if (op.isCurrent()) {
        onLoading(false);
      }
      op.release();
    }
  })();

  return {
    promise,
    abort: () => op.abort(),
  };
}

export async function runTwoStepProjectDeleteDecision(params: {
  projects: Project[];
  targetProject: Project;
  decision: 'cancel' | 'confirm';
  deleteProjectWorkspace: (projectId: string) => Promise<void>;
}): Promise<{
  executed: boolean;
  confirmTarget: Project | null;
  actionError: string | null;
}> {
  const { projects, targetProject, decision, deleteProjectWorkspace } = params;
  const outcome = await executeTwoStepDelete(
    projects,
    targetProject.id,
    decision,
    deleteProjectWorkspace
  );

  if (decision === 'cancel') {
    return {
      executed: false,
      confirmTarget: null,
      actionError: null,
    };
  }

  if (!outcome.executed) {
    return {
      executed: false,
      confirmTarget: targetProject,
      actionError: outcome.errorMessage,
    };
  }

  return {
    executed: true,
    confirmTarget: null,
    actionError: null,
  };
}

export async function runTwoStepConversationDeleteDecision(params: {
  conversations: Conversation[];
  targetConversationId: string;
  decision: 'cancel' | 'confirm';
  deleteConversationHistory: (conversationId: string) => Promise<void>;
}): Promise<{
  executed: boolean;
  confirmTargetId: string | null;
  historyError: string | null;
}> {
  const {
    conversations,
    targetConversationId,
    decision,
    deleteConversationHistory,
  } = params;
  const outcome = await executeTwoStepDelete(
    conversations,
    targetConversationId,
    decision,
    deleteConversationHistory
  );

  if (decision === 'cancel') {
    return {
      executed: false,
      confirmTargetId: null,
      historyError: null,
    };
  }

  if (!outcome.executed) {
    return {
      executed: false,
      confirmTargetId: targetConversationId,
      historyError: outcome.errorMessage,
    };
  }

  return {
    executed: true,
    confirmTargetId: null,
    historyError: null,
  };
}

export interface UploadFileDraft<TFile = unknown> {
  file: TFile;
  uploaded?: DatasetFile;
  columns?: ColumnInfo[];
}

export interface DatasetUploadApi<TFile = unknown> {
  createDataset: (
    options: {
      name: string;
      description?: string;
      study_name?: string;
      version_name?: string;
      crf_version?: string;
      patient_id_column?: string;
      project_id: string;
      ephemeral_upload_shell?: boolean;
    },
    signal?: AbortSignal
  ) => Promise<Dataset>;
  uploadFiles: (
    datasetId: string,
    files: TFile[],
    projectId: string,
    signal?: AbortSignal,
    options?: { patientIdColumn?: string; uploadCleanupToken?: string | null }
  ) => Promise<DatasetFile[]>;
  getFilePreview: (
    datasetId: string,
    fileId: string,
    projectId: string,
    signalOrOptions?: AbortSignal | { metadataOnly?: boolean },
    signal?: AbortSignal
  ) => Promise<FilePreview>;
  getDataset: (
    id: string,
    projectId: string,
    signal?: AbortSignal
  ) => Promise<Dataset>;
  updateDatasetCatalog?: (
    datasetId: string,
    payload: DatasetCatalogUpdateRequest,
    projectId: string,
    signal?: AbortSignal
  ) => Promise<Dataset>;
  deleteDataset?: (
    id: string,
    projectId: string,
    options?: { uploadCleanupToken?: string | null }
  ) => Promise<void>;
}

export interface PendingUploadCleanupState {
  readonly datasetId: string;
  readonly projectId: string;
  readonly datasetName: string;
  readonly primaryError: string;
  readonly cleanupError: string;
  readonly uploadCleanupToken?: string | null;
  readonly ownedByUploadFlow: true;
}

export interface PostCommitCatalogRecoveryState {
  readonly datasetId: string;
  readonly projectId: string;
  readonly datasetName: string;
  readonly attemptedCatalog: DatasetCatalogUpdateRequest;
  readonly catalogError: string;
  readonly availableColumns: readonly string[];
}

export interface DatasetUploadFlowOutcome {
  committed: boolean;
  cleanupFailedDatasetId?: string | null;
  cleanupError?: string | null;
  catalogUpdateFailed?: boolean;
  catalogUpdateError?: string | null;
  uploadResponseUncertain?: boolean;
  recoveredFromUncertainResponse?: boolean;
}

const _OWNED_UPLOAD_FLOW_SHELLS = new Map<string, string | null>();
const _OWNED_UPLOAD_FLOW_SHELLS_MAX = 512;

function buildOwnedUploadShellKey(projectId: string, datasetId: string): string {
  return `${projectId.trim()}::${datasetId.trim()}`;
}

function registerOwnedTemporaryUploadShell(
  projectId: string,
  datasetId: string,
  uploadCleanupToken?: string | null
): void {
  const pid = projectId.trim();
  const did = datasetId.trim();
  if (!pid || !did) return;
  const key = buildOwnedUploadShellKey(pid, did);
  _OWNED_UPLOAD_FLOW_SHELLS.delete(key);
  _OWNED_UPLOAD_FLOW_SHELLS.set(key, (uploadCleanupToken ?? '').trim() || null);
  while (_OWNED_UPLOAD_FLOW_SHELLS.size > _OWNED_UPLOAD_FLOW_SHELLS_MAX) {
    const oldest = _OWNED_UPLOAD_FLOW_SHELLS.keys().next().value;
    if (oldest === undefined) break;
    _OWNED_UPLOAD_FLOW_SHELLS.delete(oldest);
  }
}

export function isOwnedTemporaryUploadShell(
  projectId: string | null | undefined,
  datasetId: string | null | undefined
): boolean {
  const pid = (projectId ?? '').trim();
  const did = (datasetId ?? '').trim();
  if (!pid || !did) return false;
  return _OWNED_UPLOAD_FLOW_SHELLS.has(buildOwnedUploadShellKey(pid, did));
}

export function getOwnedTemporaryUploadShellToken(
  projectId: string | null | undefined,
  datasetId: string | null | undefined
): string | null {
  const pid = (projectId ?? '').trim();
  const did = (datasetId ?? '').trim();
  if (!pid || !did) return null;
  return _OWNED_UPLOAD_FLOW_SHELLS.get(buildOwnedUploadShellKey(pid, did)) ?? null;
}

export function revokeOwnedTemporaryUploadShell(
  projectId: string | null | undefined,
  datasetId: string | null | undefined
): void {
  const pid = (projectId ?? '').trim();
  const did = (datasetId ?? '').trim();
  if (!pid || !did) return;
  _OWNED_UPLOAD_FLOW_SHELLS.delete(buildOwnedUploadShellKey(pid, did));
}

function isPlainObjectRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value));
}

function wasDatasetCleanedOnServer(error: unknown): boolean {
  if (!isPlainObjectRecord(error)) return false;
  if (error.dataset_cleaned_up === true) return true;
  if (isPlainObjectRecord(error.details) && error.details.dataset_cleaned_up === true) {
    return true;
  }
  return false;
}

function isHttpNotFoundError(error: unknown): boolean {
  return isPlainObjectRecord(error) && error.status === 404;
}

function isEphemeralOwnershipRefusedError(error: unknown): boolean {
  if (!isPlainObjectRecord(error) || error.status !== 409) return false;
  if (error.code === 'EPHEMERAL_UPLOAD_OWNERSHIP_REQUIRED') return true;
  if (
    isPlainObjectRecord(error.details) &&
    error.details.code === 'EPHEMERAL_UPLOAD_OWNERSHIP_REQUIRED'
  ) {
    return true;
  }
  return false;
}

function isDeterministicPreCommitUploadRejection(error: unknown): boolean {
  if (!isPlainObjectRecord(error) || typeof error.status !== 'number') {
    return false;
  }
  return (
    error.status === 400 ||
    error.status === 413 ||
    error.status === 415 ||
    error.status === 422
  );
}

function hasCommittedDatasetFiles(dataset: Dataset | null | undefined): boolean {
  if (!dataset) return false;
  if (typeof dataset.file_count === 'number' && dataset.file_count > 0) {
    return true;
  }
  return Array.isArray(dataset.files) && dataset.files.length > 0;
}

function wasUploadCommitIndeterminateOnServer(error: unknown): boolean {
  if (!isPlainObjectRecord(error)) return false;
  if (
    error.code === 'UPLOAD_COMMIT_OUTCOME_INDETERMINATE' ||
    error.commit_status === 'indeterminate' ||
    error.files_preserved === true
  ) {
    return true;
  }
  if (isPlainObjectRecord(error.details)) {
    const details = error.details;
    if (
      details.code === 'UPLOAD_COMMIT_OUTCOME_INDETERMINATE' ||
      details.commit_status === 'indeterminate' ||
      details.files_preserved === true
    ) {
      return true;
    }
  }
  return false;
}

async function deleteOwnedTemporaryShell(
  api: DatasetUploadApi<unknown>,
  datasetId: string,
  projectId: string,
  uploadCleanupToken: string | null
): Promise<void> {
  if (typeof api.deleteDataset !== 'function') {
    throw new Error('deleteDataset cleanup handler is unavailable');
  }
  if (uploadCleanupToken) {
    await api.deleteDataset(datasetId, projectId, { uploadCleanupToken });
  } else {
    await api.deleteDataset(datasetId, projectId);
  }
}

/**
 * Epoch- and AbortController-guarded dataset upload flow for UploadModal.
 * Guarantees that switching or deleting the active project mid-upload aborts all
 * in-flight requests and prevents stale Project A previews/datasets from ever
 * mutating UploadModal or DatasetRelationModal state in Project B.
 *
 * Strictly enforces temporary-shell ownership (`_OWNED_UPLOAD_FLOW_SHELLS` + server-minted
 * `upload_cleanup_token`) so compensation cleanup ONLY ever deletes the temporary shell
 * explicitly created and owned by THIS upload flow, never pre-existing empty or populated datasets.
 */
export async function runDatasetUploadFlow<TFile = unknown>(params: {
  activeProjectId: string | null;
  datasetName: string;
  description: string;
  studyName?: string;
  versionName?: string;
  crfVersion?: string;
  patientIdColumn?: string;
  pendingCleanup?: PendingUploadCleanupState | null;
  files: UploadFileDraft<TFile>[];
  coordinator: ProjectEpochCoordinator;
  api: DatasetUploadApi<TFile>;
  onStep: (step: 'input' | 'uploading' | 'preview') => void;
  onProgress: (progress: number) => void;
  onError: (error: string | null) => void;
  onCleanupFailure?: (state: PendingUploadCleanupState | null) => void;
  onCatalogRecovery?: (state: PostCommitCatalogRecoveryState | null) => void;
  onUncertainResponse?: () => void;
  onPreviewReady: (result: {
    dataset: Dataset;
    files: UploadFileDraft<TFile>[];
  }) => void;
}): Promise<DatasetUploadFlowOutcome> {
  const {
    activeProjectId,
    datasetName,
    description,
    studyName,
    versionName,
    crfVersion,
    patientIdColumn,
    pendingCleanup,
    files,
    coordinator,
    api,
    onStep,
    onProgress,
    onError,
    onCleanupFailure,
    onCatalogRecovery,
    onUncertainResponse,
    onPreviewReady,
  } = params;

  if (!activeProjectId) {
    onError('请先在顶栏选择或新建一个课题项目后再上传数据集');
    return { committed: false };
  }

  const trimmedName = datasetName.trim();
  if (!trimmedName || files.length === 0) {
    return { committed: false };
  }

  const op = coordinator.beginOperation('datasetUpload', activeProjectId);
  if (!op.isCurrent()) {
    op.release();
    return { committed: false };
  }

  onStep('uploading');
  onError(null);
  onCatalogRecovery?.(null);
  onProgress(0);

  const trimmedStudy = (studyName ?? '').trim() || undefined;
  const trimmedVersion = (versionName ?? '').trim() || undefined;
  const trimmedCrf = (crfVersion ?? '').trim() || undefined;
  const trimmedPk = (patientIdColumn ?? '').trim() || undefined;
  const trimmedDesc = description.trim() || undefined;

  let ownedShellId: string | null = null;
  let ownedCleanupToken: string | null = null;
  let requiresCompensationCleanup = false;
  let filesPersisted = false;
  let uploadResponseUncertain = false;
  let recoveredFromUncertainResponse = false;
  let probedCommittedDataset: Dataset | null = null;

  try {
    // Only clean `pendingCleanup` if it is verifiably an uncommitted shell created and owned
    // by a prior failed upload attempt in THIS active project; ignore/drop any unowned reference.
    if (pendingCleanup) {
      const isVerifiedOwnedPending =
        pendingCleanup.ownedByUploadFlow === true &&
        pendingCleanup.projectId === activeProjectId &&
        isOwnedTemporaryUploadShell(activeProjectId, pendingCleanup.datasetId);

      if (!isVerifiedOwnedPending) {
        onCleanupFailure?.(null);
      } else {
        const pendingId = pendingCleanup.datasetId;
        const pendingToken =
          getOwnedTemporaryUploadShellToken(activeProjectId, pendingId) ??
          pendingCleanup.uploadCleanupToken ??
          null;

        if (typeof api.deleteDataset !== 'function') {
          const unavailMsg = '清理接口不可用，无法移除上一次残留的临时数据集';
          onCleanupFailure?.({
            datasetId: pendingId,
            projectId: activeProjectId,
            datasetName: pendingCleanup.datasetName || trimmedName,
            primaryError: '上一次上传残留的临时数据集尚未清理',
            cleanupError: unavailMsg,
            uploadCleanupToken: pendingToken,
            ownedByUploadFlow: true,
          });
          onError(`无法继续上传：清理残留临时数据集 (${pendingId}) 失败：${unavailMsg}`);
          onStep('input');
          return {
            committed: false,
            cleanupFailedDatasetId: pendingId,
            cleanupError: unavailMsg,
          };
        }
        try {
          await deleteOwnedTemporaryShell(
            api as DatasetUploadApi<unknown>,
            pendingId,
            activeProjectId,
            pendingToken
          );
          revokeOwnedTemporaryUploadShell(activeProjectId, pendingId);
          if (!op.isCurrent()) {
            return { committed: false };
          }
          onCleanupFailure?.(null);
        } catch (priorCleanupErr) {
          if (
            isHttpNotFoundError(priorCleanupErr) ||
            isEphemeralOwnershipRefusedError(priorCleanupErr)
          ) {
            revokeOwnedTemporaryUploadShell(activeProjectId, pendingId);
            onCleanupFailure?.(null);
          } else {
            if (!op.isCurrent() || isAbortError(priorCleanupErr)) {
              return { committed: false };
            }
            const retryErrMsg =
              priorCleanupErr instanceof Error
                ? priorCleanupErr.message
                : 'Failed to delete leftover dataset';
            onCleanupFailure?.({
              datasetId: pendingId,
              projectId: activeProjectId,
              datasetName: pendingCleanup.datasetName || trimmedName,
              primaryError: '上一次上传残留的临时数据集尚未清理',
              cleanupError: retryErrMsg,
              uploadCleanupToken: pendingToken,
              ownedByUploadFlow: true,
            });
            onError(
              `清理上一次残留的临时数据集「${pendingCleanup.datasetName || trimmedName}」(${pendingId}) 失败：${retryErrMsg}。请先重试清理后再上传，避免留下半成品数据集。`
            );
            onStep('input');
            return {
              committed: false,
              cleanupFailedDatasetId: pendingId,
              cleanupError: retryErrMsg,
            };
          }
        }
      }
    }

    const dataset = await api.createDataset(
      {
        name: trimmedName,
        description: trimmedDesc,
        ...(trimmedStudy ? { study_name: trimmedStudy } : {}),
        ...(trimmedVersion ? { version_name: trimmedVersion } : {}),
        ...(trimmedCrf ? { crf_version: trimmedCrf } : {}),
        project_id: activeProjectId,
        ephemeral_upload_shell: true,
      },
      op.signal
    );
    if (dataset.id && (!dataset.project_id || dataset.project_id === activeProjectId)) {
      ownedShellId = dataset.id;
      ownedCleanupToken = (dataset.upload_cleanup_token ?? '').trim() || null;
      registerOwnedTemporaryUploadShell(activeProjectId, ownedShellId, ownedCleanupToken);
    }
    if (!op.isCurrent()) {
      return { committed: false };
    }
    onProgress(20);

    let uploadedFiles: DatasetFile[] = [];
    try {
      const hasUploadOpts = Boolean(trimmedPk || ownedCleanupToken);
      uploadedFiles = hasUploadOpts
        ? await api.uploadFiles(
            dataset.id,
            files.map((f) => f.file),
            activeProjectId,
            op.signal,
            {
              ...(trimmedPk ? { patientIdColumn: trimmedPk } : {}),
              ...(ownedCleanupToken ? { uploadCleanupToken: ownedCleanupToken } : {}),
            }
          )
        : await api.uploadFiles(
            dataset.id,
            files.map((f) => f.file),
            activeProjectId,
            op.signal
          );
    } catch (uploadErr) {
      if (!op.isCurrent() || isAbortError(uploadErr)) {
        throw uploadErr;
      }
      if (wasDatasetCleanedOnServer(uploadErr)) {
        if (ownedShellId) {
          revokeOwnedTemporaryUploadShell(activeProjectId, ownedShellId);
        }
        throw uploadErr;
      }

      if (isDeterministicPreCommitUploadRejection(uploadErr)) {
        // Explicit pre-commit 400/413/415/422 validation rejection prior to DB commit.
        if (ownedShellId) {
          requiresCompensationCleanup = true;
        }
        throw uploadErr;
      }

      // Ambiguous / uncertain upload response (e.g. HTTP 500 post-commit read/refresh failure,
      // 502/503/504 gateway error, or network drop mid-response): probe authoritative dataset state
      // BEFORE deciding whether cleanup is safe, so committed datasets are NEVER deleted or
      // offered a delete-retry prompt!
      try {
        const probed = await api.getDataset(dataset.id, activeProjectId, op.signal);
        if (!op.isCurrent()) {
          return { committed: false };
        }
        if (hasCommittedDatasetFiles(probed)) {
          // Server already committed the uploaded files before the response failed!
          probedCommittedDataset = probed;
          uploadedFiles = Array.isArray(probed.files) ? probed.files : [];
          recoveredFromUncertainResponse = true;
          onUncertainResponse?.();
        } else if (wasUploadCommitIndeterminateOnServer(uploadErr)) {
          // Server explicitly reported indeterminate commit outcome and preserved files on disk
          // while revoking automated cleanup eligibility: do NOT auto-delete; refresh & guide user.
          uploadResponseUncertain = true;
          requiresCompensationCleanup = false;
          if (ownedShellId) {
            revokeOwnedTemporaryUploadShell(activeProjectId, ownedShellId);
          }
          onCleanupFailure?.(null);
          onUncertainResponse?.();
          throw uploadErr;
        } else {
          // Confirmed `file_count === 0` (pre-commit failure rolled back cleanly on server):
          // safe to clean the owned uncommitted temporary shell.
          if (ownedShellId) {
            requiresCompensationCleanup = true;
          }
          throw uploadErr;
        }
      } catch (probeErr) {
        if (probeErr === uploadErr) {
          throw uploadErr;
        }
        if (!op.isCurrent() || isAbortError(probeErr)) {
          return { committed: false };
        }
        if (isHttpNotFoundError(probeErr)) {
          if (ownedShellId) {
            revokeOwnedTemporaryUploadShell(activeProjectId, ownedShellId);
          }
          requiresCompensationCleanup = false;
          throw uploadErr;
        }
        // `getDataset` probe also failed: commit status is genuinely uncertain.
        // Never attempt compensation delete and never prompt the user to delete potentially committed data!
        uploadResponseUncertain = true;
        requiresCompensationCleanup = false;
        if (ownedShellId) {
          revokeOwnedTemporaryUploadShell(activeProjectId, ownedShellId);
        }
        onCleanupFailure?.(null);
        onUncertainResponse?.();
        throw uploadErr;
      }
    }

    // Files are now durably persisted and locked RAW read-only ("文件已落库")!
    // Immediately revoke temporary-shell deletion ownership so NO post-commit failure
    // (catalog PATCH, preview fetch, dataset refresh) can ever delete the committed dataset.
    filesPersisted = true;
    requiresCompensationCleanup = false;
    if (ownedShellId) {
      revokeOwnedTemporaryUploadShell(activeProjectId, ownedShellId);
    }
    onCleanupFailure?.(null);

    if (!op.isCurrent()) {
      return { committed: false };
    }
    onProgress(60);

    // Post-commit catalog metadata confirmation via PATCH /api/datasets/{id}.
    // If PATCH fails after files are already persisted, retain the committed dataset & files
    // and transition to preview with actionable catalog recovery instead of deleting data.
    let postCommitCatalogError: string | null = null;
    const pkAlreadyConfirmedOnProbe =
      probedCommittedDataset !== null &&
      trimmedPk !== undefined &&
      probedCommittedDataset.patient_id_column === trimmedPk;
    if (
      trimmedPk &&
      !pkAlreadyConfirmedOnProbe &&
      typeof api.updateDatasetCatalog === 'function'
    ) {
      try {
        await api.updateDatasetCatalog(
          dataset.id,
          { patient_id_column: trimmedPk },
          activeProjectId,
          op.signal
        );
      } catch (pkErr) {
        if (!op.isCurrent() || isAbortError(pkErr)) {
          return { committed: false };
        }
        postCommitCatalogError =
          pkErr instanceof Error ? pkErr.message : 'Catalog metadata update failed';
      }
      if (!op.isCurrent()) {
        return { committed: false };
      }
    }
    onProgress(70);

    const updatedFiles: UploadFileDraft<TFile>[] = [];
    for (let i = 0; i < uploadedFiles.length; i++) {
      if (!op.isCurrent()) {
        return { committed: false };
      }
      const uploadedFile = uploadedFiles[i];
      let columns: ColumnInfo[] = [];

      if (uploadedFile.parse_status === 'parsed') {
        try {
          const preview = uploadedFile.file_type.toLowerCase() === 'parquet'
            ? await api.getFilePreview(
                dataset.id, uploadedFile.id, activeProjectId, { metadataOnly: true }, op.signal
              )
            : await api.getFilePreview(dataset.id, uploadedFile.id, activeProjectId, op.signal);
          if (!op.isCurrent()) {
            return { committed: false };
          }
          columns = preview.columns;
        } catch (previewErr) {
          if (!op.isCurrent() || isAbortError(previewErr)) {
            return { committed: false };
          }
          // Ignore non-abort preview parse fallback errors
        }
      }

      const draftSourceFile = (files[i] ?? files[0]).file;
      updatedFiles.push({
        file: draftSourceFile,
        uploaded: uploadedFile,
        columns,
      });

      onProgress(70 + ((i + 1) / uploadedFiles.length) * 30);
    }

    let refreshedDataset: Dataset =
      probedCommittedDataset ?? {
        ...dataset,
        file_count: uploadedFiles.length,
        files: uploadedFiles,
      };
    if (!probedCommittedDataset || (trimmedPk && !postCommitCatalogError)) {
      try {
        refreshedDataset = await api.getDataset(
          dataset.id,
          activeProjectId,
          op.signal
        );
      } catch (refreshErr) {
        if (!op.isCurrent() || isAbortError(refreshErr)) {
          return { committed: false };
        }
        // Keep fallback committed dataset record so persisted files remain accessible
      }
    }

    if (
      !op.isCurrent() ||
      (refreshedDataset.project_id && refreshedDataset.project_id !== activeProjectId)
    ) {
      return { committed: false };
    }

    const availableColumns = Array.from(
      new Set(
        updatedFiles.flatMap((uf) =>
          (uf.columns ?? [])
            .map((c) => (c?.name ?? '').trim())
            .filter((colName) => colName.length > 0)
        )
      )
    );

    onPreviewReady({
      dataset: refreshedDataset,
      files: updatedFiles,
    });

    if (postCommitCatalogError) {
      onCatalogRecovery?.({
        datasetId: refreshedDataset.id,
        projectId: activeProjectId,
        datasetName: refreshedDataset.name || trimmedName,
        attemptedCatalog: {
          study_name: trimmedStudy ?? null,
          version_name: trimmedVersion ?? null,
          crf_version: trimmedCrf ?? null,
          patient_id_column: trimmedPk ?? null,
          description: trimmedDesc ?? null,
        },
        catalogError: postCommitCatalogError,
        availableColumns,
      });
      onError(null);
      onStep('preview');
      return {
        committed: true,
        catalogUpdateFailed: true,
        catalogUpdateError: postCommitCatalogError,
        recoveredFromUncertainResponse,
      };
    }

    onCatalogRecovery?.(null);
    onStep('preview');
    return {
      committed: true,
      catalogUpdateFailed: false,
      catalogUpdateError: null,
      recoveredFromUncertainResponse,
    };
  } catch (err) {
    const primaryMessage = err instanceof Error ? err.message : 'Upload failed';
    let cleanupFailureMessage: string | null = null;

    if (wasDatasetCleanedOnServer(err)) {
      if (ownedShellId) {
        revokeOwnedTemporaryUploadShell(activeProjectId, ownedShellId);
      }
      onCleanupFailure?.(null);
    } else if (
      !filesPersisted &&
      requiresCompensationCleanup &&
      ownedShellId &&
      isOwnedTemporaryUploadShell(activeProjectId, ownedShellId)
    ) {
      if (typeof api.deleteDataset === 'function') {
        try {
          await deleteOwnedTemporaryShell(
            api as DatasetUploadApi<unknown>,
            ownedShellId,
            activeProjectId,
            ownedCleanupToken
          );
          revokeOwnedTemporaryUploadShell(activeProjectId, ownedShellId);
          onCleanupFailure?.(null);
        } catch (cleanupErr) {
          if (
            isHttpNotFoundError(cleanupErr) ||
            isEphemeralOwnershipRefusedError(cleanupErr)
          ) {
            revokeOwnedTemporaryUploadShell(activeProjectId, ownedShellId);
            onCleanupFailure?.(null);
          } else {
            cleanupFailureMessage =
              cleanupErr instanceof Error
                ? cleanupErr.message
                : 'Failed to delete temporary dataset';
          }
        }
      } else if (trimmedPk) {
        cleanupFailureMessage = 'deleteDataset cleanup handler is unavailable';
      }
    }

    if (!op.isCurrent() || isAbortError(err)) {
      return {
        committed: false,
        cleanupFailedDatasetId: cleanupFailureMessage ? ownedShellId : null,
        cleanupError: cleanupFailureMessage,
      };
    }

    if (cleanupFailureMessage && ownedShellId) {
      onCleanupFailure?.({
        datasetId: ownedShellId,
        projectId: activeProjectId,
        datasetName: trimmedName,
        primaryError: primaryMessage,
        cleanupError: cleanupFailureMessage,
        uploadCleanupToken: ownedCleanupToken,
        ownedByUploadFlow: true,
      });
      onError(
        `${primaryMessage}（清理失败警告：未能自动删除临时数据集「${trimmedName}」[${ownedShellId}]：${cleanupFailureMessage}。请点击「重试清理残留数据集」，或修正主键后重新提交以先清理再上传。）`
      );
      onStep('input');
      return {
        committed: false,
        cleanupFailedDatasetId: ownedShellId,
        cleanupError: cleanupFailureMessage,
      };
    }

    if (uploadResponseUncertain) {
      onCleanupFailure?.(null);
      onError(
        `${primaryMessage}（上传响应中断，服务端可能已完成数据落库；为保护可能已提交的数据，系统未执行自动删除，请先在侧边栏核对数据集「${trimmedName}」状态后再继续操作。）`
      );
      onStep('input');
      return {
        committed: false,
        uploadResponseUncertain: true,
      };
    }

    onError(primaryMessage);
    onStep('input');
    return { committed: false };
  } finally {
    op.release();
  }
}

export interface ScriptFileReaderLike<TFile = never, TEvent = void> {
  result: unknown;
  onload: ((ev: TEvent) => unknown) | null;
  onerror: ((ev: TEvent) => unknown) | null;
  abort: () => void;
  readAsText: (file: TFile) => void;
}

export interface MutableRefBox<T> {
  current: T;
}

export interface ScriptFileReadGuardRefs<TFile = never, TEvent = void> {
  activeReaderRef: MutableRefBox<ScriptFileReaderLike<TFile, TEvent> | null>;
  readSeqRef: MutableRefBox<number>;
  isOpenRef: MutableRefBox<boolean>;
  currentProjectIdRef: MutableRefBox<string | null>;
}

/**
 * Abort any in-flight `FileReader` in `ScriptCreateModal` and increment `readSeqRef`
 * so any late `onload` / `onerror` callback from a closed modal, previous project,
 * or superseded file selection is guaranteed to be dropped.
 */
export function abortAndInvalidateScriptFileRead<TFile = never, TEvent = void>(
  refs: ScriptFileReadGuardRefs<TFile, TEvent>
): number {
  refs.readSeqRef.current += 1;
  const active = refs.activeReaderRef.current;
  refs.activeReaderRef.current = null;
  if (active) {
    try {
      active.abort();
    } catch {
      // Ignore abort errors on already-completed FileReader instances
    }
  }
  return refs.readSeqRef.current;
}

export function extractScriptDocstringFirstLine(content: string): string | null {
  const docstringMatch = content.match(/^[\s\S]*?['"]{3}([\s\S]*?)['"]{3}/);
  if (!docstringMatch) {
    return null;
  }
  return docstringMatch[1].trim().split('\n')[0] ?? null;
}

/**
 * Start a project-epoch-, read-sequence-, and modal-open-guarded `FileReader.readAsText`
 * operation for `ScriptCreateModal`.
 */
export function startGuardedScriptFileRead<TFile, TEvent = void>(params: {
  file: TFile;
  refs: ScriptFileReadGuardRefs<TFile, TEvent>;
  getProjectEpoch: () => number;
  getCoordinatorProjectId?: () => string | null;
  createReader: () => ScriptFileReaderLike<TFile, TEvent>;
  onLoaded: (result: { code: string; extractedDescription: string | null }) => void;
  onError?: (message: string) => void;
}): { seq: number; epoch: number; projectId: string | null } {
  const {
    file,
    refs,
    getProjectEpoch,
    getCoordinatorProjectId,
    createReader,
    onLoaded,
    onError,
  } = params;
  const seq = abortAndInvalidateScriptFileRead(refs);
  const capturedEpoch = getProjectEpoch();
  const capturedProjectId = refs.currentProjectIdRef.current;

  const isCurrentAndValid = (): boolean =>
    refs.isOpenRef.current === true &&
    refs.readSeqRef.current === seq &&
    getProjectEpoch() === capturedEpoch &&
    refs.currentProjectIdRef.current === capturedProjectId &&
    (!getCoordinatorProjectId || getCoordinatorProjectId() === capturedProjectId);

  const reader = createReader();
  refs.activeReaderRef.current = reader;

  reader.onload = () => {
    if (refs.activeReaderRef.current === reader) {
      refs.activeReaderRef.current = null;
    }
    if (!isCurrentAndValid()) {
      return;
    }
    const content = reader.result;
    if (typeof content !== 'string') {
      return;
    }
    onLoaded({
      code: content,
      extractedDescription: extractScriptDocstringFirstLine(content),
    });
  };

  reader.onerror = () => {
    if (refs.activeReaderRef.current === reader) {
      refs.activeReaderRef.current = null;
    }
    if (!isCurrentAndValid()) {
      return;
    }
    onError?.('Failed to read script file');
  };

  reader.readAsText(file);
  return { seq, epoch: capturedEpoch, projectId: capturedProjectId };
}

/**
 * Epoch- and AbortController-guarded async submit flow for `ScriptCreateModal`.
 */
export async function runScriptCreateSubmitFlow(params: {
  activeProjectId: string | null;
  scriptData: Omit<ScriptCreate, 'project_id'>;
  coordinator: ProjectEpochCoordinator;
  createScript: (data: ScriptCreate, signal?: AbortSignal) => Promise<Script>;
  onSubmitting: (submitting: boolean) => void;
  onError: (error: string | null) => void;
  onCreated: (newScript: Script) => void;
}): Promise<{ committed: boolean }> {
  const {
    activeProjectId,
    scriptData,
    coordinator,
    createScript,
    onSubmitting,
    onError,
    onCreated,
  } = params;

  if (!activeProjectId) {
    onError('请先选择课题项目后再创建脚本');
    return { committed: false };
  }

  const op = coordinator.beginOperation('scriptCreate', activeProjectId);
  if (!op.isCurrent()) {
    op.release();
    return { committed: false };
  }

  onError(null);
  onSubmitting(true);

  try {
    const newScript = await createScript(
      {
        ...scriptData,
        project_id: activeProjectId,
      },
      op.signal
    );
    if (
      !op.isCurrent() ||
      (newScript.project_id && newScript.project_id !== activeProjectId)
    ) {
      return { committed: false };
    }
    onCreated(newScript);
    return { committed: true };
  } catch (err) {
    if (!op.isCurrent() || isAbortError(err)) {
      return { committed: false };
    }
    onError(err instanceof Error ? err.message : 'Failed to create script');
    return { committed: false };
  } finally {
    if (op.isCurrent()) {
      onSubmitting(false);
    }
    op.release();
  }
}
