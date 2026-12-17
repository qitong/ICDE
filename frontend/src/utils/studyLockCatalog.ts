import type {
  Dataset,
  DatasetCatalogUpdateRequest,
  DatasetFile,
  DatasetSummary,
  DatasetTreeViewMode,
  DatasetType,
  ProjectTree,
} from '../types';
import {
  isAbortError,
  type ProjectEpochCoordinator,
  type ScopedOperationHandle,
} from './workspaceState';

export const DATASET_TREE_VIEW_MODE_STORAGE_KEY = 'icde_dataset_tree_view_mode';
export const UNCATEGORIZED_STUDY_LABEL = 'Uncategorized';
export const DEFAULT_LOCK_VERSION_LABEL = 'Default';

export interface DatasetCatalogDraft {
  name: string;
  studyName: string;
  versionName: string;
  crfVersion: string;
  patientIdColumn: string;
  description: string;
}

export interface CatalogUpdateErrorDiagnostic {
  status?: number;
  code?: string;
  message: string;
}

export interface CatalogDatasetEntry {
  dataset: Dataset;
  visibleFiles: DatasetFile[];
  folderId: string;
}

export interface CatalogLockVersionGroup {
  versionName: string;
  isDefault: boolean;
  folderId: string;
  datasets: CatalogDatasetEntry[];
  hasStaleDataset: boolean;
}

export interface CatalogStudyGroup {
  studyName: string;
  isUncategorized: boolean;
  folderId: string;
  datasetCount: number;
  hasStaleDataset: boolean;
  versions: CatalogLockVersionGroup[];
}

export interface StudyLockCatalogTreeResult {
  isSearching: boolean;
  normalizedQuery: string;
  studies: CatalogStudyGroup[];
  totalDatasets: number;
  totalMatches: number;
  effectiveExpandedFolders: Set<string>;
}

export function normalizeDatasetTreeViewMode(
  rawValue: string | null | undefined
): DatasetTreeViewMode {
  return rawValue === 'study_lock' ? 'study_lock' : 'default';
}

export function resolveCatalogStudyLabel(studyName: string | null | undefined): string {
  const cleaned = (studyName ?? '').trim();
  return cleaned || UNCATEGORIZED_STUDY_LABEL;
}

export function resolveCatalogVersionLabel(versionName: string | null | undefined): string {
  const cleaned = (versionName ?? '').trim();
  return cleaned || DEFAULT_LOCK_VERSION_LABEL;
}

export function buildStudyFolderId(studyName: string): string {
  return `catalog-study::${studyName}`;
}

export function buildLockVersionFolderId(studyName: string, versionName: string): string {
  return `catalog-version::${studyName}::${versionName}`;
}

export function buildCatalogDatasetFolderId(datasetId: string): string {
  return `catalog-dataset::${datasetId}`;
}

export function buildCatalogCollapsedMarker(folderId: string): string {
  return `${folderId}-collapsed`;
}

/**
 * Compute whether a default-expanded catalog folder (`Study` or `Lock Version`) is expanded.
 * - During active search (`isSearching === true`), expansion is driven solely by `autoExpanded` (`folderId`).
 * - Outside search (`isSearching === false`), folders start expanded and toggle strictly on the single
 *   `${folderId}-collapsed` marker so every click alternates deterministically (`true -> false -> true -> false`).
 */
export function isCatalogFolderExpanded(
  folderId: string,
  effectiveExpandedFolders: ReadonlySet<string>,
  isSearching: boolean
): boolean {
  if (isSearching) {
    return effectiveExpandedFolders.has(folderId);
  }
  return !effectiveExpandedFolders.has(buildCatalogCollapsedMarker(folderId));
}

/**
 * Extract deduplicated parsed header column names available on a `Dataset` record
 * (via `dataset.column_labels`, primary/parsed `DatasetFile.column_labels`, or optional preview columns).
 */
