import {
  Bot,
  User,
  AlertCircle,
  AlertTriangle,
  RotateCcw,
  Settings,
} from 'lucide-react';
import type { Message, MessageRetryPayload } from '../../types';
import { ToolCallBadge } from './ToolCallBadge';
import { ApprovalCard } from './ApprovalCard';

interface MessageBubbleProps {
  message: Message;
  isProcessing?: boolean;
  onRetryMessage?: (payload: MessageRetryPayload) => void;
  onOpenSettings?: () => void;
}

export function MessageBubble({
  message,
  isProcessing = false,
  onRetryMessage,
  onOpenSettings,
}: MessageBubbleProps) {
  const isUser = message.role === 'user';
  const isSystem = message.role === 'system';

  const formatTime = (date: Date) => {
    return date.toLocaleTimeString('en-US', {
      hour: 'numeric',
      minute: '2-digit',
      hour12: true,
    });
  };

  if (isSystem) {
    return (
      <div className="flex gap-3 px-4 py-3 bg-surface/50 border-y border-border animate-fade-in">
        <div className="w-8 h-8 rounded-lg bg-primary/10 flex items-center justify-center shrink-0">
          <Bot size={18} className="text-primary" strokeWidth={1.5} />
        </div>
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 mb-1">
            <span className="text-sm font-medium text-foreground">ICDE Assistant</span>
            <span className="text-xs text-muted">{formatTime(message.timestamp)}</span>
          </div>
          <p className="text-sm text-muted leading-relaxed">{message.content}</p>
        </div>
      </div>
    );
  }

  if (isUser) {
    return (
      <div className="flex gap-3 px-4 py-3 animate-slide-in">
        <div className="flex-1 min-w-0 flex flex-col items-end">
          <div className="flex items-center gap-2 mb-1">
            <span className="text-xs text-muted">{formatTime(message.timestamp)}</span>
            <span className="text-sm font-medium text-foreground">You</span>
          </div>
          <div className="bg-primary text-white text-sm px-4 py-2.5 rounded-2xl rounded-tr-md max-w-[85%]">
            <p className="leading-relaxed">{message.content}</p>
          </div>
        </div>
        <div className="w-8 h-8 rounded-lg bg-border flex items-center justify-center shrink-0">
          <User size={18} className="text-muted" strokeWidth={1.5} />
        </div>
      </div>
    );
  }

  const hasToolCalls = Boolean(message.toolCalls && message.toolCalls.length > 0);
  const hasApprovals = Boolean(message.approvals && message.approvals.length > 0);
  const isDegradedFallback = message.executionMode === 'direct_llm_fallback';
  const isError = message.status === 'error';

  // Assistant message
  return (
    <div className="flex gap-3 px-4 py-3 animate-slide-in">
      <div className="w-8 h-8 rounded-lg bg-primary/10 flex items-center justify-center shrink-0">
        <Bot size={18} className="text-primary" strokeWidth={1.5} />
      </div>
      <div className="flex-1 min-w-0 space-y-2">
        <div className="flex items-center gap-2 mb-1">
          <span className="text-sm font-medium text-foreground">ICDE Assistant</span>
          <span className="text-xs text-muted">{formatTime(message.timestamp)}</span>
          {isError && <AlertCircle size={14} className="text-red-600" />}
        </div>

        {/* Fixed top yellow degraded-mode warning banner (direct_llm_fallback) */}
        {isDegradedFallback && (
          <div
            role="status"
            data-testid="degraded-mode-banner"
            className="max-w-[92%] rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-950 space-y-1"
          >
            <div className="flex items-center gap-1.5 font-semibold text-amber-900">
              <AlertTriangle size={14} className="text-amber-600 shrink-0" />
              <span>无工具纯文本降级模式（Direct LLM Fallback）</span>
            </div>
            <p className="text-[11px] text-amber-900 leading-relaxed">
              当前未连接 OpenCode 确定性工具底座，纯文本回答未经沙箱脚本执行，仅供参考，严禁直接作为临床统计结论。
            </p>
            {message.degradedReason && (
              <p className="text-[11px] text-amber-800/90 font-mono break-words">
                诊断原因：{message.degradedReason}
              </p>
            )}
          </div>
        )}

        {hasToolCalls && (
          <div className="space-y-1.5 max-w-[92%]">
            {message.toolCalls!.map((tc) => (
              <ToolCallBadge key={tc.call_id} toolCall={tc} />
            ))}
          </div>
        )}

        {hasApprovals && (
          <div className="space-y-2 max-w-[92%]">
            {message.approvals!.map((appr) => (
              <ApprovalCard key={appr.approval_id} approval={appr} />
            ))}
          </div>
        )}

        {isError ? (
          <div
            role="alert"
            data-testid="chat-error-recovery-card"
            className="max-w-[92%] rounded-2xl rounded-tl-md border border-red-200 bg-red-50/90 px-4 py-3 text-xs text-red-950 space-y-2.5"
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 font-semibold text-red-900">
                <AlertCircle size={14} className="text-red-600 shrink-0" />
                <span>对话请求失败（零伪造统计保护）</span>
              </div>
              {message.errorCode && (
                <code
                  data-testid="chat-error-code"
                  className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-red-100 border border-red-200 text-red-800"
                >
                  {message.errorCode}
                </code>
              )}
            </div>

            <p className="text-xs text-red-900 leading-relaxed whitespace-pre-wrap break-words">
              {message.errorDetail || message.content}
            </p>

            <p className="text-[11px] text-red-800/90 leading-snug">
              Zero-Mock 科研诚信保护：ICDE 在模型未配置或服务异常时绝不拼接或虚构任何临床统计数字。
            </p>

            {(onRetryMessage || onOpenSettings) && (
              <div className="pt-1 flex flex-wrap items-center gap-2">
                {message.retryPayload && onRetryMessage && (
                  <button
                    type="button"
                    data-testid="chat-error-retry-btn"
                    disabled={isProcessing}
                    onClick={() => onRetryMessage(message.retryPayload!)}
                    className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md bg-white border border-red-300 text-red-900 hover:bg-red-100 disabled:opacity-50 disabled:cursor-not-allowed font-medium transition-colors"
                  >
                    <RotateCcw size={12} />
                    <span>重试 (Retry)</span>
                  </button>
                )}
                {onOpenSettings && (
                  <button
                    type="button"
                    data-testid="chat-error-open-settings-btn"
                    onClick={onOpenSettings}
                    className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md bg-primary text-white hover:bg-primary-hover font-medium transition-colors"
                  >
                    <Settings size={12} />
                    <span>打开模型设置 (Open LLM Settings)</span>
                  </button>
                )}
              </div>
            )}
          </div>
        ) : (
          (message.content || (!hasToolCalls && !hasApprovals)) && (
            <div className="bg-surface text-foreground text-sm px-4 py-2.5 rounded-2xl rounded-tl-md max-w-[85%] border border-border">
              <p className="leading-relaxed whitespace-pre-wrap">{message.content}</p>
            </div>
          )
        )}
      </div>
    </div>
  );
}
