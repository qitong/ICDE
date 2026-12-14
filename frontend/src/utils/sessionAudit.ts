import type {
  ApprovalItem,
  ChatMessage,
  ConversationWithMessages,
  Message,
  MessageRetryPayload,
  PersistedApprovalSummary,
  PersistedToolEventSummary,
  SessionAuditAggregate,
  SessionAuditExportDownload,
  SessionAuditResponse,
  ToolCallItem,
  ToolCallStatus,
} from '../types';

export function mapPersistedToolStatus(
  rawStatus: PersistedToolEventSummary['status']
): ToolCallStatus {
  if (rawStatus === 'completed') return 'completed';
  if (rawStatus === 'failed') return 'error';
  return 'started';
}

export function parsePersistedToolOutput(rawOutput?: string | null): unknown {
  if (rawOutput === null || rawOutput === undefined || rawOutput === '') {
    return undefined;
  }
  const trimmed = rawOutput.trim();
  if (
    (trimmed.startsWith('{') && trimmed.endsWith('}')) ||
    (trimmed.startsWith('[') && trimmed.endsWith(']'))
  ) {
    try {
      return JSON.parse(trimmed) as unknown;
    } catch {
      return rawOutput;
    }
  }
  return rawOutput;
}

export function mapPersistedToolEventToToolCallItem(
  ev: PersistedToolEventSummary
): ToolCallItem {
  const mappedStatus = mapPersistedToolStatus(ev.status);
  return {
    call_id: ev.call_id,
    tool_name: ev.tool_name,
    status: mappedStatus,
    summary: ev.summary || `${ev.tool_name} (${mappedStatus})`,
    arguments: ev.arguments ?? undefined,
    output: parsePersistedToolOutput(ev.output_summary),
    duration_ms: typeof ev.duration_ms === 'number' ? ev.duration_ms : undefined,
    sequence_no: ev.sequence_no,
    artifact_id: ev.artifact_id ?? null,
    artifact_type: ev.artifact_type ?? null,
    truncated: Boolean(ev.truncated),
    original_bytes: ev.original_bytes,
  };
}

export function mapPersistedApprovalToApprovalItem(
  appr: PersistedApprovalSummary
): ApprovalItem {
  const options =
    Array.isArray(appr.options) && appr.options.length > 0
      ? [...appr.options]
      : ['Approve', 'Reject'];
  const status =
    appr.status === 'approved' || appr.status === 'rejected' ? appr.status : 'pending';
  return {
    approval_id: appr.approval_id,
    action: appr.action || 'clinical_confirmation',
    title: appr.title || 'Confirmation Required',
    summary: appr.summary || '',
    options,
    status,
    selected_option: appr.selected_option ?? undefined,
    comment: appr.comment ?? undefined,
    sequence_no: appr.sequence_no,
    truncated: Boolean(appr.truncated),
    original_bytes: appr.original_bytes,
    created_at: appr.created_at,
    resolved_at: appr.resolved_at ?? null,
  };
}