export function extractDatasetHeaderColumns(
  dataset: Dataset | null | undefined,
  previewColumns?: ReadonlyArray<{ name: string }> | null
): string[] {
  if (!dataset) return [];
  const seen = new Set<string>();
  const ordered: string[] = [];

  const pushName = (rawName: string | null | undefined) => {
    const clean = (rawName ?? '').trim();
    if (clean && !seen.has(clean)) {
      seen.add(clean);
      ordered.push(clean);
    }
  };

  if (previewColumns && previewColumns.length > 0) {
    for (const col of previewColumns) {
      pushName(col.name);
    }
  }

  if (dataset.column_labels) {
    for (const key of Object.keys(dataset.column_labels)) {
      pushName(key);
    }
  }

  if (dataset.files && dataset.files.length > 0) {
    for (const file of dataset.files) {
      if (file.column_labels) {
        for (const key of Object.keys(file.column_labels)) {
          pushName(key);
        }
      }
    }
  }

  return ordered;
}

export function createCatalogDraftFromDataset(dataset: Dataset): DatasetCatalogDraft {
  return {
    name: dataset.name ?? '',
    studyName: dataset.study_name ?? '',
    versionName: dataset.version_name ?? '',
    crfVersion: dataset.crf_version ?? '',
    patientIdColumn: dataset.patient_id_column ?? '',
    description: dataset.description ?? '',
  };
}

function normalizeOptionalField(raw: string | null | undefined): string | null {
  const cleaned = (raw ?? '').trim();
  return cleaned.length > 0 ? cleaned : null;
}

/**
 * Build a minimal partial `PATCH /api/datasets/{id}` payload containing ONLY catalog fields
 * that actually changed relative to `original`.
 *
 * - Keeps untouched legacy `patient_id_column` omitted when editing only Study / Lock Version / CRF / Description.
 * - Sends `name: ""` when `draft.name` was cleared to whitespace so the backend's 422 `EMPTY_DATASET_NAME`
 *   guard is exercised deterministically.
 * - Sends `null` when an optional catalog field (`study_name`, `version_name`, `crf_version`,
 *   `patient_id_column`, `description`) was explicitly cleared.
 */
export function buildDatasetCatalogPatchPayload(
  original: Dataset,
  draft: DatasetCatalogDraft
): { payload: DatasetCatalogUpdateRequest; hasChanges: boolean } {
  const payload: DatasetCatalogUpdateRequest = {};
  let hasChanges = false;

  const trimmedName = draft.name.trim();
  if (trimmedName !== original.name) {
    payload.name = trimmedName;
    hasChanges = true;
  }

  const nextStudy = normalizeOptionalField(draft.studyName);
  const prevStudy = normalizeOptionalField(original.study_name);
  if (nextStudy !== prevStudy) {
    payload.study_name = nextStudy;
    hasChanges = true;
  }

  const nextVersion = normalizeOptionalField(draft.versionName);
  const prevVersion = normalizeOptionalField(original.version_name);
  if (nextVersion !== prevVersion) {
    payload.version_name = nextVersion;
    hasChanges = true;
  }

  const nextCrf = normalizeOptionalField(draft.crfVersion);
  const prevCrf = normalizeOptionalField(original.crf_version);
  if (nextCrf !== prevCrf) {
    payload.crf_version = nextCrf;
    hasChanges = true;
  }

  const nextPk = normalizeOptionalField(draft.patientIdColumn);
  const prevPk = normalizeOptionalField(original.patient_id_column);
  if (nextPk !== prevPk) {
    payload.patient_id_column = nextPk;
    hasChanges = true;
  }

  const nextDesc = normalizeOptionalField(draft.description);
  const prevDesc = normalizeOptionalField(original.description);
  if (nextDesc !== prevDesc) {
    payload.description = nextDesc;
    hasChanges = true;
  }

  return { payload, hasChanges };
}

function isRecord(val: unknown): val is Record<string, unknown> {
  return Boolean(val && typeof val === 'object' && !Array.isArray(val));
}

