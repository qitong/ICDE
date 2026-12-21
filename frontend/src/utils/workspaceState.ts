import type {
  AppAction,
  AppState,
  ChatMessage,
  DatasetTreeViewMode,
  Message,
  PersistedApprovalSummary,
  PersistedToolEventSummary,
} from '../types';
import { mapChatMessagesWithPersistedEvents } from './sessionAudit';
import { buildProjectWorkspaceResetState } from './treeFilter';

export const DEFAULT_SIDEBAR_WIDTH = 256;
export const MIN_SIDEBAR_WIDTH = 200;
export const MAX_SIDEBAR_WIDTH = 600;

export function createInitialMessages(): Message[] {
  return [
    {
      id: 'welcome-1',
      role: 'system',
      content:
        'Welcome to ICDE. I can help you analyze clinical trial data, generate TLFs (Tables, Listings, Figures), and answer questions about your active project datasets. How can I assist you today?',
      timestamp: new Date(),
      status: 'complete',
    },
  ];
}

export function createInitialAppState(options?: {
  persistedProjectId?: string | null;
  persistedSidebarWidth?: number;
  persistedDatasetTreeViewMode?: DatasetTreeViewMode;
}): AppState {
  return {
    selectedFileId: null,
    datasetTreeViewMode: options?.persistedDatasetTreeViewMode ?? 'default',
    expandedFolders: new Set(['folder-datasets', 'folder-scripts']),
    preSearchExpandedFolders: null,
    sidebarSearchQuery: '',
    files: [],
    sidebarCollapsed: false,
    sidebarWidth: options?.persistedSidebarWidth ?? DEFAULT_SIDEBAR_WIDTH,
    activeTab: 'content',
    canvasContent: null,
    messages: createInitialMessages(),
    isProcessing: false,
    currentConversationId: null,
    currentProvider: 'openai',
    conversations: [],
    conversationsLoading: false,
    historyDrawerOpen: false,
    capabilitiesDrawerOpen: false,
    auditDrawerOpen: false,
    analysisStatus: 'idle',
    currentDataSource: '',
    uploadModalOpen: false,
    datasets: [],
    currentProjectId: options?.persistedProjectId ?? null,
    projects: [],
    projectTree: null,
    unassignedDatasets: [],
    unassignedScripts: [],
    selectedDatasetId: null,
    cohortDraftNavigation: null,
    metadataData: null,
    metadataLoading: false,
    scripts: [],
    selectedScriptId: null,
    references: [],
    selectedReferenceId: null,
    selectedFilePreview: null,
    filePreviewData: null,
    filePreviewLoading: false,
  };
}

export function mapApiChatMessagesToUiMessages(
  apiMessages: ChatMessage[],
  sessionFallback?: {
    tool_events?: PersistedToolEventSummary[];
    approvals?: PersistedApprovalSummary[];
  }
): Message[] {
  return mapChatMessagesWithPersistedEvents(apiMessages, sessionFallback);
}

export interface TwoStepDeleteOutcome<T> {
  executed: boolean;
  nextItems: T[];
  errorMessage: string | null;
}

export interface ScopedOperationHandle {
  readonly epoch: number;
  readonly projectId: string | null;
  readonly controller: AbortController;
  readonly signal: AbortSignal;
  isCurrent: () => boolean;
  abort: () => void;
  release: () => void;
}

export function isAbortError(error: unknown): boolean {
  if (!error) return false;
  if (typeof DOMException !== 'undefined' && error instanceof DOMException) {
    return error.name === 'AbortError';
  }
  if (error instanceof Error) {
    return error.name === 'AbortError' || error.message === 'The operation was aborted.';
  }
  return false;
}