export function mapChatMessagesWithPersistedEvents(
  apiMessages: ChatMessage[],
  sessionFallback?: {
    tool_events?: PersistedToolEventSummary[];
    approvals?: PersistedApprovalSummary[];
  }
): Message[] {
  let hasAnyMessageLevelEvents = false;

  const mapped: Message[] = apiMessages.map((msg, idx) => {
    const isError = msg.status === 'error';
    const executionMode =
      msg.execution_mode === 'opencode_harness' ||
      msg.execution_mode === 'direct_llm_fallback'
        ? msg.execution_mode
        : undefined;
    const degradedReason =
      executionMode === 'direct_llm_fallback'
        ? (msg.degraded_reason ?? null)
        : executionMode === 'opencode_harness'
          ? null
          : undefined;

    let retryPayload: MessageRetryPayload | undefined;
    if (isError && msg.role === 'assistant' && idx > 0) {
      const prev = apiMessages[idx - 1];
      if (prev && prev.role === 'user' && prev.content) {
        retryPayload = {
          content: prev.content,
          mentions: prev.mentions ? [...prev.mentions] : [],
        };
      }
    }

    const sortedToolEvents = msg.tool_events
      ? [...msg.tool_events].sort((a, b) => a.sequence_no - b.sequence_no)
      : [];
    const sortedApprovals = msg.approvals
      ? [...msg.approvals].sort((a, b) => a.sequence_no - b.sequence_no)
      : [];

    if (sortedToolEvents.length > 0 || sortedApprovals.length > 0) {
      hasAnyMessageLevelEvents = true;
    }

    const toolCalls =
      sortedToolEvents.length > 0
        ? sortedToolEvents.map(mapPersistedToolEventToToolCallItem)
        : undefined;
    const approvals =
      sortedApprovals.length > 0
        ? sortedApprovals.map(mapPersistedApprovalToApprovalItem)
        : undefined;

    return {
      id: msg.id,
      role: msg.role,
      content: msg.content,
      timestamp: new Date(msg.created_at),
      status: isError ? 'error' : 'complete',
      toolCalls,
      approvals,
      turnAudit: msg.turn_audit ?? undefined,
      executionMode,
      degradedReason,
      errorCode: msg.error_code || undefined,
      errorDetail: isError ? msg.error_message || msg.content : undefined,
      retryPayload,
    };
  });

  // Fallback: if session-level events exist while no assistant message had attached arrays,
  // bind them in `sequence_no` order to the latest assistant message so zero events are lost.
  if (!hasAnyMessageLevelEvents && sessionFallback) {
    const fallbackTools = sessionFallback.tool_events
      ? [...sessionFallback.tool_events].sort((a, b) => a.sequence_no - b.sequence_no)
      : [];
    const fallbackApprovals = sessionFallback.approvals
      ? [...sessionFallback.approvals].sort((a, b) => a.sequence_no - b.sequence_no)
      : [];

    if (fallbackTools.length > 0 || fallbackApprovals.length > 0) {
      for (let i = mapped.length - 1; i >= 0; i -= 1) {
        if (mapped[i].role === 'assistant') {
          mapped[i] = {
            ...mapped[i],
            toolCalls:
              fallbackTools.length > 0
                ? fallbackTools.map(mapPersistedToolEventToToolCallItem)
                : mapped[i].toolCalls,
            approvals:
              fallbackApprovals.length > 0
                ? fallbackApprovals.map(mapPersistedApprovalToApprovalItem)
                : mapped[i].approvals,
          };
          break;
        }
      }
    }
  }

  return mapped;
}

export function rehydrateConversationDetail(detail: ConversationWithMessages): Message[] {
  return mapChatMessagesWithPersistedEvents(detail.messages, {
    tool_events: detail.tool_events,
    approvals: detail.approvals,
  });
}

function isAbortLikeError(error: unknown): boolean {
  if (!error) return false;
  if (typeof DOMException !== 'undefined' && error instanceof DOMException) {
    return error.name === 'AbortError';
  }
  if (error instanceof Error) {
    return error.name === 'AbortError' || error.message === 'The operation was aborted.';
  }
  return false;
}

export interface EpochSnapshotLike {
  readonly currentEpoch: number;
  readonly currentProjectId: string | null;
}

/**
 * Monotonic request generation + `(projectEpoch, projectId, conversationId)` guard
 * for `SessionAuditDrawer` (`GET /api/chat/conversations/{id}/audit` and `/audit/export`).
 *
 * Guarantees that switching Project A -> Project B or Conversation A -> Conversation B
 * aborts and discards late responses from stale sessions.
 */
export class SessionAuditRequestTracker {
  private seq = 0;
  private activeController: AbortController | null = null;
  private lastKey: string | undefined = undefined;

  abortActive(): void {
    this.seq += 1;
    if (this.activeController) {
      this.activeController.abort();
      this.activeController = null;
    }
  }