export function parseCatalogUpdateError(error: unknown): CatalogUpdateErrorDiagnostic {
  if (isRecord(error)) {
    const status = typeof error.status === 'number' ? error.status : undefined;
    const rawDetails = isRecord(error.details) ? error.details : undefined;
    const nestedDetail =
      rawDetails && isRecord(rawDetails.detail) ? rawDetails.detail : rawDetails;

    const code =
      typeof error.code === 'string' && error.code.trim()
        ? error.code.trim()
        : nestedDetail && typeof nestedDetail.code === 'string' && nestedDetail.code.trim()
        ? nestedDetail.code.trim()
        : rawDetails && typeof rawDetails.code === 'string' && rawDetails.code.trim()
        ? rawDetails.code.trim()
        : undefined;

    const message =
      typeof error.message === 'string' && error.message.trim()
        ? error.message.trim()
        : typeof nestedDetail?.message === 'string' && nestedDetail.message.trim()
        ? nestedDetail.message.trim()
        : typeof rawDetails?.detail === 'string' && rawDetails.detail.trim()
        ? rawDetails.detail.trim()
        : '更新数据集编目信息失败，请检查输入后重试。';

    return { status, code, message };
  }

  if (error instanceof Error) {
    return {
      message: error.message || '更新数据集编目信息失败，请检查输入后重试。',
    };
  }

  return {
    message: '更新数据集编目信息失败，请检查输入后重试。',
  };
}

function hydrateSummaryToDataset(summary: DatasetSummary, projectId: string): Dataset {
  const normalizedType: DatasetType = summary.type === 'DERIVED' ? 'DERIVED' : 'RAW';
  return {
    id: summary.id,
    name: summary.name,
    description: null,
    type: normalizedType,
    file_count: summary.file_count,
    total_size: 0,
    row_count: null,
    column_count: null,
    files: [],
    parent_dataset_id: null,
    crf_version: summary.crf_version ?? null,
    source_dataset_id: null,
    script_id: null,
    patient_id_column: summary.patient_id_column ?? null,
    is_stale: Boolean(summary.is_stale),
    stale_reason: summary.stale_reason ?? null,
    is_manual: Boolean(summary.is_manual),
    project_id: projectId,
    study_name: summary.study_name ?? null,
    version_name: summary.version_name ?? null,
    created_at: summary.created_at,
    updated_at: summary.created_at,
  };
}

function compareStudyNames(a: string, b: string): number {
  const aUncat = a === UNCATEGORIZED_STUDY_LABEL ? 1 : 0;
  const bUncat = b === UNCATEGORIZED_STUDY_LABEL ? 1 : 0;
  if (aUncat !== bUncat) return aUncat - bUncat;
  const cmp = a.toLowerCase().localeCompare(b.toLowerCase());
  return cmp !== 0 ? cmp : a.localeCompare(b);
}

function compareLockVersionNames(a: string, b: string): number {
  const aDef = a === DEFAULT_LOCK_VERSION_LABEL ? 1 : 0;
  const bDef = b === DEFAULT_LOCK_VERSION_LABEL ? 1 : 0;
  if (aDef !== bDef) return aDef - bDef;
  const cmp = a.toLowerCase().localeCompare(b.toLowerCase());
  return cmp !== 0 ? cmp : a.localeCompare(b);
}

function compareCatalogDatasets(a: Dataset, b: Dataset): number {
  const nameCmp = a.name.toLowerCase().localeCompare(b.name.toLowerCase());
  if (nameCmp !== 0) return nameCmp;
  const timeCmp = a.created_at.localeCompare(b.created_at);
  if (timeCmp !== 0) return timeCmp;
  return a.id.localeCompare(b.id);
}

function matchesNeedle(value: string | null | undefined, needle: string): boolean {
  return Boolean(value && value.toLowerCase().includes(needle));
}

/**
 * Deterministic `O(N log N)` 3-level `Study > Lock Version > Dataset` catalog hierarchy builder
 * with real-time keyword pruning and folder auto-expansion.
 *
 * - Consumes `projectTree` (`GET /api/projects/{id}/tree`) reconciled with live project-scoped
 *   `datasets` (`Dataset[]` carrying `files`, `is_stale`, `crf_version`, etc.).
 * - Strictly isolates `currentProjectId` assets; legacy `project_id === null` records never enter.
 * - Maps missing/blank `study_name` -> `'Uncategorized'` and missing/blank `version_name` -> `'Default'`.
 */