/**
 * Monotonic project-epoch and `AbortController` registry guarding all project-scoped async flows
 * (`switchProject`, `loadDatasets`, `loadScripts`, `loadProjectTree`, `loadConversations`,
 * `restoreConversation`, `sendMessage` SSE streaming, `viewFile`, `viewDatasetMetadata`, and
 * `ChatInput` `@`-mentionables).
 *
 * Whenever the active project switches or is deleted, `advanceEpoch(nextProjectId)` increments
 * `epoch` and aborts EVERY in-flight `AbortController` so late responses or late SSE chunks from
 * Project A can NEVER overwrite Project B's workspace state.
 */
export class ProjectEpochCoordinator {
  private epoch = 0;
  private activeProjectId: string | null;
  private readonly keyedControllers = new Map<string, AbortController>();
  private readonly transientControllers = new Set<AbortController>();

  constructor(initialProjectId: string | null = null) {
    this.activeProjectId = initialProjectId;
  }

  get currentEpoch(): number {
    return this.epoch;
  }

  get currentProjectId(): string | null {
    return this.activeProjectId;
  }

  syncProjectId(projectId: string | null): void {
    if (this.activeProjectId !== projectId) {
      this.advanceEpoch(projectId);
    }
  }

  advanceEpoch(nextProjectId: string | null): number {
    this.epoch += 1;
    this.activeProjectId = nextProjectId;
    this.abortAll();
    return this.epoch;
  }

  advanceAndBeginSwitch(nextProjectId: string | null): ScopedOperationHandle {
    this.advanceEpoch(nextProjectId);
    return this.beginOperation('switchProject', nextProjectId);
  }

  abortKeys(keys: string[]): void {
    for (const key of keys) {
      const existing = this.keyedControllers.get(key);
      if (existing) {
        this.keyedControllers.delete(key);
        existing.abort();
      }
    }
  }

  abortAll(): void {
    const keyed = Array.from(this.keyedControllers.values());
    this.keyedControllers.clear();
    for (const controller of keyed) {
      controller.abort();
    }

    const transient = Array.from(this.transientControllers.values());
    this.transientControllers.clear();
    for (const controller of transient) {
      controller.abort();
    }
  }

  beginOperation(key?: string, expectedProjectId?: string | null): ScopedOperationHandle {
    const capturedEpoch = this.epoch;
    const capturedProjectId =
      expectedProjectId !== undefined ? expectedProjectId : this.activeProjectId;
    const controller = new AbortController();

    if (key) {
      const previous = this.keyedControllers.get(key);
      if (previous) {
        previous.abort();
      }
      this.keyedControllers.set(key, controller);
    } else {
      this.transientControllers.add(controller);
    }

    const release = () => {
      if (key) {
        if (this.keyedControllers.get(key) === controller) {
          this.keyedControllers.delete(key);
        }
      } else {
        this.transientControllers.delete(controller);
      }
    };

    return {
      epoch: capturedEpoch,
      projectId: capturedProjectId,
      controller,
      signal: controller.signal,
      isCurrent: () =>
        !controller.signal.aborted &&
        this.epoch === capturedEpoch &&
        this.activeProjectId === capturedProjectId,
      abort: () => {
        release();
        controller.abort();
      },
      release,
    };
  }
}

/**
 * Pure 2-step confirmation deletion executor shared by project and conversation deletion flows:
 * - `decision === 'cancel'`: fires ZERO network calls and returns `items` verbatim.
 * - `decision === 'confirm'`: awaits `performDelete(targetId)`; ONLY removes `targetId` from
 *   `items` when the call resolves (HTTP 204/200). On non-204 / thrown error, preserves `items`
 *   unchanged and returns `errorMessage`.
 */
export async function executeTwoStepDelete<T extends { id: string }>(
  items: T[],
  targetId: string,
  decision: 'cancel' | 'confirm',
  performDelete: (id: string) => Promise<void>
): Promise<TwoStepDeleteOutcome<T>> {
  if (decision === 'cancel') {
    return {
      executed: false,
      nextItems: items,
      errorMessage: null,
    };
  }

  try {
    await performDelete(targetId);
    return {
      executed: true,
      nextItems: items.filter((item) => item.id !== targetId),
      errorMessage: null,
    };
  } catch (err) {
    return {
      executed: false,
      nextItems: items,
      errorMessage: err instanceof Error ? err.message : 'Deletion failed',
    };
  }
}

