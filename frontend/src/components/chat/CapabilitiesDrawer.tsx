import { useLayoutEffect, useRef, useState } from 'react';
import {
  Sparkles,
  X,
  ShieldCheck,
  AlertTriangle,
  CheckCircle2,
  Database,
  Loader2,
  RefreshCw,
  Wrench,
  AlertCircle,
} from 'lucide-react';
import type { HarnessStatus, Project, SeedSyntheticDemoResponse } from '../../types';
import { isAbortError } from '../../utils/workspaceState';

export interface McpToolCatalogEntry {
  name: string;
  label: string;
  description: string;
}

export const ICDE_MCP_TOOL_CATALOG: readonly McpToolCatalogEntry[] = [
  {
    name: 'icde_list_datasets',
    label: '数据集清点 (List Datasets)',
    description: '列出当前课题下的 RAW / DERIVED 数据集、版本链、只读状态与行列规模。',
  },
  {
    name: 'icde_inspect_dataset',
    label: '临床变量字典审阅 (Inspect Codebook)',
    description: '读取字段中文标签、有效类型、缺失率与血缘摘要（个体样本值按 Q2 脱敏）。',
  },
  {
    name: 'icde_list_scripts',
    label: '脚本库检索 (List Scripts)',
    description: '检索当前课题内可复用的 Python / R 数据清洗与亚组统计转换脚本。',
  },
  {
    name: 'icde_save_script',
    label: '转换脚本沉淀 (Save Script)',
    description: '保存或更新可追溯清洗/派生脚本并自动触发工作区刷新。',
  },
  {
    name: 'icde_derive_dataset',
    label: '沙箱派生数据集 (Derive Dataset)',
    description: '在保护 RAW 0o444 源文件不可变的前提下执行脚本派生新表并记录血缘。',
  },
  {
    name: 'icde_request_approval',
    label: 'PI 临床确认检查点 (Request Approval)',
    description: '就纳排标准（如 FAS 人群）或统计口径发起研究者人工审批检查点。',
  },
] as const;

interface CapabilitiesDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  harnessStatus: HarnessStatus | null;
  statusLoading: boolean;
  statusError?: string | null;
  onRefreshStatus: () => void;
  onSeedSyntheticDemo: () => Promise<SeedSyntheticDemoResponse>;
  activeProject?: Project;
}

