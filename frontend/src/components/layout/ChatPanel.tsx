import { useState, useEffect, useCallback, useRef } from 'react';
import { MessageList } from '../chat/MessageList';
import { ChatInput } from '../chat/ChatInput';
import { CapabilitiesDrawer } from '../chat/CapabilitiesDrawer';
import { SessionAuditDrawer } from '../chat/SessionAuditDrawer';
import { GovernanceAuditDrawer } from '../workspace/GovernanceAuditDrawer';
import { LLMSettingsModal } from '../modals/LLMSettingsModal';
import {
  Activity,
  Bot,
  Sparkles,
  Settings,
  RefreshCw,
  ShieldCheck,
  History,
  Trash2,
  X,
  MessageSquare,
  AlertCircle,
} from 'lucide-react';
import { useApp } from '../../contexts/AppContext';
import { api } from '../../services/api';
import {
  HarnessStatusRequestTracker,
  runTwoStepConversationDeleteDecision,
} from '../../utils/workspaceAsyncFlows';
import type { HarnessStatus } from '../../types';

export function ChatPanel() {
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [governanceOpen, setGovernanceOpen] = useState(false);
  const [harnessStatusEntry, setHarnessStatusEntry] = useState<{
    projectId: string | null;
    status: HarnessStatus | null;
    error: string | null;
  }>({
    projectId: null,
    status: null,
    error: null,
  });
  const [harnessStatusLoading, setHarnessStatusLoading] = useState(false);
  const [confirmDeleteConvId, setConfirmDeleteConvId] = useState<string | null>(null);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [busyConvId, setBusyConvId] = useState<string | null>(null);
  const statusTrackerRef = useRef(new HarnessStatusRequestTracker());
  const activeProjectIdRef = useRef<string | null>(null);

  const {
    clearChat,
    state,
    projectEpochCoordinator,
    setHistoryDrawerOpen,
    setCapabilitiesDrawerOpen,
    setAuditDrawerOpen,
    seedSyntheticDemoProject,
    restoreConversation,
    deleteConversationHistory,
  } = useApp();

  const activeProject = state.projects.find((p) => p.id === state.currentProjectId);
  const isScopedToActiveProject = harnessStatusEntry.projectId === state.currentProjectId;
  const harnessStatus = isScopedToActiveProject ? harnessStatusEntry.status : null;
  const harnessStatusError = isScopedToActiveProject ? harnessStatusEntry.error : null;

  const fetchHarnessStatus = useCallback((projectId: string | null) => {
    activeProjectIdRef.current = projectId;
    void statusTrackerRef.current.fetchLatest({
      projectId,
      getActiveProjectId: () => activeProjectIdRef.current,
      fetchStatus: (pid, signal) => api.getHarnessStatus(pid, signal),
      onLoading: setHarnessStatusLoading,
      onReset: () =>
        setHarnessStatusEntry({
          projectId,
          status: null,
          error: null,
        }),
      onResolved: (status) =>
        setHarnessStatusEntry({
          projectId,
          status,
          error: null,
        }),
      onError: (errorMessage) =>
        setHarnessStatusEntry((prev) => ({
          projectId,
          status: errorMessage ? null : prev.projectId === projectId ? prev.status : null,
          error: errorMessage,
        })),
    });
  }, []);

  useEffect(() => {
    const tracker = statusTrackerRef.current;
    fetchHarnessStatus(state.currentProjectId);
    return () => {
      tracker.abortActive();
    };
  }, [fetchHarnessStatus, state.currentProjectId, state.capabilitiesDrawerOpen]);

  // Reset pending delete confirmation when project switches or drawer closes
  useEffect(() => {
    setConfirmDeleteConvId(null);
    setHistoryError(null);
  }, [state.currentProjectId, state.historyDrawerOpen]);

  useEffect(() => {
    if (!state.currentProjectId || state.historyDrawerOpen ||
        state.auditDrawerOpen || state.capabilitiesDrawerOpen) {
      setGovernanceOpen(false);
    }
  }, [state.currentProjectId, state.historyDrawerOpen,
      state.auditDrawerOpen, state.capabilitiesDrawerOpen]);

  const handleRestoreConversation = async (convId: string) => {
    if (busyConvId) return;
    setHistoryError(null);
    setBusyConvId(convId);
    try {
      await restoreConversation(convId);
    } catch (err) {
      setHistoryError(err instanceof Error ? err.message : '恢复历史会话失败');
    } finally {
      setBusyConvId(null);
    }
  };

  const handleCancelDeleteConversation = async (convId: string) => {
    const outcome = await runTwoStepConversationDeleteDecision({
      conversations: state.conversations,
      targetConversationId: convId,
      decision: 'cancel',
      deleteConversationHistory,
    });
    setConfirmDeleteConvId(outcome.confirmTargetId);
    setHistoryError(outcome.historyError);
  };

  const handleConfirmDeleteConversation = async (convId: string) => {
    if (busyConvId) return;
    setHistoryError(null);
    setBusyConvId(convId);
    try {
      const outcome = await runTwoStepConversationDeleteDecision({
        conversations: state.conversations,
        targetConversationId: convId,
        decision: 'confirm',
        deleteConversationHistory,
      });
      setConfirmDeleteConvId(outcome.confirmTargetId);
      setHistoryError(outcome.historyError);
    } finally {
      setBusyConvId(null);
    }
  };

  const formatUpdatedTime = (isoString: string) => {
    const dt = new Date(isoString);
    if (Number.isNaN(dt.getTime())) return '';
    return dt.toLocaleString('zh-CN', {
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    });
  };

  return (
    <aside className="relative w-[360px] h-full bg-background border-l border-border flex flex-col">
      {/* Panel header */}
      <div className="h-[52px] px-4 flex items-center justify-between border-b border-border">
        <div className="flex items-center gap-2 min-w-0">
          <div className="w-7 h-7 rounded-lg bg-primary/10 flex items-center justify-center shrink-0">
            <Bot size={16} className="text-primary" />
          </div>
          <div className="min-w-0">
            <h2 className="text-sm font-display font-semibold text-foreground truncate">
              AI Assistant
            </h2>
            <div className="flex items-center gap-1.5 text-xs text-muted">
              <span className="capitalize">{state.currentProvider}</span>
              {harnessStatus?.raw_guard_enabled && (
                <span
                  className="inline-flex items-center gap-0.5 text-[10px] px-1.5 py-0.5 rounded bg-surface border border-border text-muted"
                  title={
                    harnessStatus.available
                      ? `OpenCode Harness active (${harnessStatus.mcp_tools.length} MCP tools) · RAW datasets read-only`
                      : harnessStatus.diagnostic || 'RAW dataset guard active'
                  }
                >
                  <ShieldCheck size={10} className="text-success" />
                  <span>{harnessStatus.available ? 'OpenCode' : 'RAW Guard'}</span>
                </span>
              )}
            </div>
          </div>
        </div>
        <div className="flex items-center gap-1">
          <button type="button" aria-label="打开课题级数据治理审计" title="课题级数据治理审计"
            disabled={!state.currentProjectId} onClick={() => {
              setHistoryDrawerOpen(false);
              setAuditDrawerOpen(false);
              setCapabilitiesDrawerOpen(false);
              setGovernanceOpen(true);
            }}
            className="p-2 rounded-lg text-muted hover:text-foreground hover:bg-surface disabled:opacity-40">
            <ShieldCheck size={16} />
          </button>
          <button
            type="button"
            onClick={() => {
              setGovernanceOpen(false);
              setHistoryDrawerOpen(!state.historyDrawerOpen);
            }}
            disabled={!state.currentProjectId}
            aria-label="Toggle conversation history drawer"
            title={
              state.currentProjectId
                ? `历史会话 (${state.conversations.length})`
                : '请先选择课题项目'
            }
            className={`relative p-2 rounded-lg transition-colors disabled:opacity-40 ${
              state.historyDrawerOpen
                ? 'bg-primary/10 text-primary'
                : 'text-muted hover:text-foreground hover:bg-surface'
            }`}
          >
            <History size={16} />
            {state.conversations.length > 0 && (
              <span className="absolute -top-0.5 -right-0.5 min-w-[16px] h-4 px-1 rounded-full bg-primary text-white text-[10px] font-medium flex items-center justify-center">
                {state.conversations.length}
              </span>
            )}
          </button>
          <button
            type="button"
            data-testid="toggle-audit-drawer-btn"
            aria-label="Toggle session audit drawer"
            disabled={!state.currentProjectId || !state.currentConversationId}
            onClick={() => {
              setGovernanceOpen(false);
              setAuditDrawerOpen(!state.auditDrawerOpen);
            }}
            title={
              state.currentProjectId && state.currentConversationId
                ? '审计日志 (Audit Log) · Token / 延迟与脱敏导出'
                : '请先进入或选择一个会话以查看审计日志'
            }
            className={`p-2 rounded-lg transition-colors disabled:opacity-40 ${
              state.auditDrawerOpen
                ? 'bg-primary/10 text-primary'
                : 'text-muted hover:text-foreground hover:bg-surface'
            }`}
          >
            <Activity size={16} />
          </button>
          <button
            type="button"
            data-testid="toggle-capabilities-drawer-btn"
            aria-label="Toggle capabilities drawer"
            onClick={() => {
              setGovernanceOpen(false);
              setCapabilitiesDrawerOpen(!state.capabilitiesDrawerOpen);
            }}
            title="Capabilities · 工具状态与合成演示 (SYN-*)"
            className={`p-2 rounded-lg transition-colors ${
              state.capabilitiesDrawerOpen
                ? 'bg-primary/10 text-primary'
                : 'text-muted hover:text-foreground hover:bg-surface'
            }`}
          >
            <Sparkles size={16} />
          </button>
          <button
            type="button"
            onClick={clearChat}
            className="p-2 text-muted hover:text-foreground hover:bg-surface rounded-lg transition-colors"
            title="新建对话 (New conversation)"
          >
            <RefreshCw size={16} />
          </button>
          <button
            type="button"
            onClick={() => setSettingsOpen(true)}
            className="p-2 text-muted hover:text-foreground hover:bg-surface rounded-lg transition-colors"
            title="LLM Settings"
          >
            <Settings size={16} />
          </button>
        </div>
      </div>

      {/* Right-panel Session Observability & Sanitized Audit Drawer (PIS-F14) */}
      <SessionAuditDrawer
        isOpen={state.auditDrawerOpen}
        onClose={() => setAuditDrawerOpen(false)}
        projectId={state.currentProjectId}
        conversationId={state.currentConversationId}
        coordinator={projectEpochCoordinator}
      />
      <GovernanceAuditDrawer isOpen={governanceOpen} onClose={() => setGovernanceOpen(false)} projectId={state.currentProjectId} />

      {/* Right-panel Capabilities & Synthetic Demo Drawer */}
      <CapabilitiesDrawer
        isOpen={state.capabilitiesDrawerOpen}
        onClose={() => setCapabilitiesDrawerOpen(false)}
        harnessStatus={harnessStatus}
        statusLoading={harnessStatusLoading}
        statusError={harnessStatusError}
        onRefreshStatus={() => fetchHarnessStatus(state.currentProjectId)}
        onSeedSyntheticDemo={seedSyntheticDemoProject}
        activeProject={activeProject}
      />

      {/* Right-panel Conversation History Drawer */}
      {state.historyDrawerOpen && (
        <div
          aria-label="历史会话抽屉"
          className="absolute inset-x-0 top-[52px] bottom-0 z-30 bg-background/98 backdrop-blur-sm flex flex-col border-b border-border animate-fade-in"
        >
          <div className="px-4 py-3 border-b border-border flex items-center justify-between bg-surface/50">
            <div className="flex items-center gap-2">
              <History size={15} className="text-primary" />
              <span className="text-xs font-semibold text-foreground">
                当前课题历史会话 ({state.conversations.length})
              </span>
            </div>
            <button
              type="button"
              onClick={() => setHistoryDrawerOpen(false)}
              className="p-1 text-muted hover:text-foreground rounded transition-colors"
              aria-label="Close history drawer"
            >
              <X size={15} />
            </button>
          </div>

          {historyError && (
            <div className="mx-3 mt-2 p-2.5 rounded-md bg-red-50 border border-red-200 text-red-700 text-xs flex items-start gap-2">
              <AlertCircle size={14} className="shrink-0 mt-0.5" />
              <span className="flex-1 break-words">{historyError}</span>
            </div>
          )}

          <div className="flex-1 overflow-y-auto p-3 space-y-2">
            {state.conversationsLoading ? (
              <div className="py-8 text-center text-xs text-muted">加载历史会话中...</div>
            ) : state.conversations.length === 0 ? (
              <div className="py-12 text-center space-y-2">
                <MessageSquare size={24} className="mx-auto text-muted/60" />
                <p className="text-xs text-muted">当前课题暂无已保存的历史分析对话</p>
              </div>
            ) : (
              state.conversations.map((conv) => {
                const isActive = conv.id === state.currentConversationId;
                const isConfirmingDelete = confirmDeleteConvId === conv.id;
                const roundsCount = Math.max(1, Math.ceil((conv.message_count || 0) / 2));

                return (
                  <div
                    key={conv.id}
                    className={`rounded-lg border p-2.5 transition-colors ${
                      isActive
                        ? 'border-primary bg-primary/5'
                        : 'border-border bg-surface/40 hover:bg-surface'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <button
                        type="button"
                        onClick={() => void handleRestoreConversation(conv.id)}
                        disabled={busyConvId === conv.id}
                        className="flex-1 text-left min-w-0"
                      >
                        <div className="flex items-center gap-1.5">
                          <span className="text-xs font-medium text-foreground truncate">
                            {conv.title || '未命名分析会话'}
                          </span>
                          {isActive && (
                            <span className="shrink-0 text-[10px] px-1.5 py-0.5 rounded bg-primary/15 text-primary font-medium">
                              当前
                            </span>
                          )}
                        </div>
                        <div className="mt-1 flex items-center gap-2 text-[11px] text-muted">
                          <span>
                            {roundsCount} 轮 ({conv.message_count} 条消息)
                          </span>
                          <span>·</span>
                          <span>{formatUpdatedTime(conv.updated_at)}</span>
                        </div>
                      </button>

                      {!isConfirmingDelete && (
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setConfirmDeleteConvId(conv.id);
                          }}
                          className="p-1 text-muted hover:text-red-600 hover:bg-red-50 rounded transition-colors shrink-0"
                          title="删除此会话"
                          aria-label={`Delete conversation ${conv.title || conv.id}`}
                        >
                          <Trash2 size={13} />
                        </button>
                      )}
                    </div>

                    {isConfirmingDelete && (
                      <div className="mt-2 pt-2 border-t border-border flex items-center justify-between text-xs">
                        <span className="text-red-700 font-medium">确认删除该历史会话？</span>
                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              void handleCancelDeleteConversation(conv.id);
                            }}
                            disabled={busyConvId === conv.id}
                            className="px-2 py-0.5 rounded border border-border bg-white text-foreground hover:bg-surface"
                          >
                            取消
                          </button>
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              void handleConfirmDeleteConversation(conv.id);
                            }}
                            disabled={busyConvId === conv.id}
                            className="px-2 py-0.5 rounded bg-red-600 text-white hover:bg-red-700 disabled:opacity-50"
                          >
                            {busyConvId === conv.id ? '删除中...' : '确认删除'}
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </div>
      )}

      {/* Messages area */}
      <MessageList onOpenSettings={() => setSettingsOpen(true)} />

      {/* Input area */}
      <ChatInput onOpenSettings={() => setSettingsOpen(true)} />

      {/* Settings modal */}
      <LLMSettingsModal
        isOpen={settingsOpen}
        onClose={() => setSettingsOpen(false)}
      />
    </aside>
  );
}