export function buildStudyLockCatalogTree(params: {
  datasets: readonly Dataset[];
  projectTree: ProjectTree | null;
  currentProjectId: string | null;
  rawQuery: string;
  baseExpandedFolders: Set<string>;
}): StudyLockCatalogTreeResult {
  const { datasets, projectTree, currentProjectId, rawQuery, baseExpandedFolders } = params;
  const normalizedQuery = rawQuery.trim().toLowerCase();
  const isSearching = normalizedQuery.length > 0;

  if (!currentProjectId) {
    return {
      isSearching,
      normalizedQuery,
      studies: [],
      totalDatasets: 0,
      totalMatches: 0,
      effectiveExpandedFolders: isSearching ? new Set<string>() : baseExpandedFolders,
    };
  }

  const scopedById = new Map<string, Dataset>();
  for (let i = 0; i < datasets.length; i++) {
    const ds = datasets[i];
    if (ds.project_id === currentProjectId) {
      scopedById.set(ds.id, ds);
    }
  }

  // Merge live scoped datasets with server `/tree` summaries (live Dataset record wins when present
  // so optimistic post-PATCH updates reflect immediately without stale group flicker).
  const canonicalDatasets = new Map<string, Dataset>(scopedById);
  if (projectTree && projectTree.project_id === currentProjectId) {
    for (const study of projectTree.studies) {
      for (const ver of study.versions) {
        for (const summary of ver.datasets) {
          if (!canonicalDatasets.has(summary.id) && scopedById.size === 0) {
            const hydrated = hydrateSummaryToDataset(summary, currentProjectId);
            hydrated.study_name =
              study.name === UNCATEGORIZED_STUDY_LABEL ? null : study.name;
            hydrated.version_name =
              ver.name === DEFAULT_LOCK_VERSION_LABEL ? null : ver.name;
            canonicalDatasets.set(summary.id, hydrated);
          }
        }
      }
    }
  }

  const grouped = new Map<string, Map<string, Dataset[]>>();
  for (const ds of canonicalDatasets.values()) {
    const studyLabel = resolveCatalogStudyLabel(ds.study_name);
    const versionLabel = resolveCatalogVersionLabel(ds.version_name);
    let versionMap = grouped.get(studyLabel);
    if (!versionMap) {
      versionMap = new Map<string, Dataset[]>();
      grouped.set(studyLabel, versionMap);
    }
    const list = versionMap.get(versionLabel);
    if (list) {
      list.push(ds);
    } else {
      versionMap.set(versionLabel, [ds]);
    }
  }

  const sortedStudyNames = Array.from(grouped.keys()).sort(compareStudyNames);
  const autoExpanded = new Set<string>();
  const studies: CatalogStudyGroup[] = [];
  let totalDatasets = 0;
  let totalMatches = 0;

  for (const studyName of sortedStudyNames) {
    const versionMap = grouped.get(studyName)!;
    const sortedVersionNames = Array.from(versionMap.keys()).sort(compareLockVersionNames);
    const studyFolderId = buildStudyFolderId(studyName);
    const studySelfMatches = isSearching && matchesNeedle(studyName, normalizedQuery);

    const visibleVersions: CatalogLockVersionGroup[] = [];
    let studyDatasetCount = 0;
    let studyHasStale = false;

    for (const versionName of sortedVersionNames) {
      const dsList = [...versionMap.get(versionName)!].sort(compareCatalogDatasets);
      const versionFolderId = buildLockVersionFolderId(studyName, versionName);
      const versionSelfMatches = isSearching && matchesNeedle(versionName, normalizedQuery);

      const visibleDatasets: CatalogDatasetEntry[] = [];
      let versionHasStale = false;

      for (const ds of dsList) {
        const allFiles = ds.files ?? [];
        const dsFolderId = buildCatalogDatasetFolderId(ds.id);

        if (!isSearching) {
          visibleDatasets.push({
            dataset: ds,
            visibleFiles: allFiles,
            folderId: dsFolderId,
          });
          if (ds.is_stale) versionHasStale = true;
          continue;
        }

        const dsSelfMatches =
          matchesNeedle(ds.name, normalizedQuery) ||
          matchesNeedle(ds.crf_version, normalizedQuery) ||
          matchesNeedle(ds.patient_id_column, normalizedQuery) ||
          matchesNeedle(ds.description, normalizedQuery);

        const matchedFiles = allFiles.filter(
          (f) =>
            matchesNeedle(f.original_name, normalizedQuery) ||
            matchesNeedle(f.file_name, normalizedQuery)
        );

        if (studySelfMatches || versionSelfMatches || dsSelfMatches || matchedFiles.length > 0) {
          if (dsSelfMatches) totalMatches += 1;
          totalMatches += matchedFiles.length;
          if (matchedFiles.length > 0) {
            autoExpanded.add(dsFolderId);
          }
          visibleDatasets.push({
            dataset: ds,
            visibleFiles: matchedFiles.length > 0 ? matchedFiles : allFiles,
            folderId: dsFolderId,
          });
          if (ds.is_stale) versionHasStale = true;
        }
      }

      if (visibleDatasets.length > 0) {
        if (versionSelfMatches) {
          totalMatches += 1;
        }
        if (isSearching) {
          autoExpanded.add('folder-datasets');
          autoExpanded.add(studyFolderId);
          autoExpanded.add(versionFolderId);
        }
        studyDatasetCount += visibleDatasets.length;
        if (versionHasStale) studyHasStale = true;
        visibleVersions.push({
          versionName,
          isDefault: versionName === DEFAULT_LOCK_VERSION_LABEL,
          folderId: versionFolderId,
          datasets: visibleDatasets,
          hasStaleDataset: versionHasStale,
        });
      }
    }

    if (visibleVersions.length > 0) {
      if (studySelfMatches) {
        totalMatches += 1;
      }
      totalDatasets += studyDatasetCount;
      studies.push({
        studyName,
        isUncategorized: studyName === UNCATEGORIZED_STUDY_LABEL,
        folderId: studyFolderId,
        datasetCount: studyDatasetCount,
        hasStaleDataset: studyHasStale,
        versions: visibleVersions,
      });
    }
  }

  return {
    isSearching,
    normalizedQuery,
    studies,
    totalDatasets,
    totalMatches,
    effectiveExpandedFolders: isSearching ? autoExpanded : baseExpandedFolders,
  };
}

