import { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  ArrowLeftRight,
  FolderTree,
  Loader2,
  RefreshCw,
  X,
} from 'lucide-react';
import { useApp } from '../../contexts/AppContext';
import { api } from '../../services/api';
import type { Dataset, ProjectTree } from '../../types';
import { isAbortError } from '../../utils/workspaceState';
import {
  compareLockInventory,
  filterInventoryRows,
  listCategorizedLockVersions,
  listCategorizedStudyNames,
  LockInventoryRequestGuard,
  type InventoryFilter,
  type LockInventoryComparison,
  type LockInventoryRecord,
  type LockInventoryRow,
} from '../../utils/lockInventoryCompare';

const FILTERS: Array<{ id: InventoryFilter; label: string }> = [
  { id: 'all', label: '全部' },
  { id: 'both', label: '两期均有' },
  { id: 'baseline_only', label: '仅基准有' },
  { id: 'target_only', label: '仅目标有' },
  { id: 'needs_review', label: '待核对' },
];

const CATEGORY_LABEL: Record<LockInventoryRow['category'], string> = {
  both: '两期均有',
  baseline_only: '仅基准有',
  target_only: '仅目标有',
  needs_review: '同名待核对',
};

interface LockInventoryCompareModalProps {
  initialStudyName?: string | null;
  onClose: () => void;
}

interface CatalogSnapshot {
  ticket: number;
  projectId: string;
  datasets: Dataset[];
  projectTree: ProjectTree | null;
}

function chooseVersions(
  versions: readonly string[],
  baselineVersion: string,
  targetVersion: string
): { baselineVersion: string; targetVersion: string } {
  const baseline = versions.includes(baselineVersion)
    ? baselineVersion
    : (versions[0] ?? '');
  if (versions.includes(targetVersion) && targetVersion !== '') {
    return { baselineVersion: baseline, targetVersion };
  }
  const alternate = versions.find((version) => version !== baseline) ?? baseline;
  return { baselineVersion: baseline, targetVersion: alternate };
}

function recordMeta(record: LockInventoryRecord): string {
  const rows = record.rowCount == null ? '—' : `${record.rowCount} rows`;
  const cols = record.columnCount == null ? '—' : `${record.columnCount} cols`;
  const kind = record.fileType ?? record.datasetType;
  return `${record.datasetName} · ${kind} · ${rows} × ${cols}`;
}

