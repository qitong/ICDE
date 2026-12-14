import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Download,
  FileJson,
  Loader2,
  RefreshCw,
  ShieldCheck,
  Wrench,
  X,
} from 'lucide-react';
import { api } from '../../services/api';
import type {
  ChatTurnAuditRecord,
  ChatTurnEventRecord,
  SessionAuditExportDownload,
  SessionAuditResponse,
} from '../../types';
import {
  type EpochSnapshotLike,
  formatAuditSummaryMetrics,
  formatLatencyMs,
  formatAuditCount,
  SessionAuditRequestTracker,
  triggerSanitizedAuditDownload,
} from '../../utils/sessionAudit';
import { isAbortError } from '../../utils/workspaceState';

export interface SessionAuditDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  projectId: string | null;
  conversationId: string | null;
  coordinator?: EpochSnapshotLike;
  fetchAudit?: (
    conversationId: string,
    projectId: string,
    signal: AbortSignal
  ) => Promise<SessionAuditResponse>;
  exportAudit?: (
    conversationId: string,
    projectId: string,
    signal?: AbortSignal
  ) => Promise<SessionAuditExportDownload>;
  onDownloadReady?: (download: SessionAuditExportDownload) => void;
}

const defaultFetchAudit = (
  conversationId: string,
  projectId: string,
  signal: AbortSignal
) => api.getConversationAudit(conversationId, projectId, signal);

const defaultExportAudit = (
  conversationId: string,
  projectId: string,
  signal?: AbortSignal
) => api.exportConversationAudit(conversationId, projectId, signal);

function renderEventBadge(ev: ChatTurnEventRecord) {
  if (ev.event_type === 'approval') {
    const tone =
      ev.status === 'approved'
        ? 'bg-emerald-50 text-emerald-800 border-emerald-200'
        : ev.status === 'rejected'
          ? 'bg-red-50 text-red-800 border-red-200'
          : 'bg-amber-50 text-amber-800 border-amber-200';
    const label =
      ev.status === 'approved'
        ? '已批准 Approved'
        : ev.status === 'rejected'
          ? '已拒绝 Rejected'
          : '待审批 Pending';
    return (
      <span
        data-testid={`audit-event-status-${ev.sequence_no}`}
        className={`text-[10px] px-1.5 py-0.5 rounded border font-medium ${tone}`}
      >
        {label}
      </span>
    );
  }

  if (ev.status === 'failed') {
    return (
      <span
        data-testid={`audit-event-status-${ev.sequence_no}`}
        className="text-[10px] px-1.5 py-0.5 rounded border bg-red-50 text-red-800 border-red-200 font-medium"
      >
        Failed
      </span>
    );
  }

  if (ev.status === 'running') {
    return (
      <span
        data-testid={`audit-event-status-${ev.sequence_no}`}
        className="text-[10px] px-1.5 py-0.5 rounded border bg-blue-50 text-blue-800 border-blue-200 font-medium"
      >
        Running
      </span>
    );
  }

  return (
    <span
      data-testid={`audit-event-status-${ev.sequence_no}`}
      className="text-[10px] px-1.5 py-0.5 rounded border bg-emerald-50 text-emerald-800 border-emerald-200 font-medium"
    >
      Completed
    </span>
  );
}