export interface DatasetCatalogOpHandle {
  readonly ticket: number;
  readonly projectId: string;
  readonly datasetId: string;
  readonly scopeKey: string;
  readonly signal: AbortSignal;
  isCurrent: () => boolean;
  release: () => void;
}

/**
 * `(projectId, datasetId, ticket)` + `AbortController` + `ProjectEpochCoordinator` guard
 * for `PATCH /api/datasets/{id}` inline catalog updates.
 * Guarantees stale responses or stale 422 errors never leak across dataset or project switches.
 */
export class DatasetCatalogUpdateGuard {
  private readonly operationKey: string;
  private nextTicket = 0;
  private activeProjectId: string | null = null;
  private activeDatasetId: string | null = null;
  private readonly latestTicketByScope = new Map<string, number>();
  private readonly activeControllers = new Map<
    number,
    { scopeKey: string; abortAndRelease: () => void }
  >();

  constructor(operationKey = 'datasetCatalogUpdate') {
    this.operationKey = operationKey;
  }

  static makeScopeKey(
    projectId: string | null | undefined,
    datasetId: string | null | undefined
  ): string {
    return `${(projectId ?? '').trim()}::${(datasetId ?? '').trim()}`;
  }

  setActiveScope(
    projectId: string | null | undefined,
    datasetId: string | null | undefined
  ): void {
    const nextProject = (projectId ?? '').trim() || null;
    const nextDataset = (datasetId ?? '').trim() || null;
    const nextScopeKey = DatasetCatalogUpdateGuard.makeScopeKey(nextProject, nextDataset);

    this.activeProjectId = nextProject;
    this.activeDatasetId = nextDataset;

    for (const [ticket, entry] of Array.from(this.activeControllers.entries())) {
      if (entry.scopeKey !== nextScopeKey) {
        this.activeControllers.delete(ticket);
        entry.abortAndRelease();
      }
    }
  }

  invalidateAll(): void {
    this.nextTicket += 1;
    this.latestTicketByScope.clear();
    const entries = Array.from(this.activeControllers.values());
    this.activeControllers.clear();
    for (const entry of entries) {
      entry.abortAndRelease();
    }
  }

