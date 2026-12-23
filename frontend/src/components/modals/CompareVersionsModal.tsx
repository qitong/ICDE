import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  ArrowRight,
  ChevronLeft,
  ChevronRight,
  Columns3,
  GitCompareArrows,
  KeyRound,
  Loader2,
  Minus,
  Plus,
  RefreshCw,
  Search,
  X,
} from 'lucide-react';
import { api } from '../../services/api';
import type {
  Dataset,
  DatasetDiffResponse,
  LineageGraphEdge,
} from '../../types';
import {
  collectVersionFamily,
  filterDiffCellChanges,
  formatDiffCellValue,
  resolveDefaultVersionComparisonPair,
  ScopedDatasetRequestGuard,
  type StructuredDiffDiagnostic,
} from '../../utils/versionDiffStale';
import type { ProjectEpochCoordinator } from '../../utils/workspaceState';

const PAGE_LIMIT = 200;

interface CompareVersionsModalProps {
  isOpen: boolean;
  onClose: () => void;
  focusDataset: Dataset | null;
  projectDatasets: Dataset[];
  lineageEdges?: LineageGraphEdge[];
  projectId: string | null;
  coordinator: Pick<ProjectEpochCoordinator, 'beginOperation'>;
}

export function CompareVersionsModal({
  isOpen,
  onClose,
  focusDataset,
  projectDatasets,
  lineageEdges = [],
  projectId,
  coordinator,
}: CompareVersionsModalProps) {
  if (!isOpen || !focusDataset || !projectId) {
    return null;
  }

  return (
    <CompareVersionsModalInner
      key={`${projectId}:${focusDataset.id}`}
      onClose={onClose}
      focusDataset={focusDataset}
      projectDatasets={projectDatasets}
      lineageEdges={lineageEdges}
      projectId={projectId}
      coordinator={coordinator}
    />
  );
}

interface CompareVersionsModalInnerProps {
  onClose: () => void;
  focusDataset: Dataset;
  projectDatasets: Dataset[];
  lineageEdges: LineageGraphEdge[];
  projectId: string;
  coordinator: Pick<ProjectEpochCoordinator, 'beginOperation'>;
}

