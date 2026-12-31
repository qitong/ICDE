import { createContext, useContext, useReducer, useEffect, useCallback, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import type {
  AppState,
  AppAction,
  Dataset,
  DatasetCatalogUpdateRequest,
  DatasetTreeViewMode,
  TabType,
  MentionRef,
  MessageRetryPayload,
  ReferenceDocumentDetail,
  ReferenceDocumentSummary,
  Script,
  ScriptCreate,
  SeedLineageDemoResponse,
  SeedSyntheticDemoResponse,
} from '../types';
import { api, projectsApi, streamChatMessage } from '../services/api';
import {
  invalidateLineageDemoLoad,
  runLoadSyntheticLineageDemoFlow,
  type LineageDemoLoadGuardRefs,
} from '../utils/lineageLayout';
import {
  appReducer,
  createInitialAppState,
  DEFAULT_SIDEBAR_WIDTH,
  isAbortError,
  MAX_SIDEBAR_WIDTH,
  MIN_SIDEBAR_WIDTH,
  ProjectEpochCoordinator,
} from '../utils/workspaceState';
import type { ScopedOperationHandle } from '../utils/workspaceState';
import {
  runLoadConversationsFlow,
  runRestoreConversationFlow,
  runSeedSyntheticDemoFlow,
  runSendMessageStreamFlow,
  runSwitchProjectFlow,
} from '../utils/workspaceAsyncFlows';
import { readPersistedProjectConversationMap } from '../utils/sessionAudit';
import {
  DATASET_TREE_VIEW_MODE_STORAGE_KEY,
  normalizeDatasetTreeViewMode,
} from '../utils/studyLockCatalog';
import { isTabularFileType } from '../utils/variablesCodebook';

const STORAGE_KEYS = {
  CURRENT_PROJECT_ID: 'icde_current_project_id',
  SIDEBAR_WIDTH: 'icde_sidebar_width',
  ACTIVE_CONVERSATIONS_BY_PROJECT: 'icde_active_conversations_by_project',
  DATASET_TREE_VIEW_MODE: DATASET_TREE_VIEW_MODE_STORAGE_KEY,
};

function getPersistedConversationForProject(projectId: string | null): string | null {
  if (!projectId) return null;
  try {
    const map = readPersistedProjectConversationMap(
      localStorage.getItem(STORAGE_KEYS.ACTIVE_CONVERSATIONS_BY_PROJECT)
    );
    return map[projectId] ?? null;
  } catch {
    return null;
  }
}

function setPersistedConversationForProject(
  projectId: string | null,
  conversationId: string | null
): void {
  if (!projectId) return;
  try {
    const map = readPersistedProjectConversationMap(
      localStorage.getItem(STORAGE_KEYS.ACTIVE_CONVERSATIONS_BY_PROJECT)
    );
    if (conversationId) {
      map[projectId] = conversationId;
    } else {
      delete map[projectId];
    }
    localStorage.setItem(
      STORAGE_KEYS.ACTIVE_CONVERSATIONS_BY_PROJECT,
      JSON.stringify(map)
    );
  } catch {
    // Ignore storage errors
  }
}

function getPersistedProjectId(): string | null {
  try {
    return localStorage.getItem(STORAGE_KEYS.CURRENT_PROJECT_ID);
  } catch {
    return null;
  }
}

function getPersistedSidebarWidth(): number {
  try {
    const saved = localStorage.getItem(STORAGE_KEYS.SIDEBAR_WIDTH);
    if (saved) {
      const width = parseInt(saved, 10);
      if (!isNaN(width) && width >= MIN_SIDEBAR_WIDTH && width <= MAX_SIDEBAR_WIDTH) {
        return width;
      }
    }
  } catch {
    // Ignore storage errors
  }
  return DEFAULT_SIDEBAR_WIDTH;
}

function getPersistedDatasetTreeViewMode(): DatasetTreeViewMode {
  try {
    return normalizeDatasetTreeViewMode(
      localStorage.getItem(STORAGE_KEYS.DATASET_TREE_VIEW_MODE)
    );
  } catch {
    return 'default';
  }
}

function buildRuntimeInitialAppState(): AppState {
  return createInitialAppState({
    persistedProjectId: getPersistedProjectId(),
    persistedSidebarWidth: getPersistedSidebarWidth(),
    persistedDatasetTreeViewMode: getPersistedDatasetTreeViewMode(),
  });
}

interface AppContextValue {
  state: AppState;
  dispatch: React.Dispatch<AppAction>;
  projectEpochCoordinator: ProjectEpochCoordinator;
  beginScopedOperation: (
    key?: string,
    expectedProjectId?: string | null
  ) => ScopedOperationHandle;
  selectFile: (id: string) => void;
  setDatasetTreeViewMode: (mode: DatasetTreeViewMode) => void;
  toggleFolder: (id: string) => void;
  setSidebarSearchQuery: (query: string) => void;
  toggleSidebar: () => void;
  setSidebarWidth: (width: number) => void;
  setActiveTab: (tab: TabType) => void;
  sendMessage: (content: string, mentions?: MentionRef[]) => Promise<void>;
  retryMessage: (retryPayload: MessageRetryPayload) => Promise<void>;
  resolveApproval: (
    approvalId: string,
    decision: 'approved' | 'rejected',
    selectedOption?: string
  ) => Promise<void>;
  clearChat: () => void;
  setProvider: (provider: string) => void;
  setHistoryDrawerOpen: (open: boolean) => void;
  setCapabilitiesDrawerOpen: (open: boolean) => void;
  setAuditDrawerOpen: (open: boolean) => void;
  seedSyntheticDemoProject: () => Promise<SeedSyntheticDemoResponse>;
  loadConversations: (projectId?: string | null) => Promise<void>;
  restoreConversation: (conversationId: string) => Promise<void>;
  deleteConversationHistory: (conversationId: string) => Promise<void>;
  openUploadModal: () => void;
  closeUploadModal: () => void;
  loadDatasets: (projectIdOverride?: string | null) => Promise<void>;
  refreshDatasets: () => Promise<void>;
  updateDatasetCatalog: (
    datasetId: string,
    payload: DatasetCatalogUpdateRequest,
    signal?: AbortSignal
  ) => Promise<Dataset>;
  loadProjects: () => Promise<void>;
  switchProject: (projectId: string | null) => Promise<void>;
  renameProject: (projectId: string, newName: string) => Promise<void>;
  deleteProjectWorkspace: (projectId: string) => Promise<void>;
  loadProjectTree: (projectIdOverride?: string | null) => Promise<void>;
  loadUnassignedAssets: () => Promise<void>;
  assignDatasetToCurrentProject: (datasetId: string) => Promise<void>;
  assignScriptToCurrentProject: (scriptId: string) => Promise<void>;
  viewDatasetMetadata: (datasetId: string, projectIdOverride?: string | null) => Promise<void>;
  lineageDemoLoading: boolean;
  lineageDemoError: string | null;
  clearLineageDemoError: () => void;
  loadSyntheticLineageDemo: () => Promise<SeedLineageDemoResponse | null>;
  loadScripts: (projectIdOverride?: string | null) => Promise<void>;
  viewScript: (scriptId: string) => void;
  updateScript: (scriptId: string, data: Partial<ScriptCreate>) => Promise<void>;
  createScript: (data: ScriptCreate, signal?: AbortSignal) => Promise<Script>;
  deleteScript: (scriptId: string) => Promise<void>;
  loadReferences: (projectIdOverride?: string | null) => Promise<void>;
  uploadReferenceDocument: (file: File) => Promise<ReferenceDocumentDetail>;
  viewReference: (referenceId: string) => void;
  deleteReferenceDocument: (referenceId: string) => Promise<void>;
  viewFile: (datasetId: string, fileId: string, fileName: string, fileType: string) => Promise<void>;
}

const AppContext = createContext<AppContextValue | null>(null);

export function AppProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(appReducer, undefined, buildRuntimeInitialAppState);
  const isMountedRef = useRef(true);
  const projectEpochRef = useRef(
    new ProjectEpochCoordinator(state.currentProjectId)
  );
  const seedDemoInFlightRef = useRef<Promise<SeedSyntheticDemoResponse> | null>(null);
  const lineageDemoGuardRef = useRef<LineageDemoLoadGuardRefs>({
    inFlight: false,
    seq: 0,
    controller: null,
    isStillCurrent: null,
  });
  const [lineageDemoLoading, setLineageDemoLoading] = useState(false);
  const [lineageDemoError, setLineageDemoError] = useState<string | null>(null);

  const cancelInFlightLineageDemoLoad = useCallback(() => {
    invalidateLineageDemoLoad(lineageDemoGuardRef.current, {
      onLoading: (loading) => {
        if (isMountedRef.current) {
          setLineageDemoLoading(loading);
        }
      },
      onError: (err) => {
        if (isMountedRef.current) {
          setLineageDemoError(err);
        }
      },
    });
  }, []);

  const clearLineageDemoError = useCallback(() => {
    setLineageDemoError(null);
  }, []);

  const beginScopedOperation = useCallback(
    (key?: string, expectedProjectId?: string | null): ScopedOperationHandle =>
      projectEpochRef.current.beginOperation(key, expectedProjectId),
    []
  );

  const selectFile = (id: string) => {
    dispatch({ type: 'SELECT_FILE', payload: id });
  };

  const setDatasetTreeViewMode = useCallback((mode: DatasetTreeViewMode) => {
    const normalized = normalizeDatasetTreeViewMode(mode);
    dispatch({ type: 'SET_DATASET_TREE_VIEW_MODE', payload: normalized });
    try {
      localStorage.setItem(STORAGE_KEYS.DATASET_TREE_VIEW_MODE, normalized);
    } catch {
      // Ignore storage errors
    }
  }, []);

  const toggleFolder = (id: string) => {
    dispatch({ type: 'TOGGLE_FOLDER', payload: id });
  };

  const setSidebarSearchQuery = useCallback((query: string) => {
    dispatch({ type: 'SET_SIDEBAR_SEARCH_QUERY', payload: query });
  }, []);

  const toggleSidebar = () => {
    dispatch({ type: 'TOGGLE_SIDEBAR' });
  };

  const setSidebarWidth = (width: number) => {
    const clampedWidth = Math.min(Math.max(width, MIN_SIDEBAR_WIDTH), MAX_SIDEBAR_WIDTH);
    dispatch({ type: 'SET_SIDEBAR_WIDTH', payload: clampedWidth });
    try {
      localStorage.setItem(STORAGE_KEYS.SIDEBAR_WIDTH, clampedWidth.toString());
    } catch {
      // Ignore storage errors
    }
  };

  const setActiveTab = (tab: TabType) => {
    dispatch({ type: 'SET_ACTIVE_TAB', payload: tab });
  };

  const loadUnassignedAssets = useCallback(async () => {
    const op = projectEpochRef.current.beginOperation(
      'unassignedAssets',
      projectEpochRef.current.currentProjectId
    );
    try {
      const unassigned = await api.listUnassignedAssets(op.signal);
      if (!op.isCurrent()) return;
      dispatch({
        type: 'SET_UNASSIGNED_ASSETS',
        payload: {
          datasets: unassigned.datasets,
          scripts: unassigned.scripts,
        },
      });
    } catch (error) {
      if (!op.isCurrent() || isAbortError(error)) return;
      console.error('Failed to load unassigned legacy assets:', error);
    } finally {
      op.release();
    }
  }, []);

  const loadDatasets = useCallback(
    async (projectIdOverride?: string | null) => {
      const targetProjectId =
        projectIdOverride !== undefined ? projectIdOverride : state.currentProjectId;
      if (!targetProjectId) {
        if (projectEpochRef.current.currentProjectId === null) {
          dispatch({ type: 'SET_DATASETS', payload: [] });
        }
        return;
      }
      const op = projectEpochRef.current.beginOperation('datasets', targetProjectId);
      if (!op.isCurrent()) {
        op.release();
        return;
      }
      try {
        const datasets = await api.listDatasets({ projectId: targetProjectId }, op.signal);
        if (!op.isCurrent()) return;
        dispatch({ type: 'SET_DATASETS', payload: datasets });
      } catch (error) {
        if (!op.isCurrent() || isAbortError(error)) return;
        console.error('Failed to load datasets:', error);
      } finally {
        op.release();
      }
    },
    [state.currentProjectId]
  );

  const loadScripts = useCallback(
    async (projectIdOverride?: string | null) => {
      const targetProjectId =
        projectIdOverride !== undefined ? projectIdOverride : state.currentProjectId;
      if (!targetProjectId) {
        if (projectEpochRef.current.currentProjectId === null) {
          dispatch({ type: 'SET_SCRIPTS', payload: [] });
        }
        return;
      }
      const op = projectEpochRef.current.beginOperation('scripts', targetProjectId);
      if (!op.isCurrent()) {
        op.release();
        return;
      }
      try {
        const scripts = await api.listScripts({ projectId: targetProjectId }, op.signal);
        if (!op.isCurrent()) return;
        dispatch({ type: 'SET_SCRIPTS', payload: scripts });
      } catch (error) {
        if (!op.isCurrent() || isAbortError(error)) return;
        console.error('Failed to load scripts:', error);
      } finally {
        op.release();
      }
    },
    [state.currentProjectId]
  );

  const loadReferences = useCallback(
    async (projectIdOverride?: string | null) => {
      const targetProjectId =
        projectIdOverride !== undefined ? projectIdOverride : state.currentProjectId;
      if (!targetProjectId) {
        if (projectEpochRef.current.currentProjectId === null) {
          dispatch({ type: 'SET_REFERENCES', payload: [] });
        }
        return;
      }
      const op = projectEpochRef.current.beginOperation('references', targetProjectId);
      if (!op.isCurrent()) {
        op.release();
        return;
      }
      try {
        const references = await api.listReferences(targetProjectId, op.signal);
        if (!op.isCurrent()) return;
        dispatch({ type: 'SET_REFERENCES', payload: references });
      } catch (error) {
        if (!op.isCurrent() || isAbortError(error)) return;
        console.error('Failed to load references:', error);
      } finally {
        op.release();
      }
    },
    [state.currentProjectId]
  );

  const loadProjectTree = useCallback(
    async (projectIdOverride?: string | null) => {
      const targetProjectId =
        projectIdOverride !== undefined ? projectIdOverride : state.currentProjectId;
      if (!targetProjectId) {
        if (projectEpochRef.current.currentProjectId === null) {
          dispatch({ type: 'SET_PROJECT_TREE', payload: null });
        }
        return;
      }
      const op = projectEpochRef.current.beginOperation('projectTree', targetProjectId);
      if (!op.isCurrent()) {
        op.release();
        return;
      }
      try {
        const tree = await api.getProjectTree(targetProjectId, op.signal);
        if (!op.isCurrent()) return;
        dispatch({ type: 'SET_PROJECT_TREE', payload: tree });
      } catch (error) {
        if (!op.isCurrent() || isAbortError(error)) return;
        console.error('Failed to load project tree:', error);
      } finally {
        op.release();
      }
    },
    [state.currentProjectId]
  );

  const loadConversations = useCallback(
    async (projectIdOverride?: string | null) => {
      const targetProjectId =
        projectIdOverride !== undefined ? projectIdOverride : state.currentProjectId;
      await runLoadConversationsFlow({
        targetProjectId,
        coordinator: projectEpochRef.current,
        dispatch,
        api,
      });
    },
    [state.currentProjectId]
  );

  const refreshProjectsListOnly = useCallback(async () => {
    try {
      const projects = await api.listProjects();
      dispatch({ type: 'SET_PROJECTS', payload: projects });
      return projects;
    } catch (error) {
      if (isAbortError(error)) return [];
      console.error('Failed to refresh projects list:', error);
      return [];
    }
  }, []);

  const refreshDatasets = useCallback(async () => {
    const targetProjectId = state.currentProjectId;
    await Promise.all([
      loadDatasets(targetProjectId),
      loadScripts(targetProjectId),
      loadReferences(targetProjectId),
      loadProjectTree(targetProjectId),
      loadUnassignedAssets(),
      refreshProjectsListOnly(),
    ]);
  }, [
    loadDatasets,
    loadScripts,
    loadReferences,
    loadProjectTree,
    loadUnassignedAssets,
    refreshProjectsListOnly,
    state.currentProjectId,
  ]);

  const updateDatasetCatalog = useCallback(
    async (
      datasetId: string,
      payload: DatasetCatalogUpdateRequest,
      signal?: AbortSignal
    ): Promise<Dataset> => {
      const targetProjectId = state.currentProjectId;
      if (!targetProjectId) {
        throw new Error('请先选择课题项目后再修订数据集编目信息');
      }
      const updated = await api.updateDatasetCatalog(
        datasetId,
        payload,
        targetProjectId,
        signal
      );
      if (
        projectEpochRef.current.currentProjectId === targetProjectId &&
        updated.project_id === targetProjectId
      ) {
        dispatch({ type: 'UPSERT_DATASET', payload: updated });
        await Promise.all([
          loadProjectTree(targetProjectId),
          loadDatasets(targetProjectId),
        ]);
      }
      return updated;
    },
    [loadDatasets, loadProjectTree, state.currentProjectId]
  );

  const performSwitchProject = useCallback(async (projectId: string | null) => {
    if (isMountedRef.current) {
      setLineageDemoError(null);
    }
    await runSwitchProjectFlow({
      projectId,
      coordinator: projectEpochRef.current,
      dispatch,
      api,
      preferredConversationId: getPersistedConversationForProject(projectId),
      persistActiveConversationId: setPersistedConversationForProject,
      persistProjectId: (nextId) => {
        try {
          if (nextId) {
            localStorage.setItem(STORAGE_KEYS.CURRENT_PROJECT_ID, nextId);
          } else {
            localStorage.removeItem(STORAGE_KEYS.CURRENT_PROJECT_ID);
          }
        } catch {
          // Ignore storage errors
        }
      },
    });
  }, []);

  const switchProject = useCallback(
    async (projectId: string | null) => {
      cancelInFlightLineageDemoLoad();
      await performSwitchProject(projectId);
    },
    [cancelInFlightLineageDemoLoad, performSwitchProject]
  );

  const loadProjects = useCallback(async () => {
    try {
      const projects = await api.listProjects();
      dispatch({ type: 'SET_PROJECTS', payload: projects });

      const persisted = state.currentProjectId;
      const validPersisted =
        persisted && projects.some((p) => p.id === persisted) ? persisted : null;

      if (validPersisted) {
        await switchProject(validPersisted);
      } else if (projects.length > 0) {
        await switchProject(projects[0].id);
      } else {
        await switchProject(null);
      }
    } catch (error) {
      console.error('Failed to load projects:', error);
    }
  }, [state.currentProjectId, switchProject]);

  const renameProject = useCallback(
    async (projectId: string, newName: string) => {
      const updated = await api.updateProject(projectId, { name: newName.trim() });
      const nextProjects = state.projects.map((p) => (p.id === projectId ? updated : p));
      dispatch({ type: 'SET_PROJECTS', payload: nextProjects });
      if (projectEpochRef.current.currentProjectId === projectId) {
        await loadProjectTree(projectId);
      }
    },
    [state.projects, loadProjectTree]
  );

  const deleteProjectWorkspace = useCallback(
    async (projectId: string) => {
      // Throws ApiError on non-204 (e.g. 409/500/503/quarantined); caller displays error banner without state loss
      await api.deleteProject(projectId);
      setPersistedConversationForProject(projectId, null);

      const deletingActiveProject =
        state.currentProjectId === projectId ||
        projectEpochRef.current.currentProjectId === projectId;

      if (deletingActiveProject) {
        cancelInFlightLineageDemoLoad();
        // Immediately increment epoch & abort all in-flight operations for the deleted project
        projectEpochRef.current.advanceEpoch(null);
      }

      const remainingProjects = await refreshProjectsListOnly();
      if (deletingActiveProject) {
        const nextProject = remainingProjects.length > 0 ? remainingProjects[0].id : null;
        await switchProject(nextProject);
      }
    },
    [cancelInFlightLineageDemoLoad, refreshProjectsListOnly, state.currentProjectId, switchProject]
  );

  const assignDatasetToCurrentProject = useCallback(
    async (datasetId: string) => {
      if (!state.currentProjectId) {
        throw new Error('请先选择或创建一个目标课题项目后再归入资产');
      }
      await api.assignDatasetToProject(datasetId, state.currentProjectId);
      await refreshDatasets();
    },
    [state.currentProjectId, refreshDatasets]
  );

  const assignScriptToCurrentProject = useCallback(
    async (scriptId: string) => {
      if (!state.currentProjectId) {
        throw new Error('请先选择或创建一个目标课题项目后再归入脚本');
      }
      await api.assignScriptToProject(scriptId, state.currentProjectId);
      await refreshDatasets();
    },
    [state.currentProjectId, refreshDatasets]
  );

  const setHistoryDrawerOpen = useCallback(
    (open: boolean) => {
      dispatch({ type: 'SET_HISTORY_DRAWER_OPEN', payload: open });
      if (open && state.currentProjectId) {
        void loadConversations(state.currentProjectId);
      }
    },
    [loadConversations, state.currentProjectId]
  );

  const setCapabilitiesDrawerOpen = useCallback((open: boolean) => {
    dispatch({ type: 'SET_CAPABILITIES_DRAWER_OPEN', payload: open });
  }, []);

  const setAuditDrawerOpen = useCallback((open: boolean) => {
    dispatch({ type: 'SET_AUDIT_DRAWER_OPEN', payload: open });
  }, []);

  const seedSyntheticDemoProject = useCallback(async (): Promise<SeedSyntheticDemoResponse> => {
    if (seedDemoInFlightRef.current) {
      return seedDemoInFlightRef.current;
    }
    cancelInFlightLineageDemoLoad();
    const promise = runSeedSyntheticDemoFlow({
      coordinator: projectEpochRef.current,
      dispatch,
      api,
      persistProjectId: (nextId) => {
        try {
          if (nextId) {
            localStorage.setItem(STORAGE_KEYS.CURRENT_PROJECT_ID, nextId);
          } else {
            localStorage.removeItem(STORAGE_KEYS.CURRENT_PROJECT_ID);
          }
        } catch {
          // Ignore storage errors
        }
      },
    }).finally(() => {
      seedDemoInFlightRef.current = null;
    });
    seedDemoInFlightRef.current = promise;
    return promise;
  }, [cancelInFlightLineageDemoLoad]);

  const restoreConversation = useCallback(
    async (conversationId: string) => {
      await runRestoreConversationFlow({
        conversationId,
        activeProjectId: state.currentProjectId,
        coordinator: projectEpochRef.current,
        dispatch,
        api,
        persistActiveConversationId: setPersistedConversationForProject,
      });
    },
    [state.currentProjectId]
  );

  const deleteConversationHistory = useCallback(
    async (conversationId: string) => {
      const activeProjectId = state.currentProjectId;
      if (!activeProjectId) {
        throw new Error('请先选择课题项目后再删除历史会话');
      }
      const capturedEpoch = projectEpochRef.current.currentEpoch;
      await api.deleteConversation(conversationId, activeProjectId);
      if (
        projectEpochRef.current.currentEpoch !== capturedEpoch ||
        projectEpochRef.current.currentProjectId !== activeProjectId
      ) {
        return;
      }
      if (getPersistedConversationForProject(activeProjectId) === conversationId) {
        setPersistedConversationForProject(activeProjectId, null);
      }
      if (state.currentConversationId === conversationId) {
        dispatch({ type: 'CLEAR_MESSAGES' });
      }
      await Promise.all([
        loadConversations(activeProjectId),
        refreshProjectsListOnly(),
      ]);
    },
    [
      state.currentProjectId,
      state.currentConversationId,
      loadConversations,
      refreshProjectsListOnly,
    ]
  );

  const sendMessage = useCallback(
    async (content: string, mentions: MentionRef[] = []) => {
      await runSendMessageStreamFlow({
        content,
        mentions,
        activeProjectId: state.currentProjectId,
        currentConversationId: state.currentConversationId,
        currentProvider: state.currentProvider,
        selectedDatasetId: state.selectedDatasetId,
        coordinator: projectEpochRef.current,
        dispatch,
        api,
        streamChat: streamChatMessage,
        onTurnSettled: (projectId) => {
          void loadConversations(projectId);
          void refreshProjectsListOnly();
        },
      });
    },
    [
      state.currentConversationId,
      state.currentProvider,
      state.currentProjectId,
      state.selectedDatasetId,
      loadConversations,
      refreshProjectsListOnly,
    ]
  );

  const retryMessage = useCallback(
    async (retryPayload: MessageRetryPayload) => {
      if (state.isProcessing) return;
      await sendMessage(retryPayload.content, retryPayload.mentions);
    },
    [sendMessage, state.isProcessing]
  );

  const resolveApproval = useCallback(
    async (
      approvalId: string,
      decision: 'approved' | 'rejected',
      selectedOption?: string
    ) => {
      const activeProjectId = state.currentProjectId;
      if (!activeProjectId) {
        throw new Error('请先选择课题项目后再处理审批检查点');
      }
      const op = projectEpochRef.current.beginOperation(undefined, activeProjectId);
      if (!op.isCurrent()) {
        op.release();
        return;
      }
      try {
        const updated = await api.resolveHarnessApproval(
          approvalId,
          {
            decision,
            selected_option: selectedOption,
          },
          activeProjectId,
          op.signal
        );
        if (!op.isCurrent()) {
          return;
        }
        dispatch({
          type: 'UPDATE_APPROVAL_STATUS',
          payload: {
            approval_id: approvalId,
            status: updated.status,
            selected_option: updated.selected_option,
          },
        });
      } catch (error) {
        if (!op.isCurrent() || isAbortError(error)) {
          return;
        }
        throw error;
      } finally {
        op.release();
      }
    },
    [state.currentProjectId]
  );

  const clearChat = () => {
    projectEpochRef.current.abortKeys(['chatStream', 'restoreConversation', 'sessionAudit']);
    if (state.currentProjectId) {
      setPersistedConversationForProject(state.currentProjectId, null);
    }
    dispatch({ type: 'SET_PROCESSING', payload: false });
    dispatch({ type: 'CLEAR_MESSAGES' });
  };

  const setProvider = (provider: string) => {
    dispatch({ type: 'SET_PROVIDER', payload: provider });
  };

  const openUploadModal = () => {
    dispatch({ type: 'SET_UPLOAD_MODAL_OPEN', payload: true });
  };

  const closeUploadModal = () => {
    projectEpochRef.current.abortKeys(['datasetUpload']);
    dispatch({ type: 'SET_UPLOAD_MODAL_OPEN', payload: false });
  };

  const viewDatasetMetadata = useCallback(
    async (datasetId: string, projectIdOverride?: string | null) => {
      const activeProjectId =
        projectIdOverride !== undefined ? projectIdOverride : state.currentProjectId;
      if (!activeProjectId) return;

      const op = projectEpochRef.current.beginOperation('metadata', activeProjectId);
      if (!op.isCurrent()) {
        op.release();
        return;
      }

      dispatch({ type: 'SET_SELECTED_SCRIPT', payload: null });
      dispatch({ type: 'SET_SELECTED_REFERENCE', payload: null });
      dispatch({ type: 'SET_SELECTED_FILE_PREVIEW', payload: null });
      dispatch({ type: 'SET_FILE_PREVIEW_DATA', payload: null });
      dispatch({ type: 'SET_SELECTED_DATASET', payload: datasetId });
      dispatch({ type: 'SET_METADATA_LOADING', payload: true });
      const retainQualityTab = state.activeTab === 'quality' && activeProjectId === state.currentProjectId;
      if (!retainQualityTab && (projectIdOverride !== undefined || state.activeTab !== 'variables')) {
        dispatch({ type: 'SET_ACTIVE_TAB', payload: 'metadata' });
      }

      try {
        const metadataData = await api.getDatasetLineage(
          datasetId,
          activeProjectId,
          op.signal
        );
        if (!op.isCurrent()) return;
        dispatch({ type: 'SET_METADATA_DATA', payload: metadataData });
      } catch (error) {
        if (!op.isCurrent() || isAbortError(error)) return;
        console.error('Failed to load metadata:', error);
        dispatch({ type: 'SET_METADATA_DATA', payload: null });
      } finally {
        if (op.isCurrent()) {
          dispatch({ type: 'SET_METADATA_LOADING', payload: false });
        }
        op.release();
      }
    },
    [state.currentProjectId, state.activeTab]
  );

  const loadSyntheticLineageDemo = useCallback(async () => {
    return runLoadSyntheticLineageDemoFlow({
      refs: lineageDemoGuardRef.current,
      coordinator: projectEpochRef.current,
      isMounted: () => isMountedRef.current,
      seedLineageDemo: (signal) => projectsApi.seedLineageDemo(signal),
      listProjects: (signal) => api.listProjects(signal),
      onProjectsLoaded: (projects) => {
        if (isMountedRef.current) {
          dispatch({ type: 'SET_PROJECTS', payload: projects });
        }
      },
      switchProject: (projectId) => performSwitchProject(projectId),
      isProjectStillActive: (projectId) =>
        isMountedRef.current &&
        projectEpochRef.current.currentProjectId === projectId,
      focusDatasetLineage: async (datasetId, projectId) => {
        if (
          !isMountedRef.current ||
          projectEpochRef.current.currentProjectId !== projectId
        ) {
          return;
        }
        dispatch({ type: 'SET_ACTIVE_TAB', payload: 'metadata' });
        await viewDatasetMetadata(datasetId, projectId);
      },
      onLoading: (loading) => {
        if (isMountedRef.current) {
          setLineageDemoLoading(loading);
        }
      },
      onError: (err) => {
        if (isMountedRef.current) {
          setLineageDemoError(err);
        }
      },
    });
  }, [performSwitchProject, viewDatasetMetadata]);

  const viewScript = (scriptId: string) => {
    dispatch({ type: 'SET_SELECTED_FILE_PREVIEW', payload: null });
    dispatch({ type: 'SET_SELECTED_DATASET', payload: null });
    dispatch({ type: 'SET_SELECTED_REFERENCE', payload: null });
    dispatch({ type: 'SET_METADATA_DATA', payload: null });
    dispatch({ type: 'SET_SELECTED_SCRIPT', payload: scriptId });
    dispatch({ type: 'SET_ACTIVE_TAB', payload: 'content' });
  };

  const viewReference = useCallback((referenceId: string) => {
    dispatch({ type: 'SET_SELECTED_FILE_PREVIEW', payload: null });
    dispatch({ type: 'SET_SELECTED_SCRIPT', payload: null });
    dispatch({ type: 'SET_SELECTED_REFERENCE', payload: referenceId });
    dispatch({ type: 'SET_ACTIVE_TAB', payload: 'reference' });
  }, []);

  const uploadReferenceDocument = useCallback(
    async (file: File): Promise<ReferenceDocumentDetail> => {
      const activeProjectId = state.currentProjectId;
      if (!activeProjectId) {
        throw new Error('请先选择课题项目后再上传临床方案或 SAP 参考文档');
      }
      const op = projectEpochRef.current.beginOperation('referenceUpload', activeProjectId);
      if (!op.isCurrent()) {
        op.release();
        throw new Error('Project changed before reference upload started');
      }
      try {
        const uploaded = await api.uploadReference(file, activeProjectId, op.signal);
        if (op.isCurrent() && uploaded.project_id === activeProjectId) {
          const summary: ReferenceDocumentSummary = {
            id: uploaded.id,
            project_id: uploaded.project_id,
            filename: uploaded.filename,
            title: uploaded.title,
            file_type: uploaded.file_type,
            file_size: uploaded.file_size,
            sha256: uploaded.sha256,
            page_count: uploaded.page_count,
            section_count: uploaded.section_count,
            char_count: uploaded.char_count,
            has_text_layer: uploaded.has_text_layer,
            parse_status: uploaded.parse_status,
            parse_warning: uploaded.parse_warning,
            created_at: uploaded.created_at,
            updated_at: uploaded.updated_at,
          };
          dispatch({ type: 'ADD_REFERENCE', payload: summary });
          dispatch({ type: 'SET_SELECTED_FILE_PREVIEW', payload: null });
          dispatch({ type: 'SET_SELECTED_SCRIPT', payload: null });
          dispatch({ type: 'SET_SELECTED_REFERENCE', payload: uploaded.id });
          dispatch({ type: 'SET_ACTIVE_TAB', payload: 'reference' });
        }
        return uploaded;
      } finally {
        op.release();
      }
    },
    [state.currentProjectId]
  );

  const deleteReferenceDocument = useCallback(
    async (referenceId: string): Promise<void> => {
      const activeProjectId = state.currentProjectId;
      if (!activeProjectId) {
        throw new Error('请先选择课题项目后再删除参考文档');
      }
      const capturedEpoch = projectEpochRef.current.currentEpoch;
      await api.deleteReference(referenceId, activeProjectId);
      if (
        projectEpochRef.current.currentEpoch !== capturedEpoch ||
        projectEpochRef.current.currentProjectId !== activeProjectId
      ) {
        return;
      }
      const wasSelected = state.selectedReferenceId === referenceId;
      dispatch({ type: 'REMOVE_REFERENCE', payload: referenceId });
      if (wasSelected && state.activeTab === 'reference') {
        const remaining = state.references.filter(
          (r) => r.id !== referenceId && r.project_id === activeProjectId
        );
        if (remaining.length > 0) {
          dispatch({ type: 'SET_SELECTED_REFERENCE', payload: remaining[0].id });
        } else {
          dispatch({ type: 'SET_ACTIVE_TAB', payload: 'content' });
        }
      }
    },
    [state.activeTab, state.currentProjectId, state.references, state.selectedReferenceId]
  );

  const updateScript = async (scriptId: string, data: Partial<ScriptCreate>) => {
    const activeProjectId = state.currentProjectId;
    if (!activeProjectId) {
      throw new Error('请先选择课题项目后再更新脚本');
    }
    const capturedEpoch = projectEpochRef.current.currentEpoch;
    const updatedScript = await api.updateScript(scriptId, data, activeProjectId);
    if (
      projectEpochRef.current.currentEpoch !== capturedEpoch ||
      projectEpochRef.current.currentProjectId !== activeProjectId
    ) {
      return;
    }
    const updatedScripts = state.scripts.map((s) =>
      s.id === scriptId ? updatedScript : s
    );
    dispatch({ type: 'SET_SCRIPTS', payload: updatedScripts });
  };

  const createScript = async (data: ScriptCreate, signal?: AbortSignal) => {
    const targetProjectId = data.project_id ?? state.currentProjectId ?? undefined;
    if (!targetProjectId) {
      throw new Error('请先选择课题项目后再创建脚本');
    }
    const capturedEpoch = projectEpochRef.current.currentEpoch;
    const scopedPayload: ScriptCreate = {
      ...data,
      project_id: targetProjectId,
    };
    const newScript = await api.createScript(scopedPayload, signal);
    if (
      projectEpochRef.current.currentEpoch === capturedEpoch &&
      projectEpochRef.current.currentProjectId === targetProjectId &&
      newScript.project_id === targetProjectId
    ) {
      dispatch({ type: 'SET_SCRIPTS', payload: [newScript, ...state.scripts] });
    }
    void refreshProjectsListOnly();
    return newScript;
  };

  const deleteScript = async (scriptId: string) => {
    const activeProjectId = state.currentProjectId;
    if (!activeProjectId) {
      throw new Error('请先选择课题项目后再删除脚本');
    }
    const capturedEpoch = projectEpochRef.current.currentEpoch;
    await api.deleteScript(scriptId, activeProjectId);
    if (
      projectEpochRef.current.currentEpoch !== capturedEpoch ||
      projectEpochRef.current.currentProjectId !== activeProjectId
    ) {
      return;
    }
    const updatedScripts = state.scripts.filter((s) => s.id !== scriptId);
    dispatch({ type: 'SET_SCRIPTS', payload: updatedScripts });
    if (state.selectedScriptId === scriptId) {
      dispatch({ type: 'SET_SELECTED_SCRIPT', payload: null });
    }
    void refreshProjectsListOnly();
  };

  const viewFile = async (
    datasetId: string,
    fileId: string,
    fileName: string,
    fileType: string
  ) => {
    const activeProjectId = state.currentProjectId;
    if (!activeProjectId) return;

    const op = projectEpochRef.current.beginOperation('filePreview', activeProjectId);
    if (!op.isCurrent()) {
      op.release();
      return;
    }

    dispatch({ type: 'SET_SELECTED_SCRIPT', payload: null });
    dispatch({ type: 'SET_SELECTED_REFERENCE', payload: null });
    dispatch({
      type: 'SET_SELECTED_FILE_PREVIEW',
      payload: { datasetId, fileId, fileName, fileType },
    });
    dispatch({ type: 'SET_SELECTED_DATASET', payload: datasetId });
    dispatch({ type: 'SET_FILE_PREVIEW_LOADING', payload: true });
    dispatch({ type: 'SET_ACTIVE_TAB', payload: 'content' });

    try {
      if (isTabularFileType(fileType)) {
        const previewData = fileType.toLowerCase() === 'parquet'
          ? await api.getFilePreview(
              datasetId, fileId, activeProjectId, { metadataOnly: true }, op.signal
            )
          : await api.getFilePreview(datasetId, fileId, activeProjectId, op.signal);
        if (!op.isCurrent()) return;
        dispatch({ type: 'SET_FILE_PREVIEW_DATA', payload: previewData });
      } else {
        dispatch({ type: 'SET_FILE_PREVIEW_DATA', payload: null });
      }
    } catch (error) {
      if (!op.isCurrent() || isAbortError(error)) return;
      console.error('Failed to load file preview:', error);
      dispatch({ type: 'SET_FILE_PREVIEW_DATA', payload: null });
    } finally {
      if (op.isCurrent()) {
        dispatch({ type: 'SET_FILE_PREVIEW_LOADING', payload: false });
      }
    }

    try {
      if (!op.isCurrent()) return;
      const metadataData = await api.getDatasetLineage(
        datasetId,
        activeProjectId,
        op.signal
      );
      if (!op.isCurrent()) return;
      dispatch({ type: 'SET_METADATA_DATA', payload: metadataData });
    } catch (error) {
      if (!op.isCurrent() || isAbortError(error)) return;
      console.error('Failed to load metadata:', error);
      dispatch({ type: 'SET_METADATA_DATA', payload: null });
    } finally {
      op.release();
    }
  };

  useEffect(() => {
    if (state.currentProjectId && state.currentConversationId) {
      setPersistedConversationForProject(state.currentProjectId, state.currentConversationId);
    }
  }, [state.currentProjectId, state.currentConversationId]);

  // Bootstrap projects & isolated active project workspace on mount, and abort all on unmount
  useEffect(() => {
    isMountedRef.current = true;
    const coordinator = projectEpochRef.current;
    const demoGuard = lineageDemoGuardRef.current;
    void loadProjects();
    return () => {
      isMountedRef.current = false;
      invalidateLineageDemoLoad(demoGuard);
      coordinator.abortAll();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <AppContext.Provider
      value={{
        state,
        dispatch,
        projectEpochCoordinator: projectEpochRef.current,
        beginScopedOperation,
        selectFile,
        setDatasetTreeViewMode,
        toggleFolder,
        setSidebarSearchQuery,
        toggleSidebar,
        setSidebarWidth,
        setActiveTab,
        sendMessage,
        retryMessage,
        resolveApproval,
        clearChat,
        setProvider,
        setHistoryDrawerOpen,
        setCapabilitiesDrawerOpen,
        setAuditDrawerOpen,
        seedSyntheticDemoProject,
        loadConversations,
        restoreConversation,
        deleteConversationHistory,
        openUploadModal,
        closeUploadModal,
        loadDatasets,
        refreshDatasets,
        updateDatasetCatalog,
        loadProjects,
        switchProject,
        renameProject,
        deleteProjectWorkspace,
        loadProjectTree,
        loadUnassignedAssets,
        assignDatasetToCurrentProject,
        assignScriptToCurrentProject,
        viewDatasetMetadata,
        lineageDemoLoading,
        lineageDemoError,
        clearLineageDemoError,
        loadSyntheticLineageDemo,
        loadScripts,
        viewScript,
        updateScript,
        createScript,
        deleteScript,
        loadReferences,
        uploadReferenceDocument,
        viewReference,
        deleteReferenceDocument,
        viewFile,
      }}
    >
      {children}
    </AppContext.Provider>
  );
}

// eslint-disable-next-line react-refresh/only-export-components
export function useApp() {
  const context = useContext(AppContext);
  if (!context) {
    throw new Error('useApp must be used within AppProvider');
  }
  return context;
}