export function CapabilitiesDrawer({
  isOpen,
  onClose,
  harnessStatus,
  statusLoading,
  statusError = null,
  onRefreshStatus,
  onSeedSyntheticDemo,
  activeProject,
}: CapabilitiesDrawerProps) {
  const currentProjectId = activeProject?.id ?? null;
  const [trackedProjectId, setTrackedProjectId] = useState<string | null>(currentProjectId);
  const [seeding, setSeeding] = useState(false);
  const [seedResult, setSeedResult] = useState<SeedSyntheticDemoResponse | null>(null);
  const [seedError, setSeedError] = useState<string | null>(null);
  const seedRequestTrackerRef = useRef<{
    seq: number;
    projectSwitchEpoch: number;
    activeProjectId: string | null;
    observedProjectIds: Set<string | null>;
    mounted: boolean;
  }>({
    seq: 0,
    projectSwitchEpoch: 0,
    activeProjectId: currentProjectId,
    observedProjectIds: new Set([currentProjectId]),
    mounted: true,
  });

  if (trackedProjectId !== currentProjectId) {
    setTrackedProjectId(currentProjectId);
    setSeedError(null);
    if (seedResult !== null && seedResult.project.id !== currentProjectId) {
      setSeedResult(null);
    }
  }

  useLayoutEffect(() => {
    const tracker = seedRequestTrackerRef.current;
    tracker.mounted = true;
    return () => {
      tracker.mounted = false;
      tracker.seq += 1;
    };
  }, []);

  useLayoutEffect(() => {
    const tracker = seedRequestTrackerRef.current;
    if (tracker.activeProjectId !== currentProjectId) {
      tracker.activeProjectId = currentProjectId;
      tracker.projectSwitchEpoch += 1;
      tracker.observedProjectIds.add(currentProjectId);
    }
  }, [currentProjectId]);

  if (!isOpen) {
    return null;
  }

  const hasStatusError = Boolean(statusError);
  const toolsAvailable = Boolean(harnessStatus?.available);
  const registeredSet = new Set(
    harnessStatus?.mcp_tools && harnessStatus.mcp_tools.length > 0
      ? harnessStatus.mcp_tools
      : ICDE_MCP_TOOL_CATALOG.map((item) => item.name)
  );
  const rawGuardActive = Boolean(harnessStatus?.raw_guard_enabled);
  const protectedCount = harnessStatus?.protected_raw_datasets ?? 0;

  const handleLoadSyntheticDemo = async () => {
    if (seeding) return;
    const tracker = seedRequestTrackerRef.current;
    tracker.seq += 1;
    const reqSeq = tracker.seq;
    const startProjectSwitchEpoch = tracker.projectSwitchEpoch;
    const originProjectId = currentProjectId;
    tracker.activeProjectId = currentProjectId;
    tracker.observedProjectIds = new Set([originProjectId]);

    setSeeding(true);
    setSeedError(null);
    try {
      const result = await onSeedSyntheticDemo();
      if (!tracker.mounted || tracker.seq !== reqSeq) {
        return;
      }
      const targetProjectId = result.project.id;
      const latestProjectId = tracker.activeProjectId;
      const onlyVisitedOriginOrSeededTarget = Array.from(tracker.observedProjectIds).every(
        (pid) => pid === originProjectId || pid === targetProjectId
      );
      const stillOnOriginOrSeededTarget =
        latestProjectId === originProjectId || latestProjectId === targetProjectId;
      if (!onlyVisitedOriginOrSeededTarget || !stillOnOriginOrSeededTarget) {
        return;
      }
      setSeedResult(result);
      onRefreshStatus();
    } catch (err) {
      if (
        isAbortError(err) ||
        !tracker.mounted ||
        tracker.seq !== reqSeq ||
        tracker.projectSwitchEpoch !== startProjectSwitchEpoch ||
        tracker.activeProjectId !== originProjectId
      ) {
        return;
      }
      setSeedError(err instanceof Error ? err.message : '加载合成演示项目失败');
    } finally {
      if (tracker.mounted && tracker.seq === reqSeq) {
        setSeeding(false);
      }
    }
  };

  const visibleSeedResult =
    Boolean(activeProject?.id) &&
    seedResult !== null &&
    activeProject?.id === seedResult.project.id
      ? seedResult
      : null;

  return (
    <div
      aria-label="Capabilities 与合成示例抽屉"
      data-testid="capabilities-drawer"
      className="absolute inset-x-0 top-[52px] bottom-0 z-30 bg-background/98 backdrop-blur-sm flex flex-col border-b border-border animate-fade-in"
    >
      {/* Drawer header */}
      <div className="px-4 py-3 border-b border-border flex items-center justify-between bg-surface/50">
        <div className="flex items-center gap-2">
          <Sparkles size={15} className="text-primary" />
          <span className="text-xs font-semibold text-foreground">
            Capabilities · 工具就绪与合成演示
          </span>
        </div>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={onRefreshStatus}
            disabled={statusLoading}
            className="p-1 text-muted hover:text-foreground rounded transition-colors disabled:opacity-50"
            title="刷新工具底座状态"
            aria-label="Refresh harness capabilities status"
          >
            <RefreshCw size={14} className={statusLoading ? 'animate-spin' : ''} />
          </button>
          <button
            type="button"
            onClick={onClose}
            className="p-1 text-muted hover:text-foreground rounded transition-colors"
            aria-label="Close capabilities drawer"
          >
            <X size={15} />
          </button>
        </div>
      </div>

      {/* Drawer body */}
      <div className="flex-1 overflow-y-auto p-3.5 space-y-3.5">
        {hasStatusError && (
          <div
            role="alert"
            data-testid="capabilities-status-error"
            className="rounded-lg border border-red-200 bg-red-50 p-3 text-red-900 space-y-2"
          >
            <div className="flex items-start gap-2 text-xs">
              <AlertCircle size={14} className="text-red-600 shrink-0 mt-0.5" />
              <div className="space-y-0.5 min-w-0 flex-1">
                <div className="font-semibold">无法获取当前课题工具底座状态</div>
                <p className="text-[11px] text-red-800 break-words">{statusError}</p>
              </div>
            </div>
            <button
              type="button"
              data-testid="capabilities-status-retry-btn"
              onClick={onRefreshStatus}
              disabled={statusLoading}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded border border-red-300 bg-white text-[11px] font-medium text-red-800 hover:bg-red-100 disabled:opacity-50"
            >
              <RefreshCw size={12} className={statusLoading ? 'animate-spin' : ''} />
              <span>重试获取状态</span>
            </button>
          </div>
        )}

        {/* 1. Runtime & RAW 0o444 Guard Summary */}
        <section className="rounded-lg border border-border bg-surface/50 p-3 space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold text-foreground">
              执行底座与原始数据守卫
            </span>
            <span
              data-testid="capabilities-execution-mode-pill"
              className={`inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full font-medium ${
                hasStatusError && !harnessStatus
                  ? 'bg-red-50 text-red-800 border border-red-200'
                  : statusLoading && !harnessStatus
                    ? 'bg-surface text-muted border border-border'
                    : toolsAvailable
                      ? 'bg-emerald-50 text-emerald-800 border border-emerald-200'
                      : 'bg-amber-50 text-amber-900 border border-amber-300'
              }`}
            >
              {hasStatusError && !harnessStatus ? (
                <>
                  <AlertCircle size={11} className="text-red-600" />
                  <span>状态获取失败</span>
                </>
              ) : statusLoading && !harnessStatus ? (
                <>
                  <Loader2 size={11} className="animate-spin text-muted" />
                  <span>状态检测中</span>
                </>
              ) : toolsAvailable ? (
                <>
                  <CheckCircle2 size={11} className="text-emerald-600" />
                  <span>OpenCode 就绪</span>
                </>
              ) : (
                <>
                  <AlertTriangle size={11} className="text-amber-600" />
                  <span>纯文本降级模式</span>
                </>
              )}
            </span>
          </div>

          <div className="text-[11px] text-muted leading-relaxed">
            {hasStatusError && !harnessStatus ? (
              <span>
                当前课题的工具底座与只读锁状态暂时不可用，已清空上一课题旧状态，请点击上方按钮重试。
              </span>
            ) : statusLoading && !harnessStatus ? (
              <span>正在拉取当前课题的 OpenCode 工具底座与 RAW 只读锁状态...</span>
            ) : toolsAvailable ? (
              <span>
                已连接 OpenCode 工具底座（模式：<code className="font-mono">{harnessStatus?.mode}</code>
                ），可调用下方 6 个确定性临床数据工具。
              </span>
            ) : (
              <span>
                {harnessStatus?.diagnostic ||
                  'OpenCode 工具底座当前未就绪，对话将退回无工具纯文本模式并在气泡顶部展示黄色降级提示。'}
              </span>
            )}
          </div>

          <div
            data-testid="capabilities-raw-guard-row"
            className="pt-2 border-t border-border flex items-center justify-between text-[11px]"
          >
            <div className="flex items-center gap-1.5 text-foreground font-medium">
              <ShieldCheck
                size={13}
                className={rawGuardActive ? 'text-emerald-600' : 'text-muted'}
              />
              <span>WorkspaceGuard RAW 0o444 只读锁</span>
            </div>
            <span
              className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${
                rawGuardActive
                  ? 'text-emerald-800 bg-emerald-50 border border-emerald-200'
                  : 'text-muted bg-surface border border-border'
              }`}
            >
              {!harnessStatus
                ? hasStatusError
                  ? '状态未知（请求失败）'
                  : statusLoading
                    ? '检测中...'
                    : '未就绪'
                : rawGuardActive
                  ? `已启用 · 保护 ${protectedCount} 张 RAW 表`
                  : '未启用'}
            </span>
          </div>
        </section>

        {/* 2. 6 MCP Clinical Tools Status */}
        <section className="space-y-2">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-foreground">
              <Wrench size={13} className="text-primary" />
              <span>分析工具清单 ({ICDE_MCP_TOOL_CATALOG.length} MCP Tools)</span>
            </div>
            <span className="text-[10px] text-muted font-mono">
              {harnessStatus?.mcp_server || 'icde-mcp'}
            </span>
          </div>

          <div className="space-y-1.5" data-testid="capabilities-mcp-tools-list">
            {ICDE_MCP_TOOL_CATALOG.map((tool) => {
              const isRegistered = registeredSet.has(tool.name);
              const isReady = toolsAvailable && isRegistered;
              return (
                <div
                  key={tool.name}
                  data-testid={`mcp-tool-item-${tool.name}`}
                  className="rounded-lg border border-border bg-background p-2.5 space-y-1"
                >
                  <div className="flex items-center justify-between gap-2">
                    <code className="text-[11px] font-mono font-semibold text-foreground truncate">
                      {tool.name}
                    </code>
                    <span
                      className={`shrink-0 text-[10px] px-1.5 py-0.5 rounded font-medium ${
                        isReady
                          ? 'bg-emerald-50 text-emerald-800 border border-emerald-200'
                          : 'bg-amber-50 text-amber-800 border border-amber-200'
                      }`}
                    >
                      {isReady ? '就绪 Ready' : '未激活 Offline'}
                    </span>
                  </div>
                  <div className="text-[11px] font-medium text-foreground/90">{tool.label}</div>
                  <p className="text-[11px] text-muted leading-snug">{tool.description}</p>
                </div>
              );
            })}
          </div>
        </section>

        {/* 3. One-Click [SYNTHETIC DEMO] SYN-* Project Loader */}
        <section className="rounded-lg border border-amber-300 bg-amber-50/70 p-3 space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-amber-950">
              <Database size={14} className="text-amber-700 shrink-0" />
              <span>合成示例项目一键体验</span>
            </div>
            <span className="text-[10px] font-mono font-semibold px-1.5 py-0.5 rounded bg-amber-100 border border-amber-300 text-amber-900">
              [SYNTHETIC DEMO]
            </span>
          </div>

          <p className="text-[11px] text-amber-900 leading-relaxed">
            固定随机种子幂等创建并切入 <strong>SYN-ONCO-2026</strong> 合成肺癌队列（含{' '}
            <code className="font-mono">SYN-SUBJ-0001..0100</code> 中期快照{' '}
            <code className="font-mono">SYN_ADSL_v1</code>、<code className="font-mono">v2</code>、
            <code className="font-mono">ADAE</code>、<code className="font-mono">ADLB</code>、派生{' '}
            <code className="font-mono">FAS</code> 及 3 个转换脚本，RAW 文件自动施加{' '}
            <code className="font-mono">0o444</code> 只读锁，零真实患者数据）。
          </p>

          {activeProject?.name === 'SYN-ONCO-2026' && (
            <div className="text-[11px] text-emerald-800 bg-emerald-50 border border-emerald-200 rounded px-2 py-1 flex items-center gap-1.5">
              <CheckCircle2 size={12} className="text-emerald-600 shrink-0" />
              <span>当前工作区已处于 SYN-ONCO-2026 合成演示项目</span>
            </div>
          )}

          {visibleSeedResult && (
            <div
              role="status"
              data-testid="seed-synthetic-demo-result"
              className="text-[11px] text-emerald-900 bg-emerald-50 border border-emerald-200 rounded p-2 space-y-0.5"
            >
              <div className="font-semibold">
                {visibleSeedResult.synthetic_badge}{' '}
                {visibleSeedResult.status === 'seeded'
                  ? '已创建并切入合成演示项目'
                  : '已幂等复用既有合成演示项目'}{' '}
                ({visibleSeedResult.project.name})
              </div>
              <div className="text-emerald-800">
                共 {visibleSeedResult.raw_datasets.length} 张只读 RAW 表（0o444 锁定）·{' '}
                {visibleSeedResult.derived_datasets.length} 张派生表 ·{' '}
                {visibleSeedResult.scripts.length} 个脚本
              </div>
            </div>
          )}

          {seedError && (
            <div
              role="alert"
              data-testid="seed-synthetic-demo-error"
              className="text-[11px] text-red-800 bg-red-50 border border-red-200 rounded p-2 flex items-start gap-1.5"
            >
              <AlertCircle size={13} className="text-red-600 shrink-0 mt-0.5" />
              <span className="break-words">{seedError}</span>
            </div>
          )}

          <button
            type="button"
            data-testid="seed-synthetic-demo-btn"
            onClick={() => void handleLoadSyntheticDemo()}
            disabled={seeding}
            className="w-full h-9 px-3 rounded-md bg-primary text-white text-xs font-medium hover:bg-primary-hover disabled:opacity-60 disabled:cursor-not-allowed flex items-center justify-center gap-2 transition-colors"
          >
            {seeding ? (
              <>
                <Loader2 size={14} className="animate-spin" />
                <span>正在加载合成演示项目 (SYN-*)...</span>
              </>
            ) : (
              <>
                <Sparkles size={14} />
                <span>加载合成演示项目（SYN-*）</span>
              </>
            )}
          </button>
        </section>
      </div>
    </div>
  );
}
