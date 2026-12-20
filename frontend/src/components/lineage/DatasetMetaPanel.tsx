import { useState } from 'react';
import {
  Database,
  FunctionSquare,
  AlertTriangle,
  AlertCircle,
  ArrowUpRight,
  CheckCircle2,
  Calendar,
  ExternalLink,
  FolderTree,
  GitCompareArrows,
  Hash,
  Link2,
  Link2Off,
  Loader2,
  Pencil,
  RefreshCw,
  Tag,
  User,
  FileCode,
  Clock,
  X,
} from 'lucide-react';
import type {
  Dataset,
  DatasetCatalogUpdateRequest,
  LineageGraphEdge,
  LineageGraphNode,
  RelatedDataset,
  Script,
} from '../../types';
import {
  buildDatasetCatalogPatchPayload,
  createCatalogDraftFromDataset,
  extractDatasetHeaderColumns,
  resolveCatalogStudyLabel,
  resolveCatalogVersionLabel,
  UNCATEGORIZED_STUDY_LABEL,
  DEFAULT_LOCK_VERSION_LABEL,
  type CatalogUpdateErrorDiagnostic,
  type DatasetCatalogDraft,
} from '../../utils/studyLockCatalog';
import {
  filterCandidateProjectScripts,
  filterCandidateUpstreamDatasets,
  formatScriptFilenameFromRecord,
  hasUpstreamRelationship,
  resolveUpstreamParents,
  resolveUpstreamScriptInfo,
  type EditableRelationshipType,
  type LineageRelationshipErrorDiagnostic,
} from '../../utils/lineageWritePath';
import { resolveDatasetLockedScriptLabel } from '../../utils/scriptRevisions';
import {
  canCompareDatasetVersions,
  type StructuredDiffDiagnostic,
} from '../../utils/versionDiffStale';

export interface RelationshipSubmitInput {
  relationshipType: 'none' | 'version' | 'derived';
  sourceDatasetId?: string | null;
  scriptId?: string | null;
}

interface DatasetMetaPanelProps {
  dataset: Dataset | null;
  datasets?: Dataset[];
  scripts?: Script[];
  lineageNodes?: LineageGraphNode[];
  lineageEdges?: LineageGraphEdge[];
  ancestors?: RelatedDataset[];
  deletedScriptIds?: ReadonlySet<string>;
  isReadOnlyDemoProject?: boolean;
  loading?: boolean;
  onJumpToDataset?: (datasetId: string) => void;
  onJumpToScript?: (scriptId: string) => Promise<void> | void;
  scriptJumpLoading?: boolean;
  onUpdateRelationship?: (input: RelationshipSubmitInput) => Promise<boolean | void> | void;
  relationshipLoading?: boolean;
  relationshipError?: LineageRelationshipErrorDiagnostic | null;
  relationshipSuccessMessage?: string | null;
  onDismissRelationshipFeedback?: () => void;
  onOpenCompareVersions?: () => void;
  onReDerive?: (options?: { cascadeUpstream?: boolean }) => Promise<void> | void;
  reDeriveLoading?: boolean;
  reDeriveError?: StructuredDiffDiagnostic | null;
  reDeriveSuccessMessage?: string | null;
  onDismissReDeriveFeedback?: () => void;
  previewColumns?: ReadonlyArray<{ name: string }> | null;
  onUpdateCatalog?: (payload: DatasetCatalogUpdateRequest) => Promise<boolean | void> | void;
  catalogUpdateLoading?: boolean;
  catalogUpdateError?: CatalogUpdateErrorDiagnostic | null;
  catalogUpdateSuccessMessage?: string | null;
  onDismissCatalogFeedback?: () => void;
}

