import { useEffect, useState } from 'react';
import { AlertCircle, CheckCircle2, Loader2, RefreshCw, X } from 'lucide-react';
import { api, projectsApi } from '../../services/api';
import { isAbortError } from '../../utils/workspaceState';
import {
  loadLineageReadiness,
  type ReadinessItem,
  type ReadinessReader,
  type ReadinessResult,
} from '../../utils/lineageReadiness';

const reader: ReadinessReader = {
  listDatasets: (projectId, signal) => api.listDatasets({ projectId }, signal),
  listScripts: (projectId, signal) => api.listScripts({ projectId }, signal),
  getGraph: (projectId, signal) => projectsApi.getLineage(projectId, null, signal),
  listDrafts: (datasetId, projectId, signal) => api.listCohortDrafts(datasetId, projectId, undefined, signal),
  getDraft: (draftId, projectId, signal) => api.getCohortDraft(draftId, projectId, signal),
};

type Category = 'all' | 'stale' | 'oldScriptRevision' | 'pendingDraft' | 'uncategorized';
const categories: { key: Exclude<Category, 'all'>; label: string; target: string }[] = [
  { key: 'stale', label: '过期派生集', target: '数据集详情' },
  { key: 'oldScriptRevision', label: '旧脚本修订锁', target: '脚本视图' },
  { key: 'pendingDraft', label: '日期待裁定草案', target: '队列构建器' },
  { key: 'uncategorized', label: '未归类数据集', target: '数据集详情' },
];

export function ReadinessPanel({
  projectId,
  onClose,
  onDataset,
  onScript,
  onDraft,
  onQualityGate,
  qualityGateAvailable = true,
}: {
  projectId: string;
  onClose: () => void;
  onDataset: (datasetId: string) => void;
  onScript: (scriptId: string) => void;
  onDraft: (datasetId: string, draftId: string, fileId: string) => void;
  onQualityGate?: () => void;
  qualityGateAvailable?: boolean;
}) {
  const [refreshTick, setRefreshTick] = useState(0);
  const [filter, setFilter] = useState<Category>('all');
  const [loadState, setLoadState] = useState<{
    key: string;
    result?: ReadinessResult;
    error?: string;
  } | null>(null);
  const requestKey = `${projectId}::${refreshTick}`;

  useEffect(() => {
    const controller = new AbortController();
    void loadLineageReadiness(reader, projectId, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) setLoadState({ key: requestKey, result });
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted && !isAbortError(err)) {
          setLoadState({ key: requestKey, error: err instanceof Error ? err.message : '锁库就绪度读取失败' });
        }
      });
    return () => controller.abort();
  }, [projectId, requestKey]);

  const currentLoad = loadState?.key === requestKey ? loadState : null;
  const result = currentLoad?.result ?? null;
  const error = currentLoad?.error ?? null;
  const loading = !currentLoad;
  const visibleCategories = categories.filter((category) => filter === 'all' || category.key === filter);
  const navigate = (category: Exclude<Category, 'all'>, item: ReadinessItem) => {
    if (category === 'oldScriptRevision' && item.scriptId) onScript(item.scriptId);
    else if (category === 'pendingDraft' && item.draftId && item.fileId) onDraft(item.datasetId, item.draftId, item.fileId);
    else onDataset(item.datasetId);
    onClose();
  };

  return (
    <section className="shrink-0 max-h-[55vh] overflow-y-auto border-b border-border bg-white px-4 py-3" data-testid="readiness-panel" aria-label="锁库与重算就绪度看板">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-foreground">锁库与重算就绪度</h2>
          <p className="text-xs text-muted">只读核查 · 按上游至下游建议逐项处理</p>
        </div>
        <div className="flex items-center gap-2">
          <button type="button" onClick={() => setRefreshTick((tick) => tick + 1)} className="text-xs text-primary inline-flex items-center gap-1" data-testid="readiness-refresh"><RefreshCw size={13} />刷新</button>
          <button type="button" onClick={onClose} aria-label="关闭就绪度看板" className="text-muted"><X size={16} /></button>
        </div>
      </div>
      {onQualityGate && <button type="button" disabled={!qualityGateAvailable} title={qualityGateAvailable ? '查看当前数据集质检' : '请先选择表格数据集'} onClick={() => { if (qualityGateAvailable) { onQualityGate(); onClose(); } }} className="mt-2 text-xs text-primary underline disabled:text-muted disabled:no-underline" data-testid="readiness-quality-link">{qualityGateAvailable ? '查看当前数据集的只读数据质量质检 →' : '请先选择表格数据集后查看只读质检'}</button>}
      {loading && <p role="status" className="mt-3 text-xs text-muted inline-flex items-center gap-2"><Loader2 size={14} className="animate-spin" />正在核查项目数据…</p>}
      {!loading && error && (
        <div role="alert" className="mt-3 rounded border border-red-200 bg-red-50 p-3 text-xs text-red-800">
          <p className="flex items-center gap-1"><AlertCircle size={14} />读取失败：{error}</p>
          <button type="button" className="mt-2 underline" onClick={() => setRefreshTick((tick) => tick + 1)}>重试</button>
        </div>
      )}
      {!loading && !error && result && (
        <>
          <div className="mt-3 flex flex-wrap gap-2" aria-label="按类别筛选">
            <button type="button" onClick={() => setFilter('all')} aria-pressed={filter === 'all'} className={`rounded border px-2 py-1 text-xs ${filter === 'all' ? 'border-primary text-primary' : 'border-border text-muted'}`}>全部</button>
            {categories.map(({ key, label }) => (
              <button key={key} type="button" onClick={() => setFilter(key)} aria-pressed={filter === key} className={`rounded border px-2 py-1 text-xs ${filter === key ? 'border-primary text-primary' : 'border-border text-muted'}`} data-testid={`readiness-count-${key}`}>
                {label} {result[key].length}
              </button>
            ))}
          </div>
          {result.isReady && <p role="status" className="mt-4 flex items-center gap-1.5 text-sm text-emerald-700"><CheckCircle2 size={16} />全部就绪</p>}
          {!result.isReady && visibleCategories.map(({ key, label, target }) => (
            <div key={key} className="mt-3">
              <h3 className="text-xs font-semibold text-foreground">{label} ({result[key].length})</h3>
              {result[key].length === 0 && <p className="mt-1 text-xs text-muted">无待处理项</p>}
              <ol className="mt-1 space-y-1">
                {result[key].map((item, index) => (
                  <li key={item.id} className="flex items-start justify-between gap-3 rounded border border-border bg-surface px-2.5 py-2 text-xs">
                    <div className="min-w-0"><span className="font-medium">{key === 'stale' ? `${index + 1}. ` : ''}{item.name}</span><p className="mt-0.5 break-words text-muted">{item.reason}</p></div>
                    <button type="button" className="shrink-0 text-primary underline" onClick={() => navigate(key, item)} aria-label={`${item.name}：前往${target}`}>前往{target}</button>
                  </li>
                ))}
              </ol>
            </div>
          ))}
        </>
      )}
    </section>
  );
}
