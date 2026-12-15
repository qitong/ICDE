import {
  Database,
  FunctionSquare,
  AlertTriangle,
  AlertCircle,
  CheckCircle2,
  Calendar,
  GitCompareArrows,
  Hash,
  Loader2,
  RefreshCw,
  User,
  FileCode,
  Clock,
  X,
} from 'lucide-react';
import type {
  Dataset,
  LineageGraphEdge,
  LineageGraphNode,
  Script,
} from '../../types';
import { resolveDatasetLockedScriptLabel } from '../../utils/scriptRevisions';
import { getScriptExtension } from '../../utils/treeFilter';
import {
  canCompareDatasetVersions,
  type StructuredDiffDiagnostic,
} from '../../utils/versionDiffStale';

interface DatasetMetaPanelProps {
  dataset: Dataset | null;
  datasets?: Dataset[];
  scripts?: Script[];
  lineageNodes?: LineageGraphNode[];
  lineageEdges?: LineageGraphEdge[];
  loading?: boolean;
  onOpenCompareVersions?: () => void;
  onReDerive?: (options?: { cascadeUpstream?: boolean }) => Promise<void> | void;
  reDeriveLoading?: boolean;
  reDeriveError?: StructuredDiffDiagnostic | null;
  reDeriveSuccessMessage?: string | null;
  onDismissReDeriveFeedback?: () => void;
}