export function DatasetMetaPanel({
  dataset,
  datasets = [],
  scripts = [],
  lineageNodes = [],
  lineageEdges = [],
  ancestors = [],
  deletedScriptIds,
  isReadOnlyDemoProject = false,
  loading,
  onJumpToDataset,
  onJumpToScript,
  scriptJumpLoading = false,
  onUpdateRelationship,
  relationshipLoading = false,
  relationshipError = null,
  relationshipSuccessMessage = null,
  onDismissRelationshipFeedback,
  onOpenCompareVersions,
  onReDerive,
  reDeriveLoading = false,
  reDeriveError = null,
  reDeriveSuccessMessage = null,
  onDismissReDeriveFeedback,
  previewColumns = null,
  onUpdateCatalog,
  catalogUpdateLoading = false,
  catalogUpdateError = null,
  catalogUpdateSuccessMessage = null,
  onDismissCatalogFeedback,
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

  const upstreamParents = resolveUpstreamParents({
    dataset,
    datasets,
    lineageNodes,
    lineageEdges,
    ancestors,
  });
  const versionParents = upstreamParents.filter((p) => p.relationship === 'VERSION_OF');
  const derivedParents = upstreamParents.filter((p) => p.relationship === 'DERIVED_FROM');

  const lockedScriptLabel = resolveDatasetLockedScriptLabel(dataset.id, lineageEdges);
  const scriptInfo = resolveUpstreamScriptInfo({
    dataset,
    scripts,
    lineageNodes,
    lineageEdges,
    deletedScriptIds,
    hasLockedProvenance: Boolean(lockedScriptLabel),
  });

  const hasUpstream =
    upstreamParents.length > 0 || hasUpstreamRelationship(dataset, lineageEdges);
  const candidateUpstreamDatasets = filterCandidateUpstreamDatasets(
    datasets,
    dataset.id,
    dataset.project_id
  );
  const candidateScripts = filterCandidateProjectScripts(scripts, dataset.project_id);

  const showCompareVersions =
    Boolean(onOpenCompareVersions) &&
    canCompareDatasetVersions(dataset, datasets, lineageEdges);
  const canTriggerReDerive = !isRaw && Boolean(onReDerive);
  const canManageRelationships = Boolean(onUpdateRelationship && dataset.project_id);
  const canEditCatalog = Boolean(onUpdateCatalog && dataset.project_id);
  const candidateHeaderColumns = extractDatasetHeaderColumns(dataset, previewColumns);
  const resolvedStudyLabel = resolveCatalogStudyLabel(dataset.study_name);
  const resolvedVersionLabel = resolveCatalogVersionLabel(dataset.version_name);
  const isUncategorizedStudy = resolvedStudyLabel === UNCATEGORIZED_STUDY_LABEL;
  const isDefaultVersion = resolvedVersionLabel === DEFAULT_LOCK_VERSION_LABEL;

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

      {/* Clinical Catalog & Basic Info Section */}
      <div className="p-6 border-b border-border">
        <div className="flex items-center justify-between gap-2 mb-3">
          <h3 className="text-xs font-semibold text-muted uppercase tracking-wider">
            Clinical Catalog &amp; Basic Info
          </h3>
        </div>

        {/* Catalog Update Success Banner */}
        {catalogUpdateSuccessMessage && (
          <div
            role="status"
            data-testid="catalog-edit-success-banner"
            className="mb-3 p-2.5 bg-emerald-50 border border-emerald-200 rounded-lg text-emerald-800 text-xs flex items-start justify-between gap-2"
          >
            <div className="flex items-start gap-2 min-w-0">
              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600 flex-shrink-0 mt-0.5" />
              <span className="break-words">{catalogUpdateSuccessMessage}</span>
            </div>
            {onDismissCatalogFeedback && (
              <button
                type="button"
                onClick={onDismissCatalogFeedback}
                aria-label="Dismiss catalog update message"
                className="text-emerald-600 hover:text-emerald-800 cursor-pointer"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            )}
          </div>
        )}

        {/* Catalog Update 422 / Error Banner */}
        {catalogUpdateError && (
          <div
            role="alert"
            data-testid="catalog-edit-error-banner"
            className="mb-3 p-2.5 bg-red-50 border border-red-200 rounded-lg text-red-900 text-xs space-y-1"
          >
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-start gap-2 min-w-0">
                <AlertCircle className="w-3.5 h-3.5 text-red-600 flex-shrink-0 mt-0.5" />
                <div className="min-w-0">
                  {catalogUpdateError.code && (
                    <span
                      data-testid="catalog-edit-error-code"
                      className="inline-block px-1.5 py-0.5 rounded bg-red-100 border border-red-300 font-mono text-[10px] font-semibold text-red-800 mb-1"
                    >
                      {catalogUpdateError.code}
                    </span>
                  )}
                  <p className="break-words text-red-800 font-medium">
                    {catalogUpdateError.message}
                  </p>
                </div>
              </div>
              {onDismissCatalogFeedback && (
                <button
                  type="button"
                  onClick={onDismissCatalogFeedback}
                  aria-label="Dismiss catalog update error"
                  className="text-red-500 hover:text-red-700 cursor-pointer"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
          </div>
        )}

        <dl className="space-y-3">
          <div className="flex items-center justify-between gap-2">
            <dt className="text-sm text-muted flex items-center gap-2">
              <FolderTree className="w-4 h-4 shrink-0" />
              Study
            </dt>
            <dd
              data-testid="meta-study-name"
              className={`text-xs font-medium px-2 py-0.5 rounded break-all text-right ${
                isUncategorizedStudy
                  ? 'bg-gray-100 text-muted italic'
                  : 'bg-indigo-50 text-indigo-800 border border-indigo-200 font-mono'
              }`}
            >
              {resolvedStudyLabel}
            </dd>
          </div>

          <div className="flex items-center justify-between gap-2">
            <dt className="text-sm text-muted flex items-center gap-2">
              <Hash className="w-4 h-4 shrink-0" />
              Lock Version
            </dt>
            <dd
              data-testid="meta-version-name"
              className={`text-xs font-medium px-2 py-0.5 rounded break-all text-right ${
                isDefaultVersion
                  ? 'bg-gray-100 text-muted italic'
                  : 'bg-blue-50 text-blue-800 border border-blue-200 font-mono'
              }`}
            >
              {resolvedVersionLabel}
            </dd>
          </div>

          <div className="flex items-center justify-between gap-2">
            <dt className="text-sm text-muted flex items-center gap-2">
              <Tag className="w-4 h-4 shrink-0" />
              CRF Version
            </dt>
            <dd data-testid="meta-crf-version" className="text-sm font-medium text-right break-all">
              {dataset.crf_version || <span className="text-muted text-xs italic">—</span>}
            </dd>
          </div>

          <div className="flex items-center justify-between gap-2">
            <dt className="text-sm text-muted flex items-center gap-2">
              <User className="w-4 h-4 shrink-0" />
              Patient ID Column
            </dt>
            <dd
              data-testid="meta-patient-id-column"
              className="text-sm font-medium font-mono text-right break-all"
            >
              {dataset.patient_id_column || (
                <span className="text-muted font-sans text-xs italic">—</span>
              )}
            </dd>
          </div>
        </dl>

        {canEditCatalog && onUpdateCatalog && (
          <InlineCatalogControls
            key={`catalog::${dataset.project_id ?? ''}::${dataset.id}::${dataset.updated_at}`}
            dataset={dataset}
            candidateHeaderColumns={candidateHeaderColumns}
            catalogUpdateLoading={catalogUpdateLoading}
            isReadOnlyDemoProject={isReadOnlyDemoProject}
            onUpdateCatalog={onUpdateCatalog}
            onDismissCatalogFeedback={onDismissCatalogFeedback}
          />
        )}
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

      {/* Lineage & Upstream Navigation / Write-Path Section */}
      <div className="p-6 border-b border-border">
        <div className="flex items-center justify-between gap-2 mb-4">
          <h3 className="text-xs font-semibold text-muted uppercase tracking-wider">
            Lineage & Upstream
          </h3>
        </div>

        {/* Relationship Success Banner */}
        {relationshipSuccessMessage && (
          <div
            role="status"
            data-testid="relationship-success-banner"
            className="mb-3 p-2.5 bg-emerald-50 border border-emerald-200 rounded-lg text-emerald-800 text-xs flex items-start justify-between gap-2"
          >
            <div className="flex items-start gap-2 min-w-0">
              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600 flex-shrink-0 mt-0.5" />
              <span className="break-words">{relationshipSuccessMessage}</span>
            </div>
            {onDismissRelationshipFeedback && (
              <button
                type="button"
                onClick={onDismissRelationshipFeedback}
                aria-label="Dismiss relationship update message"
                className="text-emerald-600 hover:text-emerald-800 cursor-pointer"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            )}
          </div>
        )}

        {/* Relationship Error / 422 Cycle-Path Alert */}
        {relationshipError && (
          <div
            role="alert"
            data-testid="relationship-error-banner"
            className="mb-3 p-2.5 bg-red-50 border border-red-200 rounded-lg text-red-900 text-xs space-y-1.5"
          >
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-start gap-2 min-w-0">
                <AlertCircle className="w-3.5 h-3.5 text-red-600 flex-shrink-0 mt-0.5" />
                <div className="min-w-0">
                  {relationshipError.code && (
                    <span
                      data-testid="relationship-error-code"
                      className="inline-block px-1.5 py-0.5 rounded bg-red-100 border border-red-300 font-mono text-[10px] font-semibold text-red-800 mb-1"
                    >
                      {relationshipError.code}
                    </span>
                  )}
                  <p className="break-words text-red-800 font-medium">
                    {relationshipError.message}
                  </p>
                </div>
              </div>
              {onDismissRelationshipFeedback && (
                <button
                  type="button"
                  onClick={onDismissRelationshipFeedback}
                  aria-label="Dismiss relationship error"
                  className="text-red-500 hover:text-red-700 cursor-pointer"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
          </div>
        )}

        <dl className="space-y-3">
          {versionParents.length > 0 && (
            <div className="flex flex-col gap-1.5">
              <dt className="text-xs text-muted">Version Parent</dt>
              <dd className="flex flex-col gap-1.5">
                {versionParents.map((parent) => {
                  const interactive = Boolean(onJumpToDataset && parent.canJump);
                  return interactive ? (
                    <button
                      key={`${parent.datasetId}::VERSION_OF`}
                      type="button"
                      data-testid={`jump-upstream-dataset-${parent.datasetId}`}
                      onClick={() => onJumpToDataset?.(parent.datasetId)}
                      title={`点击在血缘图中聚焦上游版本表 ${parent.datasetName}`}
                      className="w-full text-left text-xs font-medium font-mono bg-blue-50 hover:bg-blue-100 border border-blue-200 text-blue-900 px-2.5 py-1.5 rounded-md flex items-center justify-between gap-2 transition-colors cursor-pointer"
                    >
                      <span className="break-all">{parent.datasetName}</span>
                      <span className="inline-flex items-center gap-1 flex-shrink-0 text-[10px] font-semibold px-1.5 py-0.5 rounded bg-blue-100 text-blue-700">
                        <span>VERSION_OF</span>
                        <ArrowUpRight className="w-3 h-3" />
                      </span>
                    </button>
                  ) : (
                    <div
                      key={`${parent.datasetId}::VERSION_OF`}
                      className="text-xs font-medium font-mono bg-blue-50 text-blue-800 px-2.5 py-1.5 rounded-md flex items-center justify-between gap-2"
                    >
                      <span className="break-all">{parent.datasetName}</span>
                      <span className="text-[10px] font-semibold px-1.5 py-0.5 rounded bg-blue-100 text-blue-700 flex-shrink-0">
                        VERSION_OF
                      </span>
                    </div>
                  );
                })}
              </dd>
            </div>
          )}

          {derivedParents.length > 0 && (
            <div className="flex flex-col gap-1.5">
              <dt className="text-xs text-muted">
                {derivedParents.length > 1 ? 'Source Datasets' : 'Source Dataset'}
              </dt>
              <dd className="flex flex-col gap-1.5">
                {derivedParents.map((parent) => {
                  const interactive = Boolean(onJumpToDataset && parent.canJump);
                  return interactive ? (
                    <button
                      key={`${parent.datasetId}::DERIVED_FROM`}
                      type="button"
                      data-testid={`jump-upstream-dataset-${parent.datasetId}`}
                      onClick={() => onJumpToDataset?.(parent.datasetId)}
                      title={`点击在血缘图中聚焦上游来源表 ${parent.datasetName}`}
                      className="w-full text-left text-xs font-medium font-mono bg-orange-50 hover:bg-orange-100 border border-orange-200 text-orange-900 px-2.5 py-1.5 rounded-md flex items-center justify-between gap-2 transition-colors cursor-pointer"
                    >
                      <span className="break-all">{parent.datasetName}</span>
                      <span className="inline-flex items-center gap-1 flex-shrink-0 text-[10px] font-semibold px-1.5 py-0.5 rounded bg-orange-100 text-orange-700">
                        <span>DERIVED_FROM</span>
                        <ArrowUpRight className="w-3 h-3" />
                      </span>
                    </button>
                  ) : (
                    <div
                      key={`${parent.datasetId}::DERIVED_FROM`}
                      className="text-xs font-medium font-mono bg-orange-50 text-orange-800 px-2.5 py-1.5 rounded-md flex items-center justify-between gap-2"
                    >
                      <span className="break-all">{parent.datasetName}</span>
                      <span className="text-[10px] font-semibold px-1.5 py-0.5 rounded bg-orange-100 text-orange-700 flex-shrink-0">
                        DERIVED_FROM
                      </span>
                    </div>
                  );
                })}
              </dd>
            </div>
          )}

          {(scriptInfo || lockedScriptLabel) && (
            <div className="flex flex-col gap-1.5">
              <dt className="text-xs text-muted flex items-center gap-1.5">
                <FileCode className="w-3.5 h-3.5" />
                Transformation Script
              </dt>
              {scriptInfo && (
                <dd>
                  {scriptInfo.isDeleted ? (
                    <div
                      data-testid="upstream-script-deleted-label"
                      aria-disabled="true"
                      className="text-xs font-mono bg-gray-100 text-gray-500 border border-gray-200 px-2.5 py-1.5 rounded-md flex items-center justify-between gap-2 select-none"
                    >
                      <span className="break-all">
                        {scriptInfo.filename && scriptInfo.filename !== scriptInfo.displayName
                          ? `${scriptInfo.displayName} (${scriptInfo.filename})`
                          : scriptInfo.displayName}
                      </span>
                      <span className="text-[10px] px-1.5 py-0.5 rounded bg-gray-200 text-gray-600 flex-shrink-0">
                        已删除
                      </span>
                    </div>
                  ) : onJumpToScript && scriptInfo.canJump && scriptInfo.scriptId ? (
                    <button
                      type="button"
                      data-testid="jump-upstream-script-btn"
                      disabled={scriptJumpLoading}
                      onClick={() => {
                        if (scriptInfo.scriptId) {
                          void onJumpToScript(scriptInfo.scriptId);
                        }
                      }}
                      title="点击在代码编辑器 (ScriptView) 中打开该转换脚本"
                      className="w-full text-left text-xs font-medium font-mono bg-surface hover:bg-indigo-50 border border-border hover:border-indigo-200 text-foreground hover:text-indigo-900 px-2.5 py-1.5 rounded-md flex items-center justify-between gap-2 transition-colors cursor-pointer disabled:opacity-60"
                    >
                      <span className="min-w-0 flex flex-col">
                        <span className="break-all font-semibold">
                          {scriptInfo.displayName}
                        </span>
                        {scriptInfo.filename &&
                          scriptInfo.filename !== scriptInfo.displayName &&
                          !scriptInfo.displayName?.includes(scriptInfo.filename) && (
                            <span className="text-[11px] text-muted break-all">
                              {scriptInfo.filename}
                            </span>
                          )}
                      </span>
                      {scriptJumpLoading ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin text-indigo-600 flex-shrink-0" />
                      ) : (
                        <ExternalLink className="w-3.5 h-3.5 text-indigo-600 flex-shrink-0" />
                      )}
                    </button>
                  ) : (
                    <div className="text-xs font-medium font-mono bg-surface text-foreground px-2.5 py-1.5 rounded-md break-all">
                      {scriptInfo.filename ?? scriptInfo.displayName}
                    </div>
                  )}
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

        {/* Inline One-Click Unbind & Bind/Rebind Controls */}
        {canManageRelationships && onUpdateRelationship && (
          <InlineRelationshipControls
            key={`${dataset.project_id ?? ''}::${dataset.id}`}
            dataset={dataset}
            hasUpstream={hasUpstream}
            candidateUpstreamDatasets={candidateUpstreamDatasets}
            candidateScripts={candidateScripts}
            relationshipLoading={relationshipLoading}
            isReadOnlyDemoProject={isReadOnlyDemoProject}
            onUpdateRelationship={onUpdateRelationship}
          />
        )}

        {!dataset.is_stale &&
          canTriggerReDerive &&
          Boolean(scriptInfo?.scriptId && !scriptInfo.isDeleted) && (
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

interface InlineRelationshipControlsProps {
  dataset: Dataset;
  hasUpstream: boolean;
  candidateUpstreamDatasets: Dataset[];
  candidateScripts: Script[];
  relationshipLoading: boolean;
  isReadOnlyDemoProject?: boolean;
  onUpdateRelationship: (input: RelationshipSubmitInput) => Promise<boolean | void> | void;
}

function InlineRelationshipControls({
  dataset,
  hasUpstream,
  candidateUpstreamDatasets,
  candidateScripts,
  relationshipLoading,
  isReadOnlyDemoProject = false,
  onUpdateRelationship,
}: InlineRelationshipControlsProps) {
  const initialRelType: EditableRelationshipType = dataset.parent_dataset_id
    ? 'version'
    : 'derived';
  const [rebindFormOpen, setRebindFormOpen] = useState(false);
  const [formRelationshipType, setFormRelationshipType] =
    useState<EditableRelationshipType>(initialRelType);
  const [formSourceDatasetId, setFormSourceDatasetId] = useState(
    initialRelType === 'version'
      ? dataset.parent_dataset_id ?? ''
      : dataset.source_dataset_id ?? ''
  );
  const [formScriptId, setFormScriptId] = useState(dataset.script_id ?? '');
  const [localValidationMessage, setLocalValidationMessage] = useState<string | null>(null);

  const handleUnbindClick = async () => {
    if (relationshipLoading || isReadOnlyDemoProject) return;
    setLocalValidationMessage(null);
    await onUpdateRelationship({ relationshipType: 'none' });
  };

  const handleRebindSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (relationshipLoading || isReadOnlyDemoProject) return;
    const trimmedUpstream = formSourceDatasetId.trim();
    if (!trimmedUpstream) {
      setLocalValidationMessage('请选择上游数据集后再提交绑定。');
      return;
    }
    setLocalValidationMessage(null);
    const succeeded = await onUpdateRelationship({
      relationshipType: formRelationshipType,
      sourceDatasetId: trimmedUpstream,
      scriptId: formRelationshipType === 'derived' ? formScriptId.trim() || null : null,
    });
    if (succeeded === true) {
      setRebindFormOpen(false);
    }
  };

  return (
    <div className="mt-4 pt-3 border-t border-border/70 space-y-2.5">
      {localValidationMessage && (
        <div
          role="alert"
          data-testid="relationship-validation-banner"
          className="p-2 bg-red-50 border border-red-200 rounded-md text-red-800 text-xs flex items-center justify-between gap-2"
        >
          <span>{localValidationMessage}</span>
          <button
            type="button"
            onClick={() => setLocalValidationMessage(null)}
            aria-label="Dismiss validation error"
            className="text-red-500 hover:text-red-700 cursor-pointer"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        {hasUpstream && (
          <button
            type="button"
            data-testid="unbind-relationship-btn"
            disabled={relationshipLoading || isReadOnlyDemoProject}
            onClick={() => void handleUnbindClick()}
            className="flex-1 h-8 px-2.5 rounded-md bg-red-50 hover:bg-red-100 border border-red-200 text-red-700 text-xs font-medium inline-flex items-center justify-center gap-1.5 transition-colors cursor-pointer disabled:opacity-50"
          >
            {relationshipLoading && !rebindFormOpen ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <Link2Off className="w-3.5 h-3.5" />
            )}
            <span>解除绑定</span>
          </button>
        )}

        <button
          type="button"
          data-testid="toggle-rebind-form-btn"
          disabled={relationshipLoading || isReadOnlyDemoProject}
          onClick={() => {
            setLocalValidationMessage(null);
            setRebindFormOpen((prev) => !prev);
          }}
          className="flex-1 h-8 px-2.5 rounded-md bg-surface hover:bg-gray-100 border border-border text-foreground text-xs font-medium inline-flex items-center justify-center gap-1.5 transition-colors cursor-pointer disabled:opacity-50"
        >
          <Link2 className="w-3.5 h-3.5 text-primary" />
          <span>绑定/重设上游关系</span>
        </button>
      </div>

      {isReadOnlyDemoProject && (
        <p
          data-testid="demo-project-readonly-hint"
          className="text-[11px] text-emerald-800 bg-emerald-50 border border-emerald-200 rounded-md px-2.5 py-1.5"
        >
          SYN-LINEAGE-DEMO 为官方只读验证基线；如需解绑或重设上游血缘，请新建或切换至自定义项目。
        </p>
      )}

      {rebindFormOpen && !isReadOnlyDemoProject && (
        <form
          data-testid="rebind-relationship-form"
          onSubmit={(e) => void handleRebindSubmit(e)}
          className="p-3 rounded-lg bg-surface border border-border space-y-3"
        >
          <div>
            <label
              htmlFor="f22-rel-type-select"
              className="block text-[11px] font-semibold text-muted mb-1"
            >
              关系类型 (Relationship Type)
            </label>
            <select
              id="f22-rel-type-select"
              data-testid="rebind-relationship-type-select"
              value={formRelationshipType}
              disabled={relationshipLoading}
              onChange={(e) =>
                setFormRelationshipType(e.target.value as EditableRelationshipType)
              }
              className="w-full h-8 px-2 text-xs bg-white border border-border rounded-md outline-none focus:border-primary"
            >
              <option value="version">版本演进 (VERSION_OF)</option>
              <option value="derived">派生来源 (DERIVED_FROM)</option>
            </select>
          </div>

          <div>
            <label
              htmlFor="f22-upstream-ds-select"
              className="block text-[11px] font-semibold text-muted mb-1"
            >
              上游数据集 (Upstream Dataset)
            </label>
            <select
              id="f22-upstream-ds-select"
              data-testid="rebind-source-dataset-select"
              value={formSourceDatasetId}
              disabled={relationshipLoading}
              onChange={(e) => {
                setLocalValidationMessage(null);
                setFormSourceDatasetId(e.target.value);
              }}
              className="w-full h-8 px-2 text-xs bg-white border border-border rounded-md outline-none focus:border-primary"
            >
              <option value="">请选择同项目上游数据集...</option>
              {candidateUpstreamDatasets.map((cand) => (
                <option key={cand.id} value={cand.id}>
                  {cand.name}
                  {cand.version_name ? ` (${cand.version_name})` : ''} [{cand.type}]
                </option>
              ))}
            </select>
          </div>

          {formRelationshipType === 'derived' && (
            <div>
              <label
                htmlFor="f22-script-select"
                className="block text-[11px] font-semibold text-muted mb-1"
              >
                关联转换脚本 (Optional Script)
              </label>
              <select
                id="f22-script-select"
                data-testid="rebind-script-select"
                value={formScriptId}
                disabled={relationshipLoading}
                onChange={(e) => setFormScriptId(e.target.value)}
                className="w-full h-8 px-2 text-xs bg-white border border-border rounded-md outline-none focus:border-primary"
              >
                <option value="">不关联脚本（手动派生）</option>
                {candidateScripts.map((sc) => {
                  const fname = formatScriptFilenameFromRecord(sc);
                  const label =
                    sc.display_name && sc.display_name !== fname
                      ? `${sc.display_name} (${fname})`
                      : fname;
                  return (
                    <option key={sc.id} value={sc.id}>
                      {label}
                    </option>
                  );
                })}
              </select>
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-1">
            <button
              type="button"
              disabled={relationshipLoading}
              onClick={() => {
                setLocalValidationMessage(null);
                setRebindFormOpen(false);
              }}
              className="h-7 px-2.5 rounded border border-border bg-white hover:bg-gray-50 text-xs text-muted cursor-pointer disabled:opacity-50"
            >
              取消
            </button>
            <button
              type="submit"
              data-testid="submit-rebind-relationship-btn"
              disabled={relationshipLoading}
              className="h-7 px-3 rounded bg-primary text-white text-xs font-medium hover:opacity-90 inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              {relationshipLoading && <Loader2 className="w-3 h-3 animate-spin" />}
              <span>保存绑定</span>
            </button>
          </div>
        </form>
      )}
    </div>
  );
}

interface InlineCatalogControlsProps {
  dataset: Dataset;
  candidateHeaderColumns: string[];
  catalogUpdateLoading: boolean;
  isReadOnlyDemoProject?: boolean;
  onUpdateCatalog: (payload: DatasetCatalogUpdateRequest) => Promise<boolean | void> | void;
  onDismissCatalogFeedback?: () => void;
}

function InlineCatalogControls({
  dataset,
  candidateHeaderColumns,
  catalogUpdateLoading,
  isReadOnlyDemoProject = false,
  onUpdateCatalog,
  onDismissCatalogFeedback,
}: InlineCatalogControlsProps) {
  const [editOpen, setEditOpen] = useState(false);
  const [draft, setDraft] = useState<DatasetCatalogDraft>(() =>
    createCatalogDraftFromDataset(dataset)
  );
  const datalistId = `f21-pk-columns-${dataset.id}`;

  const handleOpenToggle = () => {
    if (catalogUpdateLoading || isReadOnlyDemoProject) return;
    onDismissCatalogFeedback?.();
    setDraft(createCatalogDraftFromDataset(dataset));
    setEditOpen((prev) => !prev);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (catalogUpdateLoading || isReadOnlyDemoProject) return;
    const { payload, hasChanges } = buildDatasetCatalogPatchPayload(dataset, draft);
    if (!hasChanges) {
      setEditOpen(false);
      return;
    }
    const succeeded = await onUpdateCatalog(payload);
    if (succeeded === true) {
      setEditOpen(false);
    }
  };

  return (
    <div className="mt-4 pt-3 border-t border-border/70 space-y-2.5">
      <button
        type="button"
        data-testid="toggle-catalog-edit-btn"
        disabled={catalogUpdateLoading || isReadOnlyDemoProject}
        onClick={handleOpenToggle}
        className="w-full h-8 px-2.5 rounded-md bg-surface hover:bg-gray-100 border border-border text-foreground text-xs font-medium inline-flex items-center justify-center gap-1.5 transition-colors cursor-pointer disabled:opacity-50"
      >
        <Pencil className="w-3.5 h-3.5 text-primary" />
        <span>{editOpen ? '收起编目编辑' : '编辑临床编目 (Study / Lock / PK)'}</span>
      </button>

      {editOpen && !isReadOnlyDemoProject && (
        <form
          data-testid="catalog-edit-form"
          onSubmit={(e) => void handleSubmit(e)}
          className="p-3 rounded-lg bg-surface border border-border space-y-2.5"
        >
          <div>
            <label
              htmlFor={`f21-name-${dataset.id}`}
              className="block text-[11px] font-semibold text-muted mb-1"
            >
              数据集名称 (Dataset Name) *
            </label>
            <input
              id={`f21-name-${dataset.id}`}
              type="text"
              data-testid="catalog-edit-name-input"
              value={draft.name}
              disabled={catalogUpdateLoading}
              onChange={(e) => setDraft((prev) => ({ ...prev, name: e.target.value }))}
              placeholder="e.g., SYNTH_ADSL"
              className="w-full h-8 px-2.5 text-xs bg-white border border-border rounded-md outline-none focus:border-primary"
            />
          </div>

          <div>
            <label
              htmlFor={`f21-study-${dataset.id}`}
              className="block text-[11px] font-semibold text-muted mb-1"
            >
              研究编号 (Study ID)
            </label>
            <input
              id={`f21-study-${dataset.id}`}
              type="text"
              data-testid="catalog-edit-study-input"
              value={draft.studyName}
              disabled={catalogUpdateLoading}
              onChange={(e) => setDraft((prev) => ({ ...prev, studyName: e.target.value }))}
              placeholder="e.g., SYNTH-NSCLC-301 (留空归入 Uncategorized)"
              className="w-full h-8 px-2.5 text-xs font-mono bg-white border border-border rounded-md outline-none focus:border-primary"
            />
          </div>

          <div>
            <label
              htmlFor={`f21-version-${dataset.id}`}
              className="block text-[11px] font-semibold text-muted mb-1"
            >
              锁库分期 (Lock Version / Cut)
            </label>
            <input
              id={`f21-version-${dataset.id}`}
              type="text"
              data-testid="catalog-edit-version-input"
              value={draft.versionName}
              disabled={catalogUpdateLoading}
              onChange={(e) => setDraft((prev) => ({ ...prev, versionName: e.target.value }))}
              placeholder="e.g., IA2-Cut / Final-DBL (留空归入 Default)"
              className="w-full h-8 px-2.5 text-xs font-mono bg-white border border-border rounded-md outline-none focus:border-primary"
            />
          </div>

          <div>
            <label
              htmlFor={`f21-crf-${dataset.id}`}
              className="block text-[11px] font-semibold text-muted mb-1"
            >
              CRF 版本 (CRF Version)
            </label>
            <input
              id={`f21-crf-${dataset.id}`}
              type="text"
              data-testid="catalog-edit-crf-input"
              value={draft.crfVersion}
              disabled={catalogUpdateLoading}
              onChange={(e) => setDraft((prev) => ({ ...prev, crfVersion: e.target.value }))}
              placeholder="e.g., CRF v2.1"
              className="w-full h-8 px-2.5 text-xs bg-white border border-border rounded-md outline-none focus:border-primary"
            />
          </div>

          <div>
            <label
              htmlFor={`f21-pk-${dataset.id}`}
              className="block text-[11px] font-semibold text-muted mb-1"
            >
              受试者单列主键 (Patient ID Column)
            </label>
            <input
              id={`f21-pk-${dataset.id}`}
              type="text"
              list={candidateHeaderColumns.length > 0 ? datalistId : undefined}
              data-testid="catalog-edit-pk-input"
              value={draft.patientIdColumn}
              disabled={catalogUpdateLoading}
              onChange={(e) =>
                setDraft((prev) => ({ ...prev, patientIdColumn: e.target.value }))
              }
              placeholder="e.g., SUBJID / USUBJID"
              className="w-full h-8 px-2.5 text-xs font-mono bg-white border border-border rounded-md outline-none focus:border-primary"
            />
            {candidateHeaderColumns.length > 0 && (
              <datalist id={datalistId}>
                {candidateHeaderColumns.map((col) => (
                  <option key={col} value={col} />
                ))}
              </datalist>
            )}
          </div>

          <div>
            <label
              htmlFor={`f21-desc-${dataset.id}`}
              className="block text-[11px] font-semibold text-muted mb-1"
            >
              描述 (Description)
            </label>
            <textarea
              id={`f21-desc-${dataset.id}`}
              rows={2}
              data-testid="catalog-edit-description-input"
              value={draft.description}
              disabled={catalogUpdateLoading}
              onChange={(e) => setDraft((prev) => ({ ...prev, description: e.target.value }))}
              placeholder="Dataset clinical notes..."
              className="w-full px-2.5 py-1.5 text-xs bg-white border border-border rounded-md outline-none focus:border-primary resize-none"
            />
          </div>

          <div className="flex items-center justify-end gap-2 pt-1">
            <button
              type="button"
              data-testid="cancel-catalog-edit-btn"
              disabled={catalogUpdateLoading}
              onClick={() => {
                setDraft(createCatalogDraftFromDataset(dataset));
                setEditOpen(false);
              }}
              className="h-7 px-2.5 rounded border border-border bg-white hover:bg-gray-50 text-xs text-muted cursor-pointer disabled:opacity-50"
            >
              取消
            </button>
            <button
              type="submit"
              data-testid="submit-catalog-edit-btn"
              disabled={catalogUpdateLoading}
              className="h-7 px-3 rounded bg-primary text-white text-xs font-medium hover:opacity-90 inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              {catalogUpdateLoading && <Loader2 className="w-3 h-3 animate-spin" />}
              <span>保存编目</span>
            </button>
          </div>
        </form>
      )}
    </div>
  );
}