function CompareVersionsModalInner({
  onClose,
  focusDataset,
  projectDatasets,
  lineageEdges,
  projectId,
  coordinator,
}: CompareVersionsModalInnerProps) {
  const versionFamily = useMemo(
    () => collectVersionFamily(focusDataset, projectDatasets, lineageEdges),
    [focusDataset, projectDatasets, lineageEdges]
  );

  // Allow choosing from version family first, followed by other same-project datasets
  const selectableDatasets = useMemo(() => {
    const familyIds = new Set(versionFamily.map((d) => d.id));
    const others = projectDatasets.filter(
      (d) => d.project_id === projectId && !familyIds.has(d.id)
    );
    return [...versionFamily, ...others];
  }, [projectId, projectDatasets, versionFamily]);

  const initialPair = useMemo(
    () =>
      resolveDefaultVersionComparisonPair(
        focusDataset,
        projectDatasets,
        lineageEdges
      ),
    [focusDataset, projectDatasets, lineageEdges]
  );

  const initialBaseId =
    initialPair?.baseDatasetId ??
    selectableDatasets.find((d) => d.id !== focusDataset.id)?.id ??
    '';
  const initialTargetId = initialPair?.targetDatasetId ?? focusDataset.id;

  const [baseDatasetId, setBaseDatasetId] = useState<string>(initialBaseId);
  const [targetDatasetId, setTargetDatasetId] = useState<string>(initialTargetId);
  const [keyColumnInput, setKeyColumnInput] = useState<string>('');
  const [appliedKeyColumn, setAppliedKeyColumn] = useState<string>('');
  const [keyMode, setKeyMode] = useState<'single' | 'composite'>('single');
  const [compositeKeyInputs, setCompositeKeyInputs] = useState<string[]>(['', '', '']);
  const [appliedKeyColumns, setAppliedKeyColumns] = useState<string[] | undefined>(undefined);
  const selectedCompositeKey = compositeKeyInputs.map((value) => value.trim()).filter(Boolean);
  const compositeKeyValid = selectedCompositeKey.length >= 2 &&
    compositeKeyInputs[0].trim() !== '' && compositeKeyInputs[1].trim() !== '' &&
    new Set(selectedCompositeKey).size === selectedCompositeKey.length;
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [columnFilter, setColumnFilter] = useState<string>('');
  const [pageOffset, setPageOffset] = useState<number>(0);

  const [diffData, setDiffData] = useState<DatasetDiffResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(Boolean(initialBaseId && initialTargetId));
  const [fullCompareLoading, setFullCompareLoading] = useState<boolean>(
    Boolean(initialBaseId && initialTargetId)
  );
  const [filterPending, setFilterPending] = useState<boolean>(false);
  const [diagnosticError, setDiagnosticError] = useState<StructuredDiffDiagnostic | null>(null);
  const [showSubjectLists, setShowSubjectLists] = useState<boolean>(false);
  const [awaitingCompare, setAwaitingCompare] = useState<boolean>(false);

  const guardRef = useRef(new ScopedDatasetRequestGuard('versionDiff'));
  const searchDebounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const clearPendingSearchDebounce = useCallback(() => {
    if (searchDebounceRef.current !== null) {
      clearTimeout(searchDebounceRef.current);
      searchDebounceRef.current = null;
    }
  }, []);

  const discardComparison = () => {
    clearPendingSearchDebounce();
    guardRef.current.invalidate();
    setDiffData(null);
    setDiagnosticError(null);
    setLoading(false);
    setFullCompareLoading(false);
    setFilterPending(false);
    setSearchQuery('');
    setColumnFilter('');
    setPageOffset(0);
    setShowSubjectLists(false);
    setAppliedKeyColumn('');
    setAppliedKeyColumns(undefined);
    setAwaitingCompare(true);
  };

  const executeComparison = useCallback(
    (params: {
      baseId: string;
      targetId: string;
      keyCol: string;
      keyCols?: string[];
      offset: number;
      colFilter?: string;
      search?: string;
      isFilterRequest?: boolean;
    }) => {
      if (!params.baseId || !params.targetId) {
        setLoading(false);
        setFullCompareLoading(false);
        setFilterPending(false);
        return;
      }
      void guardRef.current.run({
        coordinator,
        projectId,
        datasetId: params.targetId,
        task: (signal) =>
          api.getDatasetVersionDiff(
            params.targetId,
            projectId,
            {
              baseDatasetId: params.baseId,
              keyColumn: params.keyCol || undefined,
              keyColumns: params.keyCols,
              limit: PAGE_LIMIT,
              offset: params.offset,
              column: params.colFilter || undefined,
              columnFilter: params.colFilter || undefined,
              search: params.search || undefined,
            },
            signal
          ),
        onStart: () => {
          setLoading(true);
          setAwaitingCompare(false);
          if (params.isFilterRequest) {
            setFilterPending(true);
          } else {
            setFullCompareLoading(true);
            setFilterPending(false);
          }
          setDiagnosticError(null);
        },
        onSuccess: (response) => {
          setDiffData(response);
          setDiagnosticError(null);
        },
        onError: (diag) => {
          setDiffData(null);
          setDiagnosticError(diag);
        },
        onSettled: () => {
          setLoading(false);
          setFullCompareLoading(false);
          setFilterPending(false);
        },
      });
    },
    [coordinator, projectId]
  );

  // Trigger initial diff fetch on mount and abort on unmount
  const didAutoFetchRef = useRef(false);
  useEffect(() => {
    const guard = guardRef.current;
    if (!didAutoFetchRef.current && initialBaseId && initialTargetId) {
      didAutoFetchRef.current = true;
      void guard.run({
        coordinator,
        projectId,
        datasetId: initialTargetId,
        task: (signal) =>
          api.getDatasetVersionDiff(
            initialTargetId,
            projectId,
            {
              baseDatasetId: initialBaseId,
              limit: PAGE_LIMIT,
              offset: 0,
            },
            signal
          ),
        onSuccess: (response) => {
          setDiffData(response);
          setDiagnosticError(null);
        },
        onError: (diag) => {
          setDiffData(null);
          setDiagnosticError(diag);
        },
        onSettled: () => {
          setLoading(false);
          setFullCompareLoading(false);
          setFilterPending(false);
        },
      });
    }
    return () => {
      clearPendingSearchDebounce();
      guard.invalidate();
    };
  }, [clearPendingSearchDebounce, coordinator, initialBaseId, initialTargetId, projectId]);

  const requiresServerFiltering = Boolean(
    diffData &&
      (diffData.truncated ||
        diffData.total_cell_changes > diffData.limit ||
        pageOffset > 0 ||
        diffData.filtered_cell_changes !== diffData.total_cell_changes)
  );

  const handleRunCompare = () => {
    clearPendingSearchDebounce();
    guardRef.current.invalidate();
    setFilterPending(false);
    const trimmedKey = keyColumnInput.trim();
    if (keyMode === 'composite' && !compositeKeyValid) return;
    setAwaitingCompare(false);
    setAppliedKeyColumn(trimmedKey);
    setAppliedKeyColumns(keyMode === 'composite' ? selectedCompositeKey : undefined);
    setPageOffset(0);
    executeComparison({
      baseId: baseDatasetId,
      targetId: targetDatasetId,
      keyCol: keyMode === 'single' ? trimmedKey : '',
      keyCols: keyMode === 'composite' ? selectedCompositeKey : undefined,
      offset: 0,
      colFilter: columnFilter,
      search: searchQuery,
      isFilterRequest: false,
    });
  };

  const handleSearchChange = (nextSearch: string) => {
    setSearchQuery(nextSearch);
    clearPendingSearchDebounce();
    // Immediately invalidate & abort any in-flight request before the 180ms debounce fires
    guardRef.current.invalidate();
    if (requiresServerFiltering) {
      setLoading(true);
      setFilterPending(true);
      searchDebounceRef.current = setTimeout(() => {
        searchDebounceRef.current = null;
        setPageOffset(0);
        executeComparison({
          baseId: baseDatasetId,
          targetId: targetDatasetId,
          keyCol: appliedKeyColumn,
          keyCols: appliedKeyColumns,
          offset: 0,
          colFilter: columnFilter,
          search: nextSearch,
          isFilterRequest: true,
        });
      }, 180);
    } else {
      setLoading(false);
      setFilterPending(false);
    }
  };

  const handleSearchKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      clearPendingSearchDebounce();
      guardRef.current.invalidate();
      setPageOffset(0);
      executeComparison({
        baseId: baseDatasetId,
        targetId: targetDatasetId,
        keyCol: appliedKeyColumn,
        keyCols: appliedKeyColumns,
        offset: 0,
        colFilter: columnFilter,
        search: searchQuery,
        isFilterRequest: Boolean(diffData),
      });
    }
  };

  const handleColumnFilterChange = (nextColumn: string) => {
    clearPendingSearchDebounce();
    // Immediately invalidate & abort any in-flight request when selectedColumn changes
    guardRef.current.invalidate();
    setColumnFilter(nextColumn);
    if (requiresServerFiltering) {
      setLoading(true);
      setFilterPending(true);
      setPageOffset(0);
      executeComparison({
        baseId: baseDatasetId,
        targetId: targetDatasetId,
        keyCol: appliedKeyColumn,
        keyCols: appliedKeyColumns,
        offset: 0,
        colFilter: nextColumn,
        search: searchQuery,
        isFilterRequest: true,
      });
    } else {
      setLoading(false);
      setFilterPending(false);
    }
  };

  const handlePageChange = (nextOffset: number) => {
    clearPendingSearchDebounce();
    guardRef.current.invalidate();
    setPageOffset(nextOffset);
    executeComparison({
      baseId: baseDatasetId,
      targetId: targetDatasetId,
      keyCol: appliedKeyColumn,
      keyCols: appliedKeyColumns,
      offset: nextOffset,
      colFilter: columnFilter,
      search: searchQuery,
      isFilterRequest: true,
    });
  };

  const visibleCellChanges = diffData
    ? requiresServerFiltering
      ? diffData.cell_changes
      : filterDiffCellChanges(diffData.cell_changes, searchQuery, columnFilter)
    : [];

  const hasNextPage = Boolean(
    diffData && diffData.offset + diffData.returned_cell_changes < diffData.filtered_cell_changes
  );

  const modifiedColumnEntries = diffData
    ? Object.entries(diffData.per_column_change_counts).sort((a, b) => b[1] - a[1])
    : [];
  const entityLabel = diffData?.key_columns ? 'Rows' : 'Subjects';
  const keyLabel = diffData?.key_columns ? 'Composite Keys' : 'Subject IDs';

  const formatColBadge = (col: string): string => {
    const label = diffData?.column_labels?.[col];
    return label ? `${col} (${label})` : col;
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Compare Dataset Versions"
      data-testid="compare-versions-modal"
    >
      <div
        className="absolute inset-0 bg-black/50 backdrop-blur-xs"
        onClick={onClose}
      />

      <div className="relative bg-white rounded-xl shadow-2xl border border-border w-full max-w-5xl max-h-[90vh] flex flex-col overflow-hidden">
        {/* Header */}
        <div className="px-6 py-4 border-b border-border flex items-center justify-between gap-4 bg-white flex-shrink-0">
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-9 h-9 rounded-lg bg-blue-50 border border-blue-200 flex items-center justify-center flex-shrink-0">
              <GitCompareArrows className="w-5 h-5 text-blue-600" />
            </div>
            <div className="min-w-0">
              <h2 className="text-base font-semibold text-foreground truncate">
                Compare Dataset Lock Versions (Single-Column Unique PK v1)
              </h2>
              <p className="text-xs text-muted truncate">
                Vectorized index-aligned comparison with strict NaN-equivalence
              </p>
            </div>
          </div>

          <button
            type="button"
            onClick={onClose}
            aria-label="Close version comparison modal"
            className="p-1.5 rounded-lg text-muted hover:text-foreground hover:bg-surface transition-colors cursor-pointer"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        {/* Version & PK Controls */}
        <div className="px-6 py-3.5 bg-surface border-b border-border flex flex-wrap items-end gap-3 flex-shrink-0">
          <div className="flex-1 min-w-[180px]">
            <label
              htmlFor="diff-base-select"
              className="block text-[11px] font-semibold text-muted uppercase tracking-wide mb-1"
            >
              Base Version (Older)
            </label>
            <select
              id="diff-base-select"
              value={baseDatasetId}
              onChange={(e) => {
                discardComparison();
                setBaseDatasetId(e.target.value);
              }}
              className="w-full h-8 px-2.5 bg-white border border-border rounded-md text-xs text-foreground focus:outline-none focus:border-primary"
            >
              <option value="">Select base version...</option>
              {selectableDatasets.map((ds) => (
                <option key={ds.id} value={ds.id}>
                  {ds.name}
                  {ds.version_name || ds.crf_version
                    ? ` (${ds.version_name || ds.crf_version})`
                    : ''}
                </option>
              ))}
            </select>
          </div>

          <div className="pb-1.5 text-muted hidden sm:block">
            <ArrowRight className="w-4 h-4" />
          </div>

          <div className="flex-1 min-w-[180px]">
            <label
              htmlFor="diff-target-select"
              className="block text-[11px] font-semibold text-muted uppercase tracking-wide mb-1"
            >
              Target Version (Newer)
            </label>
            <select
              id="diff-target-select"
              value={targetDatasetId}
              onChange={(e) => {
                discardComparison();
                setTargetDatasetId(e.target.value);
              }}
              className="w-full h-8 px-2.5 bg-white border border-border rounded-md text-xs text-foreground focus:outline-none focus:border-primary"
            >
              <option value="">Select target version...</option>
              {selectableDatasets.map((ds) => (
                <option key={ds.id} value={ds.id}>
                  {ds.name}
                  {ds.version_name || ds.crf_version
                    ? ` (${ds.version_name || ds.crf_version})`
                    : ''}
                </option>
              ))}
            </select>
          </div>

          <div className="w-32">
            <label htmlFor="diff-key-mode" className="block text-[11px] font-semibold text-muted uppercase tracking-wide mb-1">Key mode</label>
            <select id="diff-key-mode" value={keyMode} onChange={(e) => {
              discardComparison();
              setKeyMode(e.target.value as 'single' | 'composite');
            }}
              className="w-full h-8 px-2.5 bg-white border border-border rounded-md text-xs text-foreground">
              <option value="single">Single column</option>
              <option value="composite">Composite key</option>
            </select>
          </div>
          {keyMode === 'single' ? <div className="w-48">
            <label
              htmlFor="diff-pk-input"
              className="block text-[11px] font-semibold text-muted uppercase tracking-wide mb-1"
            >
              Primary Key (Optional)
            </label>
            <input
              id="diff-pk-input"
              type="text"
              value={keyColumnInput}
              onChange={(e) => {
                discardComparison();
                setKeyColumnInput(e.target.value);
              }}
              placeholder="Auto (SUBJID / Codebook)"
              className="w-full h-8 px-2.5 bg-white border border-border rounded-md text-xs font-mono text-foreground placeholder:text-muted focus:outline-none focus:border-primary"
            />
          </div> : <div className="flex gap-2 items-end" data-testid="diff-composite-key-fields">
            {compositeKeyInputs.map((value, index) => <div key={index} className="w-28">
              <label htmlFor={`diff-key-part-${index}`} className="block text-[11px] font-semibold text-muted uppercase tracking-wide mb-1">
                Key {index + 1}{index === 2 ? ' (optional)' : ''}
              </label>
              <input id={`diff-key-part-${index}`} value={value} onChange={(e) => {
                discardComparison();
                setCompositeKeyInputs((current) => current.map((part, i) => i === index ? e.target.value : part));
              }}
                placeholder={index === 0 ? 'SUBJID' : index === 1 ? 'VISIT' : 'AESEQ'}
                className="w-full h-8 px-2.5 bg-white border border-border rounded-md text-xs font-mono text-foreground" />
            </div>)}
          </div>}

          <button
            type="button"
            data-testid="diff-compare-btn"
            onClick={handleRunCompare}
            disabled={loading || !baseDatasetId || !targetDatasetId || (keyMode === 'composite' && !compositeKeyValid)}
            className="h-8 px-3.5 rounded-md bg-primary text-white text-xs font-medium hover:opacity-90 disabled:opacity-50 inline-flex items-center gap-1.5 transition-opacity cursor-pointer"
          >
            {loading ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <RefreshCw className="w-3.5 h-3.5" />
            )}
            <span>Compare</span>
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-6 space-y-5">
          {awaitingCompare && !fullCompareLoading && !diffData && !diagnosticError && (
            <p data-testid="diff-awaiting-compare" className="text-sm text-muted">
              {keyMode === 'composite' && !compositeKeyValid
                ? 'Enter two or three distinct key columns, then click Compare.'
                : 'Selection changed. Click Compare to view the updated diff.'}
            </p>
          )}
          {fullCompareLoading && (
            <div className="py-16 flex flex-col items-center justify-center text-muted">
              <Loader2 className="w-7 h-7 animate-spin text-primary mb-3" />
              <p className="text-sm">Computing vectorized version diff...</p>
            </div>
          )}

          {/* Defensive 400/422 Diagnostic Card */}
          {!fullCompareLoading && diagnosticError && (
            <div
              role="alert"
              data-testid="diff-error-diagnostic"
              className="p-4 rounded-xl bg-red-50 border border-red-200 text-red-900 space-y-2.5"
            >
              <div className="flex items-start gap-2.5">
                <AlertCircle className="w-5 h-5 text-red-600 flex-shrink-0 mt-0.5" />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-semibold">
                      Version Diff Validation Diagnostic
                    </span>
                    {diagnosticError.code && (
                      <span className="px-2 py-0.5 rounded bg-red-100 border border-red-300 text-[11px] font-mono font-semibold text-red-800">
                        {diagnosticError.code}
                      </span>
                    )}
                    {diagnosticError.status && (
                      <span className="text-[11px] font-mono text-red-700">
                        HTTP {diagnosticError.status}
                      </span>
                    )}
                  </div>
                  <p className="text-xs text-red-800 mt-1 break-words">
                    {diagnosticError.message}
                  </p>
                </div>
              </div>

              <div className="pl-7 flex flex-wrap gap-2 text-xs">
                {diagnosticError.duplicateKeyCount !== null && (
                  <span className="px-2 py-1 rounded bg-white border border-red-200 font-mono text-red-800">
                    Duplicate distinct keys: {diagnosticError.duplicateKeyCount}
                    {diagnosticError.maxOccurrences !== null
                      ? ` (max ${diagnosticError.maxOccurrences} rows/key)`
                      : ''}
                  </span>
                )}
                {(diagnosticError.oldNullOrBlankCount !== null ||
                  diagnosticError.newNullOrBlankCount !== null) && (
                  <span className="px-2 py-1 rounded bg-white border border-red-200 font-mono text-red-800">
                    Null/blank keys: base={diagnosticError.oldNullOrBlankCount ?? 0}, target=
                    {diagnosticError.newNullOrBlankCount ?? 0}
                  </span>
                )}
                {diagnosticError.candidateExtraColumns.length > 0 && (
                  <span className="px-2 py-1 rounded bg-white border border-red-200 text-red-800">
                    Candidate distinguishing columns:{' '}
                    <code className="font-mono">
                      {diagnosticError.candidateExtraColumns.join(', ')}
                    </code>
                  </span>
                )}
                {diagnosticError.availableSharedColumns.length > 0 && (
                  <span className="px-2 py-1 rounded bg-white border border-red-200 text-red-800">
                    Shared columns:{' '}
                    <code className="font-mono">
                      {diagnosticError.availableSharedColumns.join(', ')}
                    </code>
                  </span>
                )}
                {diagnosticError.missingOldColumns.length > 0 && (
                  <span className="px-2 py-1 rounded bg-white border border-red-200 text-red-800">
                    Base missing columns: <code className="font-mono">{diagnosticError.missingOldColumns.join(', ')}</code>
                  </span>
                )}
                {diagnosticError.missingNewColumns.length > 0 && (
                  <span className="px-2 py-1 rounded bg-white border border-red-200 text-red-800">
                    Target missing columns: <code className="font-mono">{diagnosticError.missingNewColumns.join(', ')}</code>
                  </span>
                )}
              </div>
            </div>
          )}

          {/* Rich Diff Summary & Cell Table */}
          {!fullCompareLoading && diffData && (
            <>
              {/* Subject KPI Cards */}
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                <div
                  data-testid="diff-kpi-added"
                  className="p-3.5 rounded-lg bg-emerald-50/70 border border-emerald-200"
                >
                  <div className="text-xs font-medium text-emerald-800">+ Added {entityLabel}</div>
                  <div className="text-2xl font-bold text-emerald-700 mt-1">
                    +{diffData.added_subjects.toLocaleString()}
                  </div>
                </div>

                <div
                  data-testid="diff-kpi-removed"
                  className="p-3.5 rounded-lg bg-rose-50/70 border border-rose-200"
                >
                  <div className="text-xs font-medium text-rose-800">- Removed {entityLabel}</div>
                  <div className="text-2xl font-bold text-rose-700 mt-1">
                    -{diffData.removed_subjects.toLocaleString()}
                  </div>
                </div>

                <div
                  data-testid="diff-kpi-modified"
                  className="p-3.5 rounded-lg bg-amber-50/70 border border-amber-200"
                >
                  <div className="text-xs font-medium text-amber-800">~ Modified {entityLabel}</div>
                  <div className="text-2xl font-bold text-amber-700 mt-1">
                    ~{diffData.modified_subjects.toLocaleString()}
                  </div>
                  <div className="text-[11px] text-amber-700 mt-0.5">
                    {diffData.total_cell_changes.toLocaleString()} cells changed
                  </div>
                </div>

                <div
                  data-testid="diff-kpi-unchanged"
                  className="p-3.5 rounded-lg bg-slate-50 border border-slate-200"
                >
                  <div className="text-xs font-medium text-slate-700">= Unchanged {entityLabel}</div>
                  <div className="text-2xl font-bold text-slate-800 mt-1">
                    {diffData.unchanged_subjects.toLocaleString()}
                  </div>
                  <div className="text-[11px] text-slate-500 mt-0.5">
                    Rows: {diffData.old_row_count.toLocaleString()} →{' '}
                    {diffData.new_row_count.toLocaleString()} ({diffData.elapsed_ms} ms)
                  </div>
                </div>
              </div>

              {/* Schema & Primary Key Strip */}
              <div className="p-3.5 rounded-lg bg-surface border border-border space-y-2.5 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-blue-50 border border-blue-200 text-blue-800 font-mono font-medium">
                      <KeyRound className="w-3 h-3" />
                      PK: {diffData.key_column}
                      {diffData.key_column_label ? ` (${diffData.key_column_label})` : ''}
                    </span>
                    <span className="inline-flex items-center gap-1 text-muted">
                      <Columns3 className="w-3.5 h-3.5" />
                      Columns: {diffData.old_column_count} → {diffData.new_column_count} (
                      {diffData.common_columns.length} shared)
                    </span>
                  </div>

                  {(diffData.added_subject_ids.length > 0 ||
                    diffData.removed_subject_ids.length > 0) && (
                    <button
                      type="button"
                      onClick={() => setShowSubjectLists((v) => !v)}
                      className="text-xs text-primary hover:underline font-medium cursor-pointer"
                    >
                      {showSubjectLists
                        ? `Hide Added/Removed ${keyLabel}`
                        : `Show Added/Removed ${keyLabel}`}
                    </button>
                  )}
                </div>

                {(diffData.added_columns.length > 0 || diffData.removed_columns.length > 0) && (
                  <div className="flex flex-wrap items-center gap-1.5 pt-1 border-t border-border/70">
                    {diffData.added_columns.map((col) => (
                      <span
                        key={`add-${col}`}
                        data-testid={`added-col-${col}`}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-emerald-50 border border-emerald-200 text-emerald-800 font-mono text-[11px]"
                      >
                        <Plus className="w-3 h-3" />
                        {formatColBadge(col)}
                      </span>
                    ))}
                    {diffData.removed_columns.map((col) => (
                      <span
                        key={`rem-${col}`}
                        data-testid={`removed-col-${col}`}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-rose-50 border border-rose-200 text-rose-800 font-mono text-[11px]"
                      >
                        <Minus className="w-3 h-3" />
                        {formatColBadge(col)}
                      </span>
                    ))}
                  </div>
                )}

                {showSubjectLists && (
                  <div className="pt-2 border-t border-border/70 grid grid-cols-1 sm:grid-cols-2 gap-3">
                    {diffData.added_subject_ids.length > 0 && (
                      <div>
                        <div className="font-semibold text-emerald-800 mb-1">
                          Added {keyLabel} ({diffData.added_subjects})
                        </div>
                        <div className="max-h-24 overflow-y-auto font-mono text-[11px] bg-white p-2 rounded border border-emerald-200 text-emerald-900 break-all">
                          {diffData.added_subject_ids.slice(0, 100).join(', ')}
                          {diffData.added_subject_ids.length > 100 ? ' ...' : ''}
                        </div>
                      </div>
                    )}
                    {diffData.removed_subject_ids.length > 0 && (
                      <div>
                        <div className="font-semibold text-rose-800 mb-1">
                          Removed {keyLabel} ({diffData.removed_subjects})
                        </div>
                        <div className="max-h-24 overflow-y-auto font-mono text-[11px] bg-white p-2 rounded border border-rose-200 text-rose-900 break-all">
                          {diffData.removed_subject_ids.slice(0, 100).join(', ')}
                          {diffData.removed_subject_ids.length > 100 ? ' ...' : ''}
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>

              {/* Search & Column Filter Toolbar */}
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="relative flex-1 min-w-[220px]">
                  <Search className="w-3.5 h-3.5 text-muted absolute left-3 top-1/2 -translate-y-1/2" />
                  <input
                    type="text"
                    value={searchQuery}
                    onChange={(e) => handleSearchChange(e.target.value)}
                    onKeyDown={handleSearchKeyDown}
                    placeholder={diffData.key_columns
                      ? 'Filter changed cells by composite key, column, Chinese label, or value...'
                      : 'Filter changed cells by SUBJID, column, Chinese label, or value...'}
                    aria-label="Search changed cells"
                    className="w-full h-8 pl-8 pr-3 bg-white border border-border rounded-md text-xs text-foreground placeholder:text-muted focus:outline-none focus:border-primary"
                  />
                </div>

                <select
                  aria-label="Filter by modified column"
                  value={columnFilter}
                  onChange={(e) => handleColumnFilterChange(e.target.value)}
                  className="h-8 px-2.5 bg-white border border-border rounded-md text-xs text-foreground focus:outline-none focus:border-primary"
                >
                  <option value="">
                    All modified columns ({modifiedColumnEntries.length})
                  </option>
                  {modifiedColumnEntries.map(([col, cnt]) => (
                    <option key={col} value={col}>
                      {formatColBadge(col)} ({cnt})
                    </option>
                  ))}
                </select>
              </div>

              {/* Cell-Level Changes Table */}
              {filterPending ? (
                <div
                  data-testid="diff-filter-pending"
                  aria-busy="true"
                  className="py-10 flex items-center justify-center gap-2 border border-dashed border-border rounded-lg text-xs text-muted"
                >
                  <Loader2 className="w-4 h-4 animate-spin text-primary" />
                  <span>Updating filtered cell changes...</span>
                </div>
              ) : diffData.total_cell_changes === 0 ? (
                <div className="py-10 text-center border border-dashed border-border rounded-lg text-xs text-muted">
                  No cell-level value modifications across shared subjects and columns.
                </div>
              ) : visibleCellChanges.length === 0 ? (
                <div className="py-10 text-center border border-dashed border-border rounded-lg text-xs text-muted">
                  No cell changes match your current filter (0 of{' '}
                  {diffData.total_cell_changes.toLocaleString()} total modified cells).
                </div>
              ) : (
                <div className="border border-border rounded-lg overflow-hidden">
                  <div className="max-h-80 overflow-y-auto">
                    <table
                      className="w-full text-xs text-left border-collapse"
                      data-testid="diff-cell-table"
                    >
                      <thead className="bg-surface border-b border-border sticky top-0">
                        <tr>
                          <th className="px-3.5 py-2.5 font-semibold text-muted">
                            {diffData.key_column}
                          </th>
                          <th className="px-3.5 py-2.5 font-semibold text-muted">
                            Variable
                          </th>
                          <th className="px-3.5 py-2.5 font-semibold text-muted">
                            Old Value → New Value
                          </th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-border bg-white">
                        {visibleCellChanges.map((change, idx) => {
                          const formattedOld = formatDiffCellValue(change.old_value);
                          const formattedNew = formatDiffCellValue(change.new_value);
                          return (
                            <tr
                              key={`${change.subject_id}:${change.column}:${idx}`}
                              className="hover:bg-surface/60"
                            >
                              <td className="px-3.5 py-2 font-mono font-medium text-foreground whitespace-nowrap">
                                {change.subject_id}
                              </td>
                              <td className="px-3.5 py-2 whitespace-nowrap">
                                <span className="font-mono font-medium text-foreground">
                                  {change.column}
                                </span>
                                {change.column_label && (
                                  <span className="ml-1.5 text-muted">
                                    ({change.column_label})
                                  </span>
                                )}
                              </td>
                              <td className="px-3.5 py-2">
                                <div className="inline-flex flex-wrap items-center gap-2 font-mono">
                                  <span
                                    className={`px-1.5 py-0.5 rounded ${
                                      formattedOld.isNull
                                        ? 'bg-gray-100 text-gray-500 italic'
                                        : 'bg-rose-50 text-rose-800 line-through'
                                    }`}
                                  >
                                    {formattedOld.text}
                                  </span>
                                  <ArrowRight className="w-3.5 h-3.5 text-muted flex-shrink-0" />
                                  <span
                                    className={`px-1.5 py-0.5 rounded font-medium ${
                                      formattedNew.isNull
                                        ? 'bg-gray-100 text-gray-500 italic'
                                        : 'bg-emerald-50 text-emerald-800'
                                    }`}
                                  >
                                    {formattedNew.text}
                                  </span>
                                </div>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>

                  {/* Pagination Footer */}
                  <div
                    className="px-4 py-2.5 bg-surface border-t border-border flex items-center justify-between text-xs text-muted"
                    data-testid="diff-pagination-footer"
                  >
                    <span>
                      {diffData.filtered_cell_changes !== diffData.total_cell_changes ? (
                        <>
                          Showing{' '}
                          {visibleCellChanges.length > 0
                            ? `${(diffData.offset + 1).toLocaleString()}–${(
                                diffData.offset + visibleCellChanges.length
                              ).toLocaleString()}`
                            : '0'}{' '}
                          of {diffData.filtered_cell_changes.toLocaleString()} matching (
                          {diffData.total_cell_changes.toLocaleString()} total) modified cells
                        </>
                      ) : diffData.truncated || diffData.offset > 0 ? (
                        <>
                          Showing{' '}
                          {visibleCellChanges.length > 0
                            ? `${(diffData.offset + 1).toLocaleString()}–${(
                                diffData.offset + visibleCellChanges.length
                              ).toLocaleString()}`
                            : '0'}{' '}
                          of {diffData.total_cell_changes.toLocaleString()} total modified cells
                          (paginated)
                        </>
                      ) : (
                        <>
                          Showing {visibleCellChanges.length.toLocaleString()} of{' '}
                          {diffData.total_cell_changes.toLocaleString()} total modified cells
                        </>
                      )}
                    </span>

                    {(pageOffset > 0 || diffData.offset > 0 || hasNextPage) && (
                      <div className="inline-flex items-center gap-2">
                        <button
                          type="button"
                          disabled={(pageOffset === 0 && diffData.offset === 0) || loading}
                          onClick={() =>
                            handlePageChange(Math.max(0, diffData.offset - PAGE_LIMIT))
                          }
                          className="px-2 py-1 rounded border border-border bg-white text-foreground disabled:opacity-40 inline-flex items-center gap-1 cursor-pointer"
                        >
                          <ChevronLeft className="w-3.5 h-3.5" />
                          Prev
                        </button>
                        <button
                          type="button"
                          disabled={!hasNextPage || loading}
                          onClick={() => handlePageChange(diffData.offset + PAGE_LIMIT)}
                          className="px-2 py-1 rounded border border-border bg-white text-foreground disabled:opacity-40 inline-flex items-center gap-1 cursor-pointer"
                        >
                          Next
                          <ChevronRight className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    )}
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