export function DatasetMetaPanel({
  dataset,
  datasets = [],
  scripts = [],
  lineageNodes = [],
  lineageEdges = [],
  loading,
  onOpenCompareVersions,
  onReDerive,
  reDeriveLoading = false,
  reDeriveError = null,
  reDeriveSuccessMessage = null,
  onDismissReDeriveFeedback,
}: DatasetMetaPanelProps) {
  if (loading) {
    return (
      <div className="h-full bg-white border-l border-border p-6">
        <div className="animate-pulse space-y-4">
          <div className="h-6 bg-gray-200 rounded w-3/4" />
          <div className="h-4 bg-gray-200 rounded w-1/2" />
          <div className="space-y-3 mt-6">
            {[...Array(6)].map((_, i) => (
              <div key={i} className="h-4 bg-gray-200 rounded" />
            ))}
          </div>
        </div>
      </div>
    );
  }

  if (!dataset) {
    return (
      <div className="h-full bg-white border-l border-border p-6 flex items-center justify-center">
        <p className="text-muted text-sm">Select a dataset node to view details</p>
      </div>
    );
  }

  const isRaw = dataset.type === 'RAW';
  const formatDate = (dateString: string) => {
    return new Date(dateString).toLocaleDateString('en-US', {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  };

  const formatSize = (bytes: number) => {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  };

  const resolveDatasetName = (id: string | null | undefined): string | null => {
    if (!id) return null;
    const found = datasets.find((d) => d.id === id);
    if (found) return found.name;
    const graphNode = lineageNodes.find((n) => n.id === id);
    if (graphNode) return graphNode.name;
    return `${id.slice(0, 8)}...`;
  };

  const resolveScriptName = (id: string | null | undefined): string | null => {
    if (!id) return null;
    const found = scripts.find((s) => s.id === id);
    if (found) {
      const ext = getScriptExtension(found.language);
      return found.name.toLowerCase().endsWith(ext.toLowerCase())
        ? found.name
        : `${found.name}${ext}`;
    }
    const nodeWithScript = lineageNodes.find((n) => n.script_id === id && n.script_name);
    if (nodeWithScript?.script_name) return nodeWithScript.script_name;
    const edgeWithScript = lineageEdges.find((e) => e.script_id === id && e.script_name);
    if (edgeWithScript?.script_name) return edgeWithScript.script_name;
    return `${id.slice(0, 8)}...`;
  };

  // Collect all read-only upstream derivation sources (supporting dual-parent convergence)
  const incomingDerivedEdges = lineageEdges.filter(
    (e) => e.target_id === dataset.id && e.relationship === 'derived_from'
  );
  const derivedSourceNames: string[] = [];
  if (dataset.source_dataset_id) {
    const primaryName = resolveDatasetName(dataset.source_dataset_id);
    if (primaryName) derivedSourceNames.push(primaryName);
  }
  for (const edge of incomingDerivedEdges) {
    const name = resolveDatasetName(edge.source_id);
    if (name && !derivedSourceNames.includes(name)) {
      derivedSourceNames.push(name);
    }
  }

  const versionParentName = resolveDatasetName(dataset.parent_dataset_id);
  const effectiveScriptId =
    dataset.script_id ??
    incomingDerivedEdges.find((e) => e.script_id)?.script_id ??
    null;
  const scriptDisplayName = resolveScriptName(effectiveScriptId);
  const lockedScriptLabel = resolveDatasetLockedScriptLabel(dataset.id, lineageEdges);
  const hasUpstream = Boolean(versionParentName || derivedSourceNames.length > 0);
  const showCompareVersions =
    Boolean(onOpenCompareVersions) &&
    canCompareDatasetVersions(dataset, datasets, lineageEdges);
  const canTriggerReDerive = !isRaw && Boolean(onReDerive);

  return (
    <div className="h-full bg-white border-l border-border overflow-y-auto">
      {/* Header */}
      <div className="p-6 border-b border-border">
        <div className="flex items-center gap-3 mb-2">
          <div
            className={`w-10 h-10 rounded-lg flex items-center justify-center flex-shrink-0 ${
              isRaw ? 'bg-blue-50' : 'bg-orange-50'
            }`}
          >
            {isRaw ? (
              <Database className="w-5 h-5 text-blue-500" />
            ) : (
              <FunctionSquare className="w-5 h-5 text-orange-500" />
            )}
          </div>
          <div className="min-w-0 flex-1">
            <h2 className="font-semibold text-primary text-base break-all">
              {dataset.name}
            </h2>
            <div className="flex flex-wrap items-center gap-1.5 mt-1">
              <span
                className={`text-xs font-medium px-2 py-0.5 rounded inline-block ${
                  isRaw
                    ? 'bg-blue-100 text-blue-700'
                    : 'bg-orange-100 text-orange-700'
                }`}
              >
                {dataset.type}
              </span>
              {dataset.is_stale && (
                <span
                  data-testid="meta-stale-badge"
                  title={dataset.stale_reason || 'Dataset is stale — upstream version updated'}
                  className="inline-flex items-center gap-1 text-xs font-semibold px-2 py-0.5 rounded bg-amber-100 text-amber-800 border border-amber-300"
                >
                  <AlertTriangle className="w-3 h-3 text-amber-700" />
                  Stale
                </span>
              )}
            </div>
          </div>
        </div>
        {dataset.description && (
          <p className="text-sm text-muted mt-3">{dataset.description}</p>
        )}

        {showCompareVersions && (
          <div className="mt-4">
            <button
              type="button"
              data-testid="compare-versions-btn"
              onClick={onOpenCompareVersions}
              className="w-full h-8 px-3 rounded-lg bg-blue-50 hover:bg-blue-100 border border-blue-200 text-blue-800 text-xs font-medium inline-flex items-center justify-center gap-1.5 transition-colors cursor-pointer"
            >
              <GitCompareArrows className="w-3.5 h-3.5" />
              <span>Compare Versions</span>
            </button>
          </div>
        )}
      </div>

      {/* Re-derive Success Banner */}
      {reDeriveSuccessMessage && (
        <div
          role="status"
          data-testid="rederive-success-banner"
          className="mx-6 mt-4 p-3 bg-emerald-50 border border-emerald-200 rounded-lg text-emerald-800 text-xs flex items-start justify-between gap-2"
        >
          <div className="flex items-start gap-2">
            <CheckCircle2 className="w-4 h-4 text-emerald-600 flex-shrink-0 mt-0.5" />
            <span>{reDeriveSuccessMessage}</span>
          </div>
          {onDismissReDeriveFeedback && (
            <button
              type="button"
              onClick={onDismissReDeriveFeedback}
              aria-label="Dismiss re-derive success message"
              className="text-emerald-600 hover:text-emerald-800 cursor-pointer"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          )}
        </div>
      )}

      {/* Re-derive Error Diagnostic Banner */}
      {reDeriveError && (
        <div
          role="alert"
          data-testid="rederive-error-banner"
          className="mx-6 mt-4 p-3 bg-red-50 border border-red-200 rounded-lg text-red-900 text-xs space-y-2"
        >
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-start gap-2 min-w-0">
              <AlertCircle className="w-4 h-4 text-red-600 flex-shrink-0 mt-0.5" />
              <div className="min-w-0">
                {reDeriveError.code && (
                  <span className="inline-block px-1.5 py-0.5 rounded bg-red-100 border border-red-300 font-mono text-[10px] font-semibold text-red-800 mb-1">
                    {reDeriveError.code}
                  </span>
                )}
                <p className="break-words text-red-800">{reDeriveError.message}</p>
              </div>
            </div>
            {onDismissReDeriveFeedback && (
              <button
                type="button"
                onClick={onDismissReDeriveFeedback}
                aria-label="Dismiss re-derive error"
                className="text-red-500 hover:text-red-700 cursor-pointer"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            )}
          </div>

          {reDeriveError.isUpstreamStale && onReDerive && (
            <button
              type="button"
              data-testid="cascade-rederive-btn"
              disabled={reDeriveLoading}
              onClick={() => void onReDerive({ cascadeUpstream: true })}
              className="w-full h-7 px-2.5 rounded bg-red-600 hover:bg-red-700 disabled:opacity-50 text-white text-[11px] font-medium inline-flex items-center justify-center gap-1.5 transition-colors cursor-pointer"
            >
              {reDeriveLoading ? (
                <Loader2 className="w-3 h-3 animate-spin" />
              ) : (
                <RefreshCw className="w-3 h-3" />
              )}
              <span>Cascade Re-derive Upstream & This Dataset</span>
            </button>
          )}
        </div>
      )}

      {/* Yellow Stale Warning & One-Click Re-derive */}
      {dataset.is_stale && (
        <div
          data-testid="meta-stale-alert"
          className="mx-6 mt-4 p-3.5 bg-amber-50 border border-amber-300 rounded-lg space-y-3"
        >
          <div>
            <div className="flex items-center gap-2 text-amber-800">
              <AlertTriangle className="w-4 h-4 text-amber-600 flex-shrink-0" />
              <span className="text-sm font-semibold">Dataset is Stale</span>
            </div>
            {dataset.stale_reason && (
              <p className="text-xs text-amber-700 mt-1 ml-6 break-words">
                {dataset.stale_reason}
              </p>
            )}
          </div>

          {canTriggerReDerive && (
            <button
              type="button"
              data-testid="rederive-dataset-btn"
              disabled={reDeriveLoading}
              onClick={() => void onReDerive?.({ cascadeUpstream: false })}
              className="w-full h-8 px-3 rounded-md bg-amber-600 hover:bg-amber-700 disabled:opacity-50 text-white text-xs font-medium inline-flex items-center justify-center gap-1.5 transition-colors cursor-pointer shadow-xs"
            >
              {reDeriveLoading ? (
                <>
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  <span>Re-deriving...</span>
                </>
              ) : (
                <>
                  <RefreshCw className="w-3.5 h-3.5" />
                  <span>Re-derive from Latest Upstream</span>
                </>
              )}
            </button>
          )}
        </div>
      )}

      {/* Basic Info Section */}
      <div className="p-6 border-b border-border">
        <h3 className="text-xs font-semibold text-muted uppercase tracking-wider mb-4">
          Basic Information
        </h3>
        <dl className="space-y-3">
          {(dataset.crf_version || dataset.version_name) && (
            <div className="flex items-center justify-between gap-2">
              <dt className="text-sm text-muted flex items-center gap-2">
                <Hash className="w-4 h-4" />
                Version
              </dt>
              <dd className="text-sm font-medium">
                {dataset.crf_version || dataset.version_name}
              </dd>
            </div>
          )}
          {dataset.patient_id_column && (
            <div className="flex items-center justify-between gap-2">
              <dt className="text-sm text-muted flex items-center gap-2">
                <User className="w-4 h-4" />
                Patient ID Column
              </dt>
              <dd className="text-sm font-medium font-mono">{dataset.patient_id_column}</dd>
            </div>
          )}
        </dl>
      </div>

      {/* Statistics Section */}
      <div className="p-6 border-b border-border">
        <h3 className="text-xs font-semibold text-muted uppercase tracking-wider mb-4">
          Statistics
        </h3>
        <dl className="space-y-3">
          <div className="flex items-center justify-between">
            <dt className="text-sm text-muted">Rows</dt>
            <dd className="text-sm font-medium">
              {dataset.row_count?.toLocaleString() ?? 'N/A'}
            </dd>
          </div>
          <div className="flex items-center justify-between">
            <dt className="text-sm text-muted">Columns</dt>
            <dd className="text-sm font-medium">
              {dataset.column_count?.toLocaleString() ?? 'N/A'}
            </dd>
          </div>
          <div className="flex items-center justify-between">
            <dt className="text-sm text-muted">Files</dt>
            <dd className="text-sm font-medium">{dataset.file_count}</dd>
          </div>
          <div className="flex items-center justify-between">
            <dt className="text-sm text-muted">Total Size</dt>
            <dd className="text-sm font-medium">{formatSize(dataset.total_size)}</dd>
          </div>
        </dl>
      </div>

      {/* Read-Only Lineage Section */}
      <div className="p-6 border-b border-border">
        <h3 className="text-xs font-semibold text-muted uppercase tracking-wider mb-4">
          Lineage (Read-Only)
        </h3>
        <dl className="space-y-3">
          {versionParentName && (
            <div className="flex flex-col gap-1">
              <dt className="text-xs text-muted">Version Parent</dt>
              <dd className="text-xs font-medium font-mono bg-blue-50 text-blue-800 px-2 py-1 rounded break-all">
                {versionParentName}
              </dd>
            </div>
          )}
          {derivedSourceNames.length > 0 && (
            <div className="flex flex-col gap-1">
              <dt className="text-xs text-muted">
                {derivedSourceNames.length > 1 ? 'Source Datasets' : 'Source Dataset'}
              </dt>
              <dd className="flex flex-col gap-1">
                {derivedSourceNames.map((srcName) => (
                  <span
                    key={srcName}
                    className="text-xs font-medium font-mono bg-orange-50 text-orange-800 px-2 py-1 rounded break-all"
                  >
                    {srcName}
                  </span>
                ))}
              </dd>
            </div>
          )}
          {(scriptDisplayName || lockedScriptLabel) && (
            <div className="flex flex-col gap-1">
              <dt className="text-xs text-muted flex items-center gap-1.5">
                <FileCode className="w-3.5 h-3.5" />
                Transformation Script
              </dt>
              {scriptDisplayName && (
                <dd className="text-xs font-medium font-mono bg-surface text-foreground px-2 py-1 rounded break-all">
                  {scriptDisplayName}
                </dd>
              )}
              {lockedScriptLabel && (
                <dd
                  data-testid="locked-script-revision-badge"
                  className="text-[11px] font-mono bg-emerald-50 text-emerald-800 border border-emerald-200 px-2 py-0.5 rounded break-all"
                >
                  {lockedScriptLabel}
                </dd>
              )}
            </div>
          )}
          {!hasUpstream && (
            <p className="text-sm text-muted italic">No upstream lineage</p>
          )}
        </dl>

        {!dataset.is_stale && canTriggerReDerive && Boolean(effectiveScriptId) && (
          <div className="mt-4 pt-3 border-t border-border/70">
            <button
              type="button"
              data-testid="rederive-dataset-btn"
              disabled={reDeriveLoading}
              onClick={() => void onReDerive?.({ cascadeUpstream: false })}
              className="w-full h-8 px-3 rounded-md bg-surface hover:bg-gray-100 border border-border text-foreground text-xs font-medium inline-flex items-center justify-center gap-1.5 transition-colors cursor-pointer disabled:opacity-50"
            >
              {reDeriveLoading ? (
                <>
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  <span>Re-deriving...</span>
                </>
              ) : (
                <>
                  <RefreshCw className="w-3.5 h-3.5 text-muted" />
                  <span>Re-derive</span>
                </>
              )}
            </button>
          </div>
        )}
      </div>

      {/* Timestamps Section */}
      <div className="p-6">
        <h3 className="text-xs font-semibold text-muted uppercase tracking-wider mb-4">
          Timestamps
        </h3>
        <dl className="space-y-3">
          <div className="flex items-center justify-between">
            <dt className="text-sm text-muted flex items-center gap-2">
              <Calendar className="w-4 h-4" />
              Created
            </dt>
            <dd className="text-sm">{formatDate(dataset.created_at)}</dd>
          </div>
          <div className="flex items-center justify-between">
            <dt className="text-sm text-muted flex items-center gap-2">
              <Clock className="w-4 h-4" />
              Updated
            </dt>
            <dd className="text-sm">{formatDate(dataset.updated_at)}</dd>
          </div>
        </dl>
      </div>
    </div>
  );
}