  begin(options: {
    projectId: string;
    datasetId: string;
    coordinator?: ProjectEpochCoordinator;
  }): DatasetCatalogOpHandle {
    const projectId = options.projectId.trim();
    const datasetId = options.datasetId.trim();
    const scopeKey = DatasetCatalogUpdateGuard.makeScopeKey(projectId, datasetId);

    this.setActiveScope(projectId, datasetId);

    for (const [oldTicket, entry] of Array.from(this.activeControllers.entries())) {
      if (entry.scopeKey === scopeKey) {
        this.activeControllers.delete(oldTicket);
        entry.abortAndRelease();
      }
    }

    this.nextTicket += 1;
    const ticket = this.nextTicket;
    this.latestTicketByScope.set(scopeKey, ticket);

    const controller = new AbortController();
    let epochHandle: ScopedOperationHandle | null = null;
    let onEpochAbort: (() => void) | null = null;

    if (options.coordinator) {
      epochHandle = options.coordinator.beginOperation(
        `${this.operationKey}:${datasetId}:${ticket}`,
        projectId
      );
      if (epochHandle.signal.aborted) {
        controller.abort();
      } else {
        onEpochAbort = () => controller.abort();
        epochHandle.signal.addEventListener('abort', onEpochAbort, { once: true });
      }
    }

    let released = false;
    const cleanup = () => {
      if (released) return;
      released = true;
      this.activeControllers.delete(ticket);
      if (epochHandle && onEpochAbort) {
        epochHandle.signal.removeEventListener('abort', onEpochAbort);
      }
      epochHandle?.release();
    };

    const abortAndRelease = () => {
      if (!controller.signal.aborted) {
        controller.abort();
      }
      cleanup();
    };

    this.activeControllers.set(ticket, { scopeKey, abortAndRelease });

    const isCurrent = (): boolean => {
      if (controller.signal.aborted) return false;
      if (this.activeProjectId !== projectId || this.activeDatasetId !== datasetId) {
        return false;
      }
      if (this.latestTicketByScope.get(scopeKey) !== ticket) {
        return false;
      }
      if (epochHandle && !epochHandle.isCurrent()) {
        return false;
      }
      return true;
    };

    return {
      ticket,
      projectId,
      datasetId,
      scopeKey,
      signal: controller.signal,
      isCurrent,
      release: cleanup,
    };
  }

  async run<T>(options: {
    projectId: string;
    datasetId: string;
    coordinator?: ProjectEpochCoordinator;
    getCurrentScope?: () => { projectId: string | null; datasetId: string | null };
    task: (signal: AbortSignal, handle: DatasetCatalogOpHandle) => Promise<T>;
    onStart?: (handle: DatasetCatalogOpHandle) => void;
    onSuccess?: (result: T, handle: DatasetCatalogOpHandle) => void;
    onError?: (diagnostic: CatalogUpdateErrorDiagnostic, handle: DatasetCatalogOpHandle) => void;
    onSettled?: (handle: DatasetCatalogOpHandle, wasCurrent: boolean) => void;
  }): Promise<T | null> {
    const handle = this.begin({
      projectId: options.projectId,
      datasetId: options.datasetId,
      coordinator: options.coordinator,
    });

    const isScopeStillActive = (): boolean => {
      if (!handle.isCurrent()) return false;
      if (options.getCurrentScope) {
        const live = options.getCurrentScope();
        if (
          (live.projectId ?? '').trim() !== handle.projectId ||
          (live.datasetId ?? '').trim() !== handle.datasetId
        ) {
          return false;
        }
      }
      return true;
    };

    if (!isScopeStillActive()) {
      handle.release();
      return null;
    }

    let settledNotified = false;
    const notifySettled = (wasCurrent: boolean) => {
      if (settledNotified) return;
      settledNotified = true;
      options.onSettled?.(handle, wasCurrent);
    };
    const onSignalAbort = () => {
      notifySettled(false);
    };
    handle.signal.addEventListener('abort', onSignalAbort, { once: true });

    options.onStart?.(handle);

    try {
      const result = await options.task(handle.signal, handle);
      if (!isScopeStillActive()) {
        return null;
      }
      options.onSuccess?.(result, handle);
      return result;
    } catch (err) {
      if (isAbortError(err) || !isScopeStillActive()) {
        return null;
      }
      options.onError?.(parseCatalogUpdateError(err), handle);
      return null;
    } finally {
      handle.signal.removeEventListener('abort', onSignalAbort);
      const wasCurrent = isScopeStillActive();
      handle.release();
      notifySettled(wasCurrent);
    }
  }
}