export function SessionAuditDrawer({
  isOpen,
  onClose,
  projectId,
  conversationId,
  coordinator,
  fetchAudit = defaultFetchAudit,
  exportAudit = defaultExportAudit,
  onDownloadReady = triggerSanitizedAuditDownload,
}: SessionAuditDrawerProps) {
  const [auditEntry, setAuditEntry] = useState<{
    projectId: string | null;
    conversationId: string | null;
    data: SessionAuditResponse | null;
    error: string | null;
  }>({
    projectId: null,
    conversationId: null,
    data: null,
    error: null,
  });
  const [loading, setLoading] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [lastExportFilename, setLastExportFilename] = useState<string | null>(null);

  const trackerRef = useRef(new SessionAuditRequestTracker());
  const exportControllerRef = useRef<AbortController | null>(null);
  const activeProjectIdRef = useRef<string | null>(projectId);
  const activeConversationIdRef = useRef<string | null>(conversationId);

  activeProjectIdRef.current = projectId;
  activeConversationIdRef.current = conversationId;

  const loadAudit = useCallback(
    (targetProjectId: string | null, targetConversationId: string | null) => {
      setExportError(null);
      setLastExportFilename(null);
      void trackerRef.current.fetchLatest({
        projectId: targetProjectId,
        conversationId: targetConversationId,
        getActiveProjectId: () => activeProjectIdRef.current,
        getActiveConversationId: () => activeConversationIdRef.current,
        coordinator,
        fetchAudit,
        onLoading: setLoading,
        onReset: () =>
          setAuditEntry({
            projectId: targetProjectId,
            conversationId: targetConversationId,
            data: null,
            error: null,
          }),
        onResolved: (data) =>
          setAuditEntry({
            projectId: targetProjectId,
            conversationId: targetConversationId,
            data,
            error: null,
          }),
        onError: (errorMessage) =>
          setAuditEntry((prev) => ({
            projectId: targetProjectId,
            conversationId: targetConversationId,
            data:
              errorMessage
                ? null
                : prev.projectId === targetProjectId &&
                    prev.conversationId === targetConversationId
                  ? prev.data
                  : null,
            error: errorMessage,
          })),
      });
    },
    [coordinator, fetchAudit]
  );

  useEffect(() => {
    const tracker = trackerRef.current;
    if (!isOpen) {
      tracker.abortActive();
      if (exportControllerRef.current) {
        exportControllerRef.current.abort();
        exportControllerRef.current = null;
      }
      return;
    }
    loadAudit(projectId, conversationId);
    return () => {
      tracker.abortActive();
      if (exportControllerRef.current) {
        exportControllerRef.current.abort();
        exportControllerRef.current = null;
      }
    };
  }, [isOpen, projectId, conversationId, loadAudit]);

  if (!isOpen) {
    return null;
  }

  const matchesActiveScope =
    Boolean(projectId) &&
    Boolean(conversationId) &&
    auditEntry.projectId === projectId &&
    auditEntry.conversationId === conversationId;

  const visibleAudit = matchesActiveScope ? auditEntry.data : null;
  const visibleError = matchesActiveScope ? auditEntry.error : null;

  const metrics = visibleAudit
    ? formatAuditSummaryMetrics(visibleAudit.summary)
    : null;

  const handleExportSanitizedJson = async () => {
    if (!projectId || !conversationId || exporting) {
      return;
    }
    if (exportControllerRef.current) {
      exportControllerRef.current.abort();
    }
    const controller = new AbortController();
    exportControllerRef.current = controller;
    const capturedProjectId = projectId;
    const capturedConversationId = conversationId;
    const capturedEpoch = coordinator?.currentEpoch;

    setExporting(true);
    setExportError(null);
    setLastExportFilename(null);

    try {
      const download = await exportAudit(
        capturedConversationId,
        capturedProjectId,
        controller.signal
      );
      const stillCurrent =
        !controller.signal.aborted &&
        activeProjectIdRef.current === capturedProjectId &&
        activeConversationIdRef.current === capturedConversationId &&
        (coordinator === undefined ||
          (coordinator.currentEpoch === capturedEpoch &&
            coordinator.currentProjectId === capturedProjectId));

      if (!stillCurrent) {
        return;
      }
      onDownloadReady(download);
      setLastExportFilename(download.filename);
    } catch (err) {
      if (
        isAbortError(err) ||
        controller.signal.aborted ||
        activeProjectIdRef.current !== capturedProjectId ||
        activeConversationIdRef.current !== capturedConversationId
      ) {
        return;
      }
      setExportError(
        err instanceof Error && err.message.trim()
          ? err.message.trim()
          : '导出脱敏 JSON 审计文件失败'
      );
    } finally {
      if (exportControllerRef.current === controller) {
        exportControllerRef.current = null;
      }
      if (
        activeProjectIdRef.current === capturedProjectId &&
        activeConversationIdRef.current === capturedConversationId
      ) {
        setExporting(false);
      }
    }
  };

  return (
    <div
      aria-label="会话可观测审计日志抽屉"
      data-testid="session-audit-drawer"
      className="absolute inset-x-0 top-[52px] bottom-0 z-30 bg-background/98 backdrop-blur-sm flex flex-col border-b border-border animate-fade-in"
    >
      {/* Header */}
      <div className="px-4 py-3 border-b border-border flex items-center justify-between bg-surface/50">
        <div className="flex items-center gap-2 min-w-0">
          <Activity size={15} className="text-primary shrink-0" />
          <span className="text-xs font-semibold text-foreground truncate">
            审计日志 (Session Audit Log)
          </span>
        </div>
        <div className="flex items-center gap-1 shrink-0">
          <button
            type="button"
            onClick={() => loadAudit(projectId, conversationId)}
            disabled={loading || !projectId || !conversationId}
            className="p-1 text-muted hover:text-foreground rounded transition-colors disabled:opacity-50"
            title="刷新会话审计日志"
            aria-label="Refresh session audit log"
          >
            <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
          </button>
          <button
            type="button"
            onClick={onClose}
            className="p-1 text-muted hover:text-foreground rounded transition-colors"
            aria-label="Close session audit drawer"
          >
            <X size={15} />
          </button>
        </div>
      </div>

      {/* Body */}
      <div className="flex-1 overflow-y-auto p-3.5 space-y-3.5">
        {!projectId || !conversationId ? (
          <div className="py-10 text-center text-xs text-muted">
            请先发起或选择一个会话后再查看本地可观测审计日志
          </div>
        ) : visibleError ? (
          <div
            role="alert"
            data-testid="session-audit-error"
            className="rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-900 space-y-2"
          >
            <div className="flex items-start gap-2">
              <AlertCircle size={14} className="text-red-600 shrink-0 mt-0.5" />
              <span className="break-words">{visibleError}</span>
            </div>
            <button
              type="button"
              onClick={() => loadAudit(projectId, conversationId)}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-red-300 bg-white text-[11px] font-medium text-red-800 hover:bg-red-100"
            >
              <RefreshCw size={11} />
              <span>重试</span>
            </button>
          </div>
        ) : loading && !visibleAudit ? (
          <div className="py-10 flex items-center justify-center gap-2 text-xs text-muted">
            <Loader2 size={15} className="animate-spin text-primary" />
            <span>正在加载会话 Token 与延迟审计记录...</span>
          </div>
        ) : visibleAudit && metrics ? (
          <>
            {/* Top Aggregate Metrics Grid */}
            <section
              data-testid="session-audit-summary-cards"
              className="grid grid-cols-2 gap-2"
            >
              <div className="rounded-lg border border-border bg-surface/50 p-2.5 space-y-0.5">
                <div className="text-[10px] text-muted">总轮次 (Turns)</div>
                <div
                  data-testid="audit-metric-total-turns"
                  className="text-sm font-semibold text-foreground"
                >
                  {metrics.turnsLabel}
                </div>
                <div className="text-[10px] text-muted">
                  工具 {formatAuditCount(visibleAudit.summary.tool_call_count)} · 审批{' '}
                  {formatAuditCount(visibleAudit.summary.approval_count)}
                </div>
              </div>

              <div className="rounded-lg border border-border bg-surface/50 p-2.5 space-y-0.5">
                <div className="text-[10px] text-muted">Total Tokens</div>
                <div
                  data-testid="audit-metric-total-tokens"
                  className="text-sm font-semibold text-foreground font-mono"
                >
                  {metrics.totalTokensLabel}
                </div>
                <div className="text-[10px] text-muted font-mono">
                  P {metrics.promptTokensLabel} / C {metrics.completionTokensLabel}
                </div>
              </div>

              <div className="rounded-lg border border-border bg-surface/50 p-2.5 space-y-0.5">
                <div className="text-[10px] text-muted">端到端延迟 (Avg / Total)</div>
                <div
                  data-testid="audit-metric-latency"
                  className="text-xs font-semibold text-foreground font-mono"
                >
                  {metrics.averageLatencyLabel}
                </div>
                <div className="text-[10px] text-muted font-mono">
                  累计 {metrics.totalLatencyLabel}
                </div>
              </div>

              <div className="rounded-lg border border-border bg-surface/50 p-2.5 space-y-0.5">
                <div className="text-[10px] text-muted">&gt;100KB 截断保护</div>
                <div
                  data-testid="audit-metric-truncated-count"
                  className={`text-sm font-semibold font-mono ${
                    visibleAudit.summary.truncated_event_count > 0
                      ? 'text-amber-700'
                      : 'text-foreground'
                  }`}
                >
                  {metrics.truncatedCountLabel}
                </div>
                <div className="text-[10px] text-muted">双层密钥 [REDACTED] 防护</div>
              </div>
            </section>

            {/* Export Sanitized JSON Bar */}
            <section className="rounded-lg border border-border bg-surface/40 p-2.5 space-y-2">
              <div className="flex items-center justify-between gap-2 text-[11px]">
                <span className="inline-flex items-center gap-1 text-muted">
                  <ShieldCheck size={13} className="text-emerald-600 shrink-0" />
                  <span>仅本地 SQLite 审计 · 零外部遥测上报</span>
                </span>
                <FileJson size={13} className="text-muted shrink-0" />
              </div>

              {exportError && (
                <div
                  role="alert"
                  className="text-[11px] text-red-700 bg-red-50 border border-red-200 rounded px-2 py-1"
                >
                  {exportError}
                </div>
              )}

              {lastExportFilename && (
                <div
                  role="status"
                  data-testid="audit-export-success"
                  className="text-[11px] text-emerald-800 bg-emerald-50 border border-emerald-200 rounded px-2 py-1 flex items-center gap-1.5"
                >
                  <CheckCircle2 size={12} className="text-emerald-600 shrink-0" />
                  <span className="truncate">已导出：{lastExportFilename}</span>
                </div>
              )}

              <button
                type="button"
                data-testid="export-sanitized-audit-btn"
                onClick={() => void handleExportSanitizedJson()}
                disabled={exporting}
                className="w-full h-8 px-3 rounded-md bg-primary text-white text-xs font-medium hover:bg-primary-hover disabled:opacity-60 flex items-center justify-center gap-1.5 transition-colors"
              >
                {exporting ? (
                  <>
                    <Loader2 size={13} className="animate-spin" />
                    <span>正在导出脱敏 JSON...</span>
                  </>
                ) : (
                  <>
                    <Download size={13} />
                    <span>导出脱敏 JSON (Export Sanitized JSON)</span>
                  </>
                )}
              </button>
            </section>

            {/* Per-Turn Timeline */}
            <section className="space-y-2" data-testid="session-audit-turn-timeline">
              <div className="text-xs font-semibold text-foreground">
                逐轮执行时间线 ({visibleAudit.turns.length})
              </div>

              {visibleAudit.turns.length === 0 ? (
                <div className="py-6 text-center text-xs text-muted border border-dashed border-border rounded-lg">
                  当前会话暂无已记录的轮次审计明细
                </div>
              ) : (
                visibleAudit.turns.map((turn: ChatTurnAuditRecord) => {
                  const hasTurnTruncation =
                    turn.payload_truncated || turn.events.some((e) => e.truncated);
                  return (
                    <div
                      key={turn.id}
                      data-testid={`audit-turn-card-${turn.turn_index}`}
                      className="rounded-lg border border-border bg-background p-3 space-y-2 text-xs"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-1.5 min-w-0">
                          <span className="px-1.5 py-0.5 rounded bg-primary/10 text-primary font-semibold text-[10px] shrink-0">
                            Turn #{turn.turn_index}
                          </span>
                          <code className="text-[11px] font-mono font-medium text-foreground truncate">
                            {turn.model_name}
                          </code>
                        </div>
                        <span className="inline-flex items-center gap-1 text-[11px] font-mono text-muted shrink-0">
                          <Clock size={11} />
                          <span>{formatLatencyMs(turn.turn_latency_ms)}</span>
                        </span>
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                        <span className="font-mono text-muted">
                          Tokens: {formatAuditCount(turn.prompt_tokens)} +{' '}
                          {formatAuditCount(turn.completion_tokens)} ={' '}
                          <strong className="text-foreground">
                            {formatAuditCount(turn.total_tokens)}
                          </strong>
                        </span>
                        <span
                          data-testid={`audit-turn-token-source-${turn.turn_index}`}
                          className={`text-[10px] px-1.5 py-0.5 rounded border font-mono ${
                            turn.token_source === 'provider'
                              ? 'bg-emerald-50 text-emerald-800 border-emerald-200'
                              : 'bg-slate-100 text-slate-700 border-slate-200'
                          }`}
                        >
                          {turn.token_source}
                        </span>
                        {hasTurnTruncation && (
                          <span
                            data-testid="audit-truncated-badge"
                            className="inline-flex items-center gap-0.5 text-[10px] px-1.5 py-0.5 rounded bg-amber-50 border border-amber-300 text-amber-900 font-medium"
                          >
                            <AlertTriangle size={10} className="text-amber-600" />
                            <span>Truncated (&gt;100KB)</span>
                          </span>
                        )}
                      </div>

                      {turn.events.length > 0 && (
                        <div className="pt-1.5 border-t border-border space-y-1.5">
                          {turn.events.map((ev: ChatTurnEventRecord) => (
                            <div
                              key={ev.id}
                              data-testid={`audit-event-row-${ev.sequence_no}`}
                              className="rounded border border-border/80 bg-surface/40 px-2 py-1.5 flex items-center justify-between gap-2 text-[11px]"
                            >
                              <div className="flex items-center gap-1.5 min-w-0">
                                <Wrench size={11} className="text-muted shrink-0" />
                                <code className="font-mono text-foreground truncate">
                                  {ev.tool_name}
                                </code>
                                {typeof ev.duration_ms === 'number' && (
                                  <span className="text-[10px] font-mono text-muted shrink-0">
                                    {ev.duration_ms}ms
                                  </span>
                                )}
                                {ev.truncated && (
                                  <span
                                    data-testid={`audit-event-truncated-${ev.sequence_no}`}
                                    className="text-[10px] px-1 py-0.5 rounded bg-amber-100 text-amber-900 font-medium shrink-0"
                                  >
                                    Truncated (&gt;100KB)
                                  </span>
                                )}
                              </div>
                              <div className="shrink-0">{renderEventBadge(ev)}</div>
                            </div>
                          ))}
                        </div>
                      )}

                      {turn.error_code && (
                        <div className="rounded border border-red-200 bg-red-50 px-2 py-1.5 text-[11px] text-red-900 space-y-0.5">
                          <div className="font-mono font-semibold text-[10px]">
                            {turn.error_code}
                          </div>
                          {turn.error_summary && (
                            <p className="text-[11px] text-red-800 line-clamp-2 break-all">
                              {turn.error_summary}
                            </p>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })
              )}
            </section>
          </>
        ) : null}
      </div>
    </div>
  );
}