  async fetchLatest(params: {
    projectId: string | null;
    conversationId: string | null;
    getActiveProjectId: () => string | null;
    getActiveConversationId: () => string | null;
    coordinator?: EpochSnapshotLike;
    fetchAudit: (
      conversationId: string,
      projectId: string,
      signal: AbortSignal
    ) => Promise<SessionAuditResponse>;
    onLoading: (loading: boolean) => void;
    onResolved: (audit: SessionAuditResponse) => void;
    onReset?: () => void;
    onError?: (errorMessage: string | null) => void;
  }): Promise<void> {
    const {
      projectId,
      conversationId,
      getActiveProjectId,
      getActiveConversationId,
      coordinator,
      fetchAudit,
      onLoading,
      onResolved,
      onReset,
      onError,
    } = params;

    if (this.activeController) {
      this.activeController.abort();
      this.activeController = null;
    }

    this.seq += 1;
    const capturedSeq = this.seq;
    const capturedEpoch = coordinator?.currentEpoch;
    const currentKey = `${projectId ?? ''}::${conversationId ?? ''}`;
    const targetChanged = this.lastKey !== undefined && this.lastKey !== currentKey;
    this.lastKey = currentKey;

    if (!projectId || !conversationId) {
      onReset?.();
      onError?.(null);
      onLoading(false);
      return;
    }

    const controller = new AbortController();
    this.activeController = controller;

    const isLatest = () =>
      !controller.signal.aborted &&
      this.seq === capturedSeq &&
      getActiveProjectId() === projectId &&
      getActiveConversationId() === conversationId &&
      (coordinator === undefined ||
        (coordinator.currentEpoch === capturedEpoch &&
          coordinator.currentProjectId === projectId));

    if (targetChanged) {
      onReset?.();
    }
    onError?.(null);
    onLoading(true);

    try {
      const response = await fetchAudit(conversationId, projectId, controller.signal);
      if (!isLatest()) {
        return;
      }
      if (
        response.project_id !== projectId ||
        response.conversation_id !== conversationId
      ) {
        return;
      }
      onError?.(null);
      onResolved(response);
    } catch (error) {
      if (!isLatest() || isAbortLikeError(error)) {
        return;
      }
      onReset?.();
      const message =
        error instanceof Error && error.message.trim()
          ? error.message.trim()
          : '加载会话可观测审计日志失败，请稍后重试';
      onError?.(message);
    } finally {
      if (this.activeController === controller) {
        this.activeController = null;
      }
      if (
        this.seq === capturedSeq &&
        getActiveProjectId() === projectId &&
        getActiveConversationId() === conversationId
      ) {
        onLoading(false);
      }
    }
  }
}

export function formatAuditCount(value: number): string {
  const safe = Number.isFinite(value) ? Math.max(0, Math.trunc(value)) : 0;
  return new Intl.NumberFormat('en-US').format(safe);
}

export function formatLatencyMs(ms: number | null | undefined): string {
  if (typeof ms !== 'number' || !Number.isFinite(ms) || ms < 0) {
    return '0 ms';
  }
  return `${formatAuditCount(Math.round(ms))} ms`;
}

export function formatAuditSummaryMetrics(summary: SessionAuditAggregate): {
  turnsLabel: string;
  promptTokensLabel: string;
  completionTokensLabel: string;
  totalTokensLabel: string;
  averageLatencyLabel: string;
  totalLatencyLabel: string;
  truncatedCountLabel: string;
} {
  return {
    turnsLabel: formatAuditCount(summary.total_turns),
    promptTokensLabel: formatAuditCount(summary.total_prompt_tokens),
    completionTokensLabel: formatAuditCount(summary.total_completion_tokens),
    totalTokensLabel: formatAuditCount(summary.total_tokens),
    averageLatencyLabel: formatLatencyMs(summary.average_latency_ms),
    totalLatencyLabel: formatLatencyMs(summary.total_latency_ms),
    truncatedCountLabel: formatAuditCount(summary.truncated_event_count),
  };
}

export function buildSanitizedAuditFilename(conversationId: string): string {
  const safe = (conversationId || '').trim().replace(/[^A-Za-z0-9._-]/g, '_') || 'session';
  return `session-audit-${safe}.json`;
}

export function triggerSanitizedAuditDownload(download: SessionAuditExportDownload): void {
  if (typeof document === 'undefined' || typeof Blob === 'undefined') {
    return;
  }
  const blob = new Blob([download.content], {
    type: download.contentType || 'application/json; charset=utf-8',
  });
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = objectUrl;
  anchor.download = download.filename || 'session-audit.json';
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(objectUrl);
}

export function readPersistedProjectConversationMap(
  rawJson: string | null
): Record<string, string> {
  if (!rawJson) return {};
  try {
    const parsed = JSON.parse(rawJson) as unknown;
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return {};
    }
    const out: Record<string, string> = {};
    for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) {
      if (typeof k === 'string' && k.trim() && typeof v === 'string' && v.trim()) {
        out[k.trim()] = v.trim();
      }
    }
    return out;
  } catch {
    return {};
  }
}