export function appReducer(state: AppState, action: AppAction): AppState {
  switch (action.type) {
    case 'SELECT_FILE':
      return { ...state, selectedFileId: action.payload };
    case 'SET_DATASET_TREE_VIEW_MODE':
      return { ...state, datasetTreeViewMode: action.payload };
    case 'TOGGLE_FOLDER': {
      const newExpanded = new Set(state.expandedFolders);
      if (newExpanded.has(action.payload)) {
        newExpanded.delete(action.payload);
      } else {
        newExpanded.add(action.payload);
      }
      return { ...state, expandedFolders: newExpanded };
    }
    case 'SET_EXPANDED_FOLDERS':
      return { ...state, expandedFolders: new Set(action.payload) };
    case 'SET_SIDEBAR_SEARCH_QUERY': {
      const nextQuery = action.payload;
      const wasSearching = state.sidebarSearchQuery.trim().length > 0;
      const willSearch = nextQuery.trim().length > 0;

      if (!wasSearching && willSearch) {
        return {
          ...state,
          sidebarSearchQuery: nextQuery,
          preSearchExpandedFolders: new Set(state.expandedFolders),
        };
      }

      if (wasSearching && !willSearch) {
        const restored = state.preSearchExpandedFolders
          ? new Set(state.preSearchExpandedFolders)
          : state.expandedFolders;
        return {
          ...state,
          sidebarSearchQuery: '',
          expandedFolders: restored,
          preSearchExpandedFolders: null,
        };
      }

      return { ...state, sidebarSearchQuery: nextQuery };
    }
    case 'TOGGLE_SIDEBAR':
      return { ...state, sidebarCollapsed: !state.sidebarCollapsed };
    case 'SET_SIDEBAR_WIDTH':
      return { ...state, sidebarWidth: action.payload };
    case 'SET_ACTIVE_TAB':
      return { ...state, activeTab: action.payload };
    case 'SET_CANVAS_CONTENT':
      return { ...state, canvasContent: action.payload };
    case 'ADD_MESSAGE':
      return { ...state, messages: [...state.messages, action.payload] };
    case 'UPDATE_LAST_MESSAGE': {
      const messages = [...state.messages];
      const lastMessage = messages[messages.length - 1];
      if (lastMessage && lastMessage.role === 'assistant') {
        messages[messages.length - 1] = {
          ...lastMessage,
          content: lastMessage.content + action.payload.content,
        };
      }
      return { ...state, messages };
    }
    case 'COMPLETE_LAST_MESSAGE': {
      const messages = [...state.messages];
      const lastMessage = messages[messages.length - 1];
      if (lastMessage && lastMessage.role === 'assistant') {
        messages[messages.length - 1] = {
          ...lastMessage,
          status: 'complete',
        };
      }
      return { ...state, messages };
    }
    case 'SET_LAST_MESSAGE_EXECUTION_MODE': {
      const messages = [...state.messages];
      const lastMessage = messages[messages.length - 1];
      if (lastMessage && lastMessage.role === 'assistant') {
        messages[messages.length - 1] = {
          ...lastMessage,
          executionMode: action.payload.executionMode,
          degradedReason: action.payload.degradedReason,
        };
      }
      return { ...state, messages };
    }
    case 'FAIL_LAST_MESSAGE': {
      const messages = [...state.messages];
      const lastMessage = messages[messages.length - 1];
      if (lastMessage && lastMessage.role === 'assistant') {
        const prefix = lastMessage.content ? `${lastMessage.content}\n\n` : '';
        messages[messages.length - 1] = {
          ...lastMessage,
          content: `${prefix}${action.payload.content}`,
          status: 'error',
          errorCode: action.payload.errorCode,
          errorDetail: action.payload.errorDetail,
          retryPayload: action.payload.retryPayload,
        };
      }
      return { ...state, messages };
    }
    case 'UPSERT_LAST_MESSAGE_TOOL_CALL': {
      const messages = [...state.messages];
      const lastMessage = messages[messages.length - 1];
      if (lastMessage && lastMessage.role === 'assistant') {
        const existingCalls = lastMessage.toolCalls ? [...lastMessage.toolCalls] : [];
        const idx = existingCalls.findIndex((c) => c.call_id === action.payload.call_id);
        if (idx >= 0) {
          existingCalls[idx] = { ...existingCalls[idx], ...action.payload };
        } else {
          existingCalls.push(action.payload);
        }
        messages[messages.length - 1] = {
          ...lastMessage,
          toolCalls: existingCalls,
        };
      }
      return { ...state, messages };
    }
    case 'UPSERT_LAST_MESSAGE_APPROVAL': {
      const messages = [...state.messages];
      const lastMessage = messages[messages.length - 1];
      if (lastMessage && lastMessage.role === 'assistant') {
        const existingApprovals = lastMessage.approvals ? [...lastMessage.approvals] : [];
        const idx = existingApprovals.findIndex(
          (a) => a.approval_id === action.payload.approval_id
        );
        if (idx >= 0) {
          existingApprovals[idx] = { ...existingApprovals[idx], ...action.payload };
        } else {
          existingApprovals.push(action.payload);
        }
        messages[messages.length - 1] = {
          ...lastMessage,
          approvals: existingApprovals,
        };
      }
      return { ...state, messages };
    }
    case 'UPDATE_APPROVAL_STATUS': {
      const messages = state.messages.map((msg) => {
        if (!msg.approvals || msg.approvals.length === 0) return msg;
        return {
          ...msg,
          approvals: msg.approvals.map((appr) =>
            appr.approval_id === action.payload.approval_id
              ? {
                  ...appr,
                  status: action.payload.status,
                  selected_option: action.payload.selected_option ?? appr.selected_option,
                }
              : appr
          ),
        };
      });
      return { ...state, messages };
    }
    case 'SET_PROCESSING':
      return { ...state, isProcessing: action.payload };
    case 'SET_CONVERSATION_ID':
      return { ...state, currentConversationId: action.payload };
    case 'SET_PROVIDER':
      return { ...state, currentProvider: action.payload };
    case 'CLEAR_MESSAGES':
      return {
        ...state,
        messages: createInitialMessages(),
        currentConversationId: null,
        auditDrawerOpen: false,
      };
    case 'SET_CONVERSATIONS':
      return { ...state, conversations: action.payload };
    case 'SET_CONVERSATIONS_LOADING':
      return { ...state, conversationsLoading: action.payload };
    case 'SET_HISTORY_DRAWER_OPEN':
      return {
        ...state,
        historyDrawerOpen: action.payload,
        capabilitiesDrawerOpen: action.payload ? false : state.capabilitiesDrawerOpen,
        auditDrawerOpen: action.payload ? false : state.auditDrawerOpen,
      };
    case 'SET_CAPABILITIES_DRAWER_OPEN':
      return {
        ...state,
        capabilitiesDrawerOpen: action.payload,
        historyDrawerOpen: action.payload ? false : state.historyDrawerOpen,
        auditDrawerOpen: action.payload ? false : state.auditDrawerOpen,
      };
    case 'SET_AUDIT_DRAWER_OPEN':
      return {
        ...state,
        auditDrawerOpen: action.payload,
        historyDrawerOpen: action.payload ? false : state.historyDrawerOpen,
        capabilitiesDrawerOpen: action.payload ? false : state.capabilitiesDrawerOpen,
      };
    case 'RESTORE_CONVERSATION':
      return {
        ...state,
        currentConversationId: action.payload.conversationId,
        messages:
          action.payload.messages.length > 0
            ? action.payload.messages
            : createInitialMessages(),
        historyDrawerOpen: false,
      };
    case 'SET_ANALYSIS_STATUS':
      return { ...state, analysisStatus: action.payload };
    case 'SET_DATA_SOURCE':
      return { ...state, currentDataSource: action.payload };
    case 'SET_UPLOAD_MODAL_OPEN':
      return { ...state, uploadModalOpen: action.payload };
    case 'SET_DATASETS':
      return { ...state, datasets: action.payload };
    case 'ADD_DATASET':
      return { ...state, datasets: [action.payload, ...state.datasets] };
    case 'UPSERT_DATASET': {
      const exists = state.datasets.some((d) => d.id === action.payload.id);
      const nextDatasets = exists
        ? state.datasets.map((d) => (d.id === action.payload.id ? action.payload : d))
        : [action.payload, ...state.datasets];
      const nextMetadata =
        state.metadataData && state.metadataData.dataset.id === action.payload.id
          ? {
              ...state.metadataData,
              dataset: {
                ...state.metadataData.dataset,
                name: action.payload.name,
                type: action.payload.type,
              },
              nodes: state.metadataData.nodes?.map((n) =>
                n.id === action.payload.id
                  ? {
                      ...n,
                      name: action.payload.name,
                      version:
                        action.payload.version_name ??
                        action.payload.crf_version ??
                        n.version ??
                        null,
                    }
                  : n
              ),
            }
          : state.metadataData;
      return {
        ...state,
        datasets: nextDatasets,
        metadataData: nextMetadata,
      };
    }
    case 'SET_CURRENT_PROJECT':
      return { ...state, currentProjectId: action.payload };
    case 'RESET_PROJECT_WORKSPACE':
      return buildProjectWorkspaceResetState(state, action.payload, createInitialMessages());
    case 'SET_PROJECTS':
      return { ...state, projects: action.payload };
    case 'SET_PROJECT_TREE':
      return { ...state, projectTree: action.payload };
    case 'SET_UNASSIGNED_ASSETS':
      return {
        ...state,
        unassignedDatasets: action.payload.datasets,
        unassignedScripts: action.payload.scripts,
      };
    case 'SET_SELECTED_DATASET':
      return { ...state, selectedDatasetId: action.payload };
    case 'SET_COHORT_DRAFT_NAVIGATION':
      return { ...state, cohortDraftNavigation: action.payload };
    case 'SET_METADATA_DATA':
      return { ...state, metadataData: action.payload };
    case 'SET_METADATA_LOADING':
      return { ...state, metadataLoading: action.payload };
    case 'SET_SCRIPTS':
      return { ...state, scripts: action.payload };
    case 'SET_SELECTED_SCRIPT':
      return { ...state, selectedScriptId: action.payload };
    case 'SET_REFERENCES':
      return { ...state, references: action.payload };
    case 'ADD_REFERENCE': {
      const filtered = state.references.filter((r) => r.id !== action.payload.id);
      return { ...state, references: [action.payload, ...filtered] };
    }
    case 'REMOVE_REFERENCE':
      return {
        ...state,
        references: state.references.filter((r) => r.id !== action.payload),
        selectedReferenceId:
          state.selectedReferenceId === action.payload ? null : state.selectedReferenceId,
      };
    case 'SET_SELECTED_REFERENCE':
      return { ...state, selectedReferenceId: action.payload };
    case 'SET_SELECTED_FILE_PREVIEW':
      return { ...state, selectedFilePreview: action.payload };
    case 'SET_FILE_PREVIEW_DATA':
      return { ...state, filePreviewData: action.payload };
    case 'SET_FILE_PREVIEW_LOADING':
      return { ...state, filePreviewLoading: action.payload };
    default:
      return state;
  }
}
