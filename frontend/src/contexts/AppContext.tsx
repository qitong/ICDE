import { createContext, useContext, useReducer, useEffect, useCallback, useRef } from 'react';
import type { ReactNode } from 'react';
import type {
  AppState,
  AppAction,
  Message,
  TabType,
  MentionRef,
  ToolCallStatus,
  Script,
  ScriptCreate,
} from '../types';
import { api, streamChatMessage } from '../services/api';
import {
  appReducer,
  createInitialAppState,
  DEFAULT_SIDEBAR_WIDTH,
  mapApiChatMessagesToUiMessages,
  MAX_SIDEBAR_WIDTH,
  MIN_SIDEBAR_WIDTH,
} from '../utils/workspaceState';

const STORAGE_KEYS = {
  CURRENT_PROJECT_ID: 'icde_current_project_id',
  SIDEBAR_WIDTH: 'icde_sidebar_width',
};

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

const initialState: AppState = createInitialAppState({
  persistedProjectId: getPersistedProjectId(),
  persistedSidebarWidth: getPersistedSidebarWidth(),
});

interface AppContextValue {
  state: AppState;
  dispatch: React.Dispatch<AppAction>;
  selectFile: (id: string) => void;
  toggleFolder: (id: string) => void;
  setSidebarSearchQuery: (query: string) => void;
  toggleSidebar: () => void;
  setSidebarWidth: (width: number) => void;
  setActiveTab: (tab: TabType) => void;
  sendMessage: (content: string, mentions?: MentionRef[]) => Promise<void>;
  resolveApproval: (
    approvalId: string,
    decision: 'approved' | 'rejected',
    selectedOption?: string
  ) => Promise<void>;
  clearChat: () => void;
  setProvider: (provider: string) => void;
  setHistoryDrawerOpen: (open: boolean) => void;
  loadConversations: (projectId?: string | null) => Promise<void>;
  restoreConversation: (conversationId: string) => Promise<void>;
  deleteConversationHistory: (conversationId: string) => Promise<void>;
  openUploadModal: () => void;
  closeUploadModal: () => void;
  loadDatasets: (projectIdOverride?: string | null) => Promise<void>;
  refreshDatasets: () => Promise<void>;
  loadProjects: () => Promise<void>;
  switchProject: (projectId: string | null) => Promise<void>;
  renameProject: (projectId: string, newName: string) => Promise<void>;
  deleteProjectWorkspace: (projectId: string) => Promise<void>;
  loadProjectTree: (projectIdOverride?: string | null) => Promise<void>;
  loadUnassignedAssets: () => Promise<void>;
  assignDatasetToCurrentProject: (datasetId: string) => Promise<void>;
  assignScriptToCurrentProject: (scriptId: string) => Promise<void>;
  viewDatasetMetadata: (datasetId: string) => Promise<void>;
  loadScripts: (projectIdOverride?: string | null) => Promise<void>;
  viewScript: (scriptId: string) => void;
  updateScript: (scriptId: string, data: Partial<ScriptCreate>) => Promise<void>;
  createScript: (data: ScriptCreate) => Promise<Script>;
  deleteScript: (scriptId: string) => Promise<void>;
  viewFile: (datasetId: string, fileId: string, fileName: string, fileType: string) => Promise<void>;
}

const AppContext = createContext<AppContextValue | null>(null);