export function LockInventoryCompareModal({
  initialStudyName,
  onClose,
}: LockInventoryCompareModalProps) {
  const { state, viewDatasetMetadata, setActiveTab } = useApp();
  const projectId = state.currentProjectId;
  const guardRef = useRef<LockInventoryRequestGuard | null>(null);
  if (!guardRef.current) {
    guardRef.current = new LockInventoryRequestGuard();
  }

  const [studyName, setStudyName] = useState((initialStudyName ?? '').trim());
  const [baselineVersion, setBaselineVersion] = useState('');
  const [targetVersion, setTargetVersion] = useState('');
  const [filter, setFilter] = useState<InventoryFilter>('all');
  const [retryNonce, setRetryNonce] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [snapshot, setSnapshot] = useState<CatalogSnapshot | null>(null);
  const [appliedTicket, setAppliedTicket] = useState<number | null>(null);

  useEffect(() => {
    const guard = guardRef.current;
    if (!guard || !projectId) {
      guard?.invalidate();
      setLoading(false);
      setLoadError(null);
      setAppliedTicket(null);
      setSnapshot(null);
      return;
    }

    const handle = guard.begin({
      projectId,
      studyName,
      baselineVersion,
      targetVersion,
    });
    let active = true;

    const applyIfCurrent = (task: () => void) => {
      if (active && handle.isCurrent()) task();
    };

    applyIfCurrent(() => {
      setLoading(true);
      setLoadError(null);
      setAppliedTicket(null);
      setSnapshot((current) => (current?.projectId === projectId ? current : null));
    });

    void (async () => {
      try {
        const [datasets, projectTree] = await Promise.all([
          api.listDatasets({ projectId }, handle.signal),
          api.getProjectTree(projectId, handle.signal),
        ]);
        applyIfCurrent(() => {
          const versions = listCategorizedLockVersions({
            datasets,
            projectTree,
            projectId,
            studyName,
          });
          const next = chooseVersions(versions, baselineVersion, targetVersion);
          const selectionChanges =
            next.baselineVersion !== baselineVersion || next.targetVersion !== targetVersion;
          setSnapshot({
            ticket: handle.ticket,
            projectId,
            datasets,
            projectTree,
          });
          setBaselineVersion(next.baselineVersion);
          setTargetVersion(next.targetVersion);
          setLoadError(null);
          if (selectionChanges) {
            return;
          }
          setAppliedTicket(handle.ticket);
          setLoading(false);
        });
      } catch (error) {
        if (!active || !handle.isCurrent() || isAbortError(error)) return;
        applyIfCurrent(() => {
          setSnapshot(null);
          setAppliedTicket(null);
          setLoading(false);
          setLoadError(
            error instanceof Error && error.message
              ? error.message
              : '读取项目数据集清单失败'
          );
        });
      }
    })();

    return () => {
      active = false;
      guard.invalidate();
    };
  }, [projectId, studyName, baselineVersion, targetVersion, retryNonce]);

  const datasets = useMemo(
    () => (snapshot?.projectId === projectId ? snapshot.datasets : []),
    [projectId, snapshot]
  );
  const projectTree = snapshot?.projectId === projectId ? snapshot.projectTree : null;

  const studyNames = useMemo(
    () =>
      projectId
        ? listCategorizedStudyNames({
            datasets,
            projectTree,
            projectId,
          })
        : [],
    [datasets, projectId, projectTree]
  );

  const versions = useMemo(
    () =>
      projectId
        ? listCategorizedLockVersions({
            datasets,
            projectTree,
            projectId,
            studyName,
          })
        : [],
    [datasets, projectId, projectTree, studyName]
  );

  const comparison: LockInventoryComparison | null = useMemo(() => {
    if (
      !projectId ||
      !snapshot ||
      snapshot.projectId !== projectId ||
      loadError ||
      appliedTicket == null ||
      appliedTicket !== snapshot.ticket
    ) {
      return null;
    }
    return compareLockInventory({
      datasets: snapshot.datasets,
      projectId,
      studyName,
      baselineVersion,
      targetVersion,
    });
  }, [
    appliedTicket,
    baselineVersion,
    loadError,
    projectId,
    snapshot,
    studyName,
    targetVersion,
  ]);

  const visibleRows = comparison
    ? filterInventoryRows(comparison.rows, filter)
    : [];

  const jumpToDataset = (datasetId: string) => {
    setActiveTab('metadata');
    void viewDatasetMetadata(datasetId);
    onClose();
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="lock-inventory-title"
        data-testid="lock-inventory-modal"
        className="flex max-h-[88vh] w-full max-w-5xl flex-col overflow-hidden rounded-xl border border-border bg-background shadow-xl"
      >
        <div className="flex items-start justify-between gap-3 border-b border-border px-5 py-4">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <FolderTree size={16} className="text-indigo-600" />
              <h2 id="lock-inventory-title" className="text-base font-semibold text-foreground">
                锁库分期数据集清单对比
              </h2>
            </div>
            <p className="mt-1 text-xs text-muted">
              只读比较同一研究下基准分期与目标分期的编目文件名。两期均有只说明文件名同时存在，不表示表内容相同。
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭锁库清单对比"
            data-testid="lock-inventory-close"
            className="rounded-lg p-1.5 text-muted hover:bg-surface hover:text-foreground"
          >
            <X size={18} />
          </button>
        </div>

        <div
          data-testid="lock-inventory-exclusion-notice"
          className="border-b border-amber-200 bg-amber-50 px-5 py-2 text-[12px] leading-snug text-amber-950"
        >
          缺少研究编号或锁库分期的记录（未分类 Uncategorized / Default），以及其他项目、未归属（project_id
          为空）的记录，不进入锁库清单对比。
          {comparison ? (
            <span data-testid="lock-inventory-exclusion-count">
              {' '}
              当前读取结果中，本项目未编目记录 {comparison.exclusion.uncategorizedCount} 条，其他项目{' '}
              {comparison.exclusion.otherProjectCount} 条，未归属 {comparison.exclusion.unassignedCount}{' '}
              条。
            </span>
          ) : null}
        </div>

        <div className="flex flex-wrap items-end gap-3 border-b border-border bg-surface px-5 py-3">
          <label className="min-w-[160px] flex-1 text-[11px] font-semibold text-muted">
            研究
            <select
              data-testid="lock-inventory-study-select"
              value={studyNames.includes(studyName) ? studyName : ''}
              onChange={(event) => {
                setStudyName(event.target.value);
                setBaselineVersion('');
                setTargetVersion('');
                setFilter('all');
              }}
              className="mt-1 h-8 w-full rounded-md border border-border bg-white px-2 text-xs text-foreground"
            >
              <option value="">选择研究</option>
              {studyNames.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          <label className="min-w-[140px] flex-1 text-[11px] font-semibold text-muted">
            基准分期
            <select
              data-testid="lock-inventory-baseline-select"
              value={baselineVersion}
              onChange={(event) => setBaselineVersion(event.target.value)}
              className="mt-1 h-8 w-full rounded-md border border-border bg-white px-2 text-xs text-foreground"
            >
              <option value="">选择基准分期</option>
              {versions.map((version) => (
                <option key={`base-${version}`} value={version}>
                  {version}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            data-testid="lock-inventory-swap"
            onClick={() => {
              setBaselineVersion(targetVersion);
              setTargetVersion(baselineVersion);
            }}
            className="inline-flex h-8 items-center gap-1 rounded-md border border-border bg-white px-2.5 text-xs font-medium text-foreground hover:bg-background"
          >
            <ArrowLeftRight size={13} />
            交换基准与目标
          </button>
          <label className="min-w-[140px] flex-1 text-[11px] font-semibold text-muted">
            目标分期
            <select
              data-testid="lock-inventory-target-select"
              value={targetVersion}
              onChange={(event) => setTargetVersion(event.target.value)}
              className="mt-1 h-8 w-full rounded-md border border-border bg-white px-2 text-xs text-foreground"
            >
              <option value="">选择目标分期</option>
              {versions.map((version) => (
                <option key={`target-${version}`} value={version}>
                  {version}
                </option>
              ))}
            </select>
          </label>
        </div>

        <div className="min-h-0 flex-1 overflow-auto px-5 py-4">
          {loading && (
            <div
              data-testid="lock-inventory-loading"
              className="mb-3 flex items-center gap-2 text-xs text-muted"
            >
              <Loader2 size={14} className="animate-spin" />
              正在读取项目编目清单…
            </div>
          )}

          {loadError && (
            <div
              role="alert"
              data-testid="lock-inventory-load-error"
              className="mb-3 flex items-start justify-between gap-3 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800"
            >
              <span className="flex items-start gap-1.5">
                <AlertCircle size={14} className="mt-0.5 shrink-0" />
                <span>读取项目数据集清单失败，对比结果已清空。{loadError}</span>
              </span>
              <button
                type="button"
                data-testid="lock-inventory-retry"
                onClick={() => setRetryNonce((value) => value + 1)}
                className="inline-flex shrink-0 items-center gap-1 rounded-md bg-white px-2 py-1 font-medium text-red-800 ring-1 ring-red-200"
              >
                <RefreshCw size={12} />
                重试
              </button>
            </div>
          )}

          {comparison?.status === 'same_version' && (
            <div
              role="status"
              data-testid="lock-inventory-same-version"
              className="rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-950"
            >
              {comparison.message}
            </div>
          )}

          {comparison?.status === 'missing_selection' && !loadError && (
            <div
              data-testid="lock-inventory-missing-selection"
              className="text-xs text-muted"
            >
              {comparison.message}
            </div>
          )}

          {comparison?.status === 'ok' && (
            <div data-testid="lock-inventory-results">
              <div className="mb-3 flex flex-wrap gap-2 text-[11px]">
                <span data-testid="lock-inventory-baseline-total" className="rounded-full bg-surface px-2 py-1">
                  基准合计 {comparison.baselineTotal}
                </span>
                <span data-testid="lock-inventory-target-total" className="rounded-full bg-surface px-2 py-1">
                  目标合计 {comparison.targetTotal}
                </span>
              </div>

              {(comparison.baselineEmpty || comparison.targetEmpty) && (
                <div className="mb-3 space-y-1">
                  {comparison.baselineEmpty && (
                    <p
                      data-testid="lock-inventory-baseline-empty"
                      className="rounded-md border border-border bg-surface px-3 py-2 text-xs text-foreground"
                    >
                      基准分期暂无已编目记录
                    </p>
                  )}
                  {comparison.targetEmpty && (
                    <p
                      data-testid="lock-inventory-target-empty"
                      className="rounded-md border border-border bg-surface px-3 py-2 text-xs text-foreground"
                    >
                      目标分期暂无已编目记录
                    </p>
                  )}
                </div>
              )}

              <div className="mb-3 flex flex-wrap gap-1">
                {FILTERS.map((item) => {
                  const count =
                    item.id === 'all' ? comparison.counts.all : comparison.counts[item.id];
                  const active = filter === item.id;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      data-testid={`lock-inventory-filter-${item.id}`}
                      aria-pressed={active}
                      onClick={() => setFilter(item.id)}
                      className={`rounded-full px-2.5 py-1 text-[11px] ${
                        active
                          ? 'bg-primary text-white'
                          : 'bg-surface text-foreground hover:bg-primary/10'
                      }`}
                    >
                      {item.label} {count}
                    </button>
                  );
                })}
              </div>

              {visibleRows.length === 0 ? (
                <p data-testid="lock-inventory-empty-filter" className="text-xs text-muted">
                  当前筛选下没有清单记录。
                </p>
              ) : (
                <ul className="space-y-2">
                  {visibleRows.map((row) => (
                    <InventoryRow
                      key={rowKey(row)}
                      row={row}
                      onOpen={jumpToDataset}
                    />
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function rowKey(row: LockInventoryRow): string {
  const record = row.reviewRecord ?? row.baselineRecord ?? row.targetRecord;
  return [
    row.category,
    row.fileName,
    record?.side ?? '',
    record?.datasetId ?? '',
    record?.fileId ?? 'dataset',
    row.targetRecord?.datasetId ?? '',
  ].join('::');
}

function InventoryRow({
  row,
  onOpen,
}: {
  row: LockInventoryRow;
  onOpen: (datasetId: string) => void;
}) {
  return (
    <li
      data-testid={`lock-inventory-row-${row.category}-${row.fileName}`}
      data-category={row.category}
      data-dataset-id={
        row.reviewRecord?.datasetId ??
        row.baselineRecord?.datasetId ??
        row.targetRecord?.datasetId ??
        ''
      }
      className="rounded-lg border border-border px-3 py-2"
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="rounded bg-surface px-1.5 py-0.5 text-[10px] font-semibold text-muted">
          {CATEGORY_LABEL[row.category]}
        </span>
        <span className="font-mono text-xs text-foreground">{row.fileName}</span>
      </div>
      <div className="mt-2 flex flex-wrap gap-2">
        {row.baselineRecord && (
          <RecordAction record={row.baselineRecord} onOpen={onOpen} />
        )}
        {row.targetRecord && row.targetRecord !== row.baselineRecord && (
          <RecordAction record={row.targetRecord} onOpen={onOpen} />
        )}
      </div>
      {row.category === 'both' && (
        <p className="mt-2 text-[11px] text-muted">
          「两期均有」只表示编目文件名同时存在，不表示表内容相同。
        </p>
      )}
    </li>
  );
}

function RecordAction({
  record,
  onOpen,
}: {
  record: LockInventoryRecord;
  onOpen: (datasetId: string) => void;
}) {
  const sideLabel = record.side === 'baseline' ? '基准期' : '目标期';
  return (
    <div className="flex min-w-[220px] flex-1 items-center justify-between gap-2 rounded-md bg-surface px-2 py-1.5">
      <div className="min-w-0">
        <div className="text-[10px] font-semibold text-muted">{sideLabel}</div>
        <div className="truncate text-[11px] text-foreground" title={recordMeta(record)}>
          {recordMeta(record)}
        </div>
      </div>
      <button
        type="button"
        data-testid={`lock-inventory-detail-${record.side}-${record.datasetId}-${record.fileId ?? 'dataset'}`}
        onClick={() => onOpen(record.datasetId)}
        className="shrink-0 rounded-md bg-white px-2 py-1 text-[11px] font-medium text-primary ring-1 ring-border"
      >
        查看详情
      </button>
    </div>
  );
}