export function AppProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(appReducer, initialState);
  const projectSwitchSeqRef = useRef(0);

  const selectFile = (id: string) => {
    dispatch({ type: 'SELECT_FILE', payload: id });
  };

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
    try {
      const unassigned = await api.listUnassignedAssets();
      dispatch({
        type: 'SET_UNASSIGNED_ASSETS',
        payload: {
          datasets: unassigned.datasets,
          scripts: unassigned.scripts,
        },
      });
    } catch (error) {
      console.error('Failed to load unassigned legacy assets:', error);
    }
  }, []);

  const loadDatasets = useCallback(
    async (projectIdOverride?: string | null) => {
      const targetProjectId =
        projectIdOverride !== undefined ? projectIdOverride : state.currentProjectId;
      if (!targetProjectId) {
        dispatch({ type: 'SET_DATASETS', payload: [] });
        return;
      }
      try {
        const datasets = await api.listDatasets({ projectId: targetProjectId });
        dispatch({ type: 'SET_DATASETS', payload: datasets });
      } catch (error) {
        console.error('Failed to load datasets:', error);
      }
    },
    [state.currentProjectId]
  );

  const loadScripts = useCallback(
    async (projectIdOverride?: string | null) => {
      const targetProjectId =
        projectIdOverride !== undefined ? projectIdOverride : state.currentProjectId;
      if (!targetProjectId) {
        dispatch({ type: 'SET_SCRIPTS', payload: [] });
        return;
      }
      try {
        const scripts = await api.listScripts({ projectId: targetProjectId });
        dispatch({ type: 'SET_SCRIPTS', payload: scripts });
      } catch (error) {
        console.error('Failed to load scripts:', error);
      }
    },
    [state.currentProjectId]
  );

  const loadProjectTree = useCallback(
    async (projectIdOverride?: string | null) => {
      const targetProjectId =
        projectIdOverride !== undefined ? projectIdOverride : state.currentProjectId;
      if (!targetProjectId) {
        dispatch({ type: 'SET_PROJECT_TREE', payload: null });
        return;
      }
      try {
        const tree = await api.getProjectTree(targetProjectId);
        dispatch({ type: 'SET_PROJECT_TREE', payload: tree });
      } catch (error) {
        console.error('Failed to load project tree:', error);
      }
    },
    [state.currentProjectId]
  );

  const loadConversations = useCallback(
    async (projectIdOverride?: string | null) => {
      const targetProjectId =
        projectIdOverride !== undefined ? projectIdOverride : state.currentProjectId;
      if (!targetProjectId) {
        dispatch({ type: 'SET_CONVERSATIONS', payload: [] });
        return;
      }
      dispatch({ type: 'SET_CONVERSATIONS_LOADING', payload: true });
      try {
        const list = await api.listConversations(targetProjectId);
        dispatch({ type: 'SET_CONVERSATIONS', payload: list });
      } catch (error) {
        console.error('Failed to load conversations:', error);
      } finally {
        dispatch({ type: 'SET_CONVERSATIONS_LOADING', payload: false });
      }
    },
    [state.currentProjectId]
  );

  const refreshProjectsListOnly = useCallback(async () => {
    try {
      const projects = await api.listProjects();
      dispatch({ type: 'SET_PROJECTS', payload: projects });
      return projects;
    } catch (error) {
      console.error('Failed to refresh projects list:', error);
      return [];
    }
  }, []);

  const refreshDatasets = useCallback(async () => {
    await Promise.all([
      loadDatasets(state.currentProjectId),
      loadScripts(state.currentProjectId),
      loadProjectTree(state.currentProjectId),
      loadUnassignedAssets(),
      refreshProjectsListOnly(),
    ]);
  }, [
    loadDatasets,
    loadScripts,
    loadProjectTree,
    loadUnassignedAssets,
    refreshProjectsListOnly,
    state.currentProjectId,
  ]);

  const switchProject = useCallback(
    async (projectId: string | null) => {
      const seq = ++projectSwitchSeqRef.current;
      dispatch({ type: 'RESET_PROJECT_WORKSPACE', payload: projectId });

      try {
        if (projectId) {
          localStorage.setItem(STORAGE_KEYS.CURRENT_PROJECT_ID, projectId);
        } else {
          localStorage.removeItem(STORAGE_KEYS.CURRENT_PROJECT_ID);
        }
      } catch {
        // Ignore storage errors
      }

      if (!projectId) {
        await loadUnassignedAssets();
        return;
      }

      const [datasetsRes, scriptsRes, treeRes, convsRes, unassignedRes] =
        await Promise.allSettled([
          api.listDatasets({ projectId }),
          api.listScripts({ projectId }),
          api.getProjectTree(projectId),
          api.listConversations(projectId),
          api.listUnassignedAssets(),
        ]);

      if (projectSwitchSeqRef.current !== seq) {
        return;
      }

      if (datasetsRes.status === 'fulfilled') {
        dispatch({ type: 'SET_DATASETS', payload: datasetsRes.value });
      }
      if (scriptsRes.status === 'fulfilled') {
        dispatch({ type: 'SET_SCRIPTS', payload: scriptsRes.value });
      }
      if (treeRes.status === 'fulfilled') {
        dispatch({ type: 'SET_PROJECT_TREE', payload: treeRes.value });
      }
      if (convsRes.status === 'fulfilled') {
        dispatch({ type: 'SET_CONVERSATIONS', payload: convsRes.value });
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
    },
    [loadUnassignedAssets]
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
      if (state.currentProjectId === projectId) {
        await loadProjectTree(projectId);
      }
    },
    [state.projects, state.currentProjectId, loadProjectTree]
  );

  const deleteProjectWorkspace = useCallback(
    async (projectId: string) => {
      // Throws ApiError on non-204 (e.g. 409/500/503/quarantined); caller displays error banner without state loss
      await api.deleteProject(projectId);

      const remainingProjects = await refreshProjectsListOnly();
      if (state.currentProjectId === projectId) {
        const nextProject = remainingProjects.length > 0 ? remainingProjects[0].id : null;
        await switchProject(nextProject);
      }
    },
    [refreshProjectsListOnly, state.currentProjectId, switchProject]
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

  const restoreConversation = useCallback(
    async (conversationId: string) => {
      const detail = await api.getConversation(
        conversationId,
        state.currentProjectId || undefined
      );
      const restoredMessages = mapApiChatMessagesToUiMessages(detail.messages);
      dispatch({
        type: 'RESTORE_CONVERSATION',
        payload: {
          conversationId: detail.id,
          messages: restoredMessages,
        },
      });
    },
    [state.currentProjectId]
  );

  const deleteConversationHistory = useCallback(
    async (conversationId: string) => {
      await api.deleteConversation(conversationId, state.currentProjectId || undefined);
      if (state.currentConversationId === conversationId) {
        dispatch({ type: 'CLEAR_MESSAGES' });
      }
      await Promise.all([
        loadConversations(state.currentProjectId),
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
      const activeProjectId = state.currentProjectId;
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
        const stream = streamChatMessage({
          message: content,
          mentions,
          conversation_id: state.currentConversationId || undefined,
          provider: state.currentProvider,
          project_id: activeProjectId || undefined,
          stream: true,
          mode: 'harness',
        });

        let resolvedConversationId = state.currentConversationId;

        for await (const chunk of stream) {
          if (chunk.conversation_id && !resolvedConversationId) {
            resolvedConversationId = chunk.conversation_id;
            dispatch({ type: 'SET_CONVERSATION_ID', payload: chunk.conversation_id });
          }

          if (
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
              if (activeProjectId) {
                void api.listDatasets({ projectId: activeProjectId }).then((datasets) => {
                  dispatch({ type: 'SET_DATASETS', payload: datasets });
                });
                void api.getProjectTree(activeProjectId).then((tree) => {
                  dispatch({ type: 'SET_PROJECT_TREE', payload: tree });
                });
              }
              const lineageTarget = state.selectedDatasetId || chunk.dataset_id;
              if (lineageTarget) {
                void api
                  .getDatasetLineage(lineageTarget, activeProjectId || undefined)
                  .then((meta) => {
                    if (!state.selectedDatasetId || state.selectedDatasetId === lineageTarget) {
                      dispatch({ type: 'SET_METADATA_DATA', payload: meta });
                    }
                  });
              }
            }
            if (chunk.event_name === 'script_saved' || chunk.event_name === 'canvas_updated') {
              if (activeProjectId) {
                void api.listScripts({ projectId: activeProjectId }).then((scripts) => {
                  dispatch({ type: 'SET_SCRIPTS', payload: scripts });
                });
              }
            }
          } else if (chunk.type === 'done') {
            if (chunk.conversation_id && !resolvedConversationId) {
              resolvedConversationId = chunk.conversation_id;
              dispatch({ type: 'SET_CONVERSATION_ID', payload: chunk.conversation_id });
            }
            dispatch({ type: 'COMPLETE_LAST_MESSAGE' });
          } else if (chunk.type === 'error') {
            throw new Error(chunk.error || 'Streaming error');
          }
        }

        dispatch({ type: 'COMPLETE_LAST_MESSAGE' });
        dispatch({ type: 'SET_PROCESSING', payload: false });

        if (activeProjectId) {
          void loadConversations(activeProjectId);
          void refreshProjectsListOnly();
        }
      } catch (error) {
        console.error('Chat error:', error);
        const errorMessage =
          error instanceof Error ? error.message : 'An unexpected API error occurred';

        dispatch({
          type: 'UPDATE_LAST_MESSAGE',
          payload: {
            content:
              `Unable to complete AI assistant request: ${errorMessage}.\n\n` +
              `Zero-Mock Policy: ICDE never fabricates clinical trial statistics when the LLM service is unavailable. ` +
              `Please configure a valid LLM API key in Settings (gear icon above) or execute deterministic Python transformation scripts directly in the Scripts workspace.`,
          },
        });
        dispatch({ type: 'COMPLETE_LAST_MESSAGE' });
        dispatch({ type: 'SET_PROCESSING', payload: false });

        if (activeProjectId) {
          void loadConversations(activeProjectId);
          void refreshProjectsListOnly();
        }
      }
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

  const resolveApproval = useCallback(
    async (
      approvalId: string,
      decision: 'approved' | 'rejected',
      selectedOption?: string
    ) => {
      const updated = await api.resolveHarnessApproval(approvalId, {
        decision,
        selected_option: selectedOption,
      });
      dispatch({
        type: 'UPDATE_APPROVAL_STATUS',
        payload: {
          approval_id: approvalId,
          status: updated.status,
          selected_option: updated.selected_option,
        },
      });
    },
    []
  );

  const clearChat = () => {
    dispatch({ type: 'CLEAR_MESSAGES' });
  };

  const setProvider = (provider: string) => {
    dispatch({ type: 'SET_PROVIDER', payload: provider });
  };

  const openUploadModal = () => {
    dispatch({ type: 'SET_UPLOAD_MODAL_OPEN', payload: true });
  };

  const closeUploadModal = () => {
    dispatch({ type: 'SET_UPLOAD_MODAL_OPEN', payload: false });
  };

  const viewDatasetMetadata = async (datasetId: string) => {
    dispatch({ type: 'SET_SELECTED_SCRIPT', payload: null });
    dispatch({ type: 'SET_SELECTED_DATASET', payload: datasetId });
    dispatch({ type: 'SET_METADATA_LOADING', payload: true });
    dispatch({ type: 'SET_ACTIVE_TAB', payload: 'metadata' });

    try {
      const metadataData = await api.getDatasetLineage(
        datasetId,
        state.currentProjectId || undefined
      );
      dispatch({ type: 'SET_METADATA_DATA', payload: metadataData });
    } catch (error) {
      console.error('Failed to load metadata:', error);
      dispatch({ type: 'SET_METADATA_DATA', payload: null });
    } finally {
      dispatch({ type: 'SET_METADATA_LOADING', payload: false });
    }
  };

  const viewScript = (scriptId: string) => {
    dispatch({ type: 'SET_SELECTED_FILE_PREVIEW', payload: null });
    dispatch({ type: 'SET_SELECTED_DATASET', payload: null });
    dispatch({ type: 'SET_METADATA_DATA', payload: null });
    dispatch({ type: 'SET_SELECTED_SCRIPT', payload: scriptId });
    dispatch({ type: 'SET_ACTIVE_TAB', payload: 'content' });
  };

  const updateScript = async (scriptId: string, data: Partial<ScriptCreate>) => {
    const updatedScript = await api.updateScript(
      scriptId,
      data,
      state.currentProjectId || undefined
    );
    const updatedScripts = state.scripts.map((s) =>
      s.id === scriptId ? updatedScript : s
    );
    dispatch({ type: 'SET_SCRIPTS', payload: updatedScripts });
  };

  const createScript = async (data: ScriptCreate) => {
    const scopedPayload: ScriptCreate = {
      ...data,
      project_id: data.project_id ?? (state.currentProjectId || undefined),
    };
    const newScript = await api.createScript(scopedPayload);
    if (!state.currentProjectId || newScript.project_id === state.currentProjectId) {
      dispatch({ type: 'SET_SCRIPTS', payload: [newScript, ...state.scripts] });
    }
    void refreshProjectsListOnly();
    return newScript;
  };

  const deleteScript = async (scriptId: string) => {
    await api.deleteScript(scriptId, state.currentProjectId || undefined);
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
    dispatch({ type: 'SET_SELECTED_SCRIPT', payload: null });
    dispatch({
      type: 'SET_SELECTED_FILE_PREVIEW',
      payload: { datasetId, fileId, fileName, fileType },
    });
    dispatch({ type: 'SET_SELECTED_DATASET', payload: datasetId });
    dispatch({ type: 'SET_FILE_PREVIEW_LOADING', payload: true });
    dispatch({ type: 'SET_ACTIVE_TAB', payload: 'content' });

    const scopeProjectId = state.currentProjectId || undefined;
    try {
      const tabularTypes = ['xlsx', 'xls', 'csv'];
      if (tabularTypes.includes(fileType.toLowerCase())) {
        const previewData = await api.getFilePreview(datasetId, fileId, scopeProjectId);
        dispatch({ type: 'SET_FILE_PREVIEW_DATA', payload: previewData });
      } else {
        dispatch({ type: 'SET_FILE_PREVIEW_DATA', payload: null });
      }
    } catch (error) {
      console.error('Failed to load file preview:', error);
      dispatch({ type: 'SET_FILE_PREVIEW_DATA', payload: null });
    } finally {
      dispatch({ type: 'SET_FILE_PREVIEW_LOADING', payload: false });
    }

    try {
      const metadataData = await api.getDatasetLineage(datasetId, scopeProjectId);
      dispatch({ type: 'SET_METADATA_DATA', payload: metadataData });
    } catch (error) {
      console.error('Failed to load metadata:', error);
      dispatch({ type: 'SET_METADATA_DATA', payload: null });
    }
  };

  // Bootstrap projects & isolated active project workspace on mount
  useEffect(() => {
    void loadProjects();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <AppContext.Provider
      value={{
        state,
        dispatch,
        selectFile,
        toggleFolder,
        setSidebarSearchQuery,
        toggleSidebar,
        setSidebarWidth,
        setActiveTab,
        sendMessage,
        resolveApproval,
        clearChat,
        setProvider,
        setHistoryDrawerOpen,
        loadConversations,
        restoreConversation,
        deleteConversationHistory,
        openUploadModal,
        closeUploadModal,
        loadDatasets,
        refreshDatasets,
        loadProjects,
        switchProject,
        renameProject,
        deleteProjectWorkspace,
        loadProjectTree,
        loadUnassignedAssets,
        assignDatasetToCurrentProject,
        assignScriptToCurrentProject,
        viewDatasetMetadata,
        loadScripts,
        viewScript,
        updateScript,
        createScript,
        deleteScript,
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
