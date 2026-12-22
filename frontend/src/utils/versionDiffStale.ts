import type {
  CellChangeItem,
  Dataset,
  LineageGraphEdge,
} from '../types';
import {
  isAbortError,
  type ProjectEpochCoordinator,
  type ScopedOperationHandle,
} from './workspaceState';

export interface VersionComparisonPair {
  baseDatasetId: string;
  targetDatasetId: string;
  family: Dataset[];
}

export interface FormattedDiffCell {
  text: string;
  isNull: boolean;
}

export interface StructuredDiffDiagnostic {
  status: number | null;
  code: string | null;
  message: string;
  keyColumn: string | null;
  duplicateKeyCount: number | null;
  maxOccurrences: number | null;
  oldNullOrBlankCount: number | null;
  newNullOrBlankCount: number | null;
  candidateExtraColumns: string[];
  availableSharedColumns: string[];
  missingOldColumns: string[];
  missingNewColumns: string[];
  upstreamDatasetId: string | null;
  upstreamDatasetName: string | null;
  isUpstreamStale: boolean;
}

/**
 * Collect the cycle-safe connected `VERSION_OF` dataset family containing `focusDataset`,
 * strictly confined to `focusDataset.project_id`, sorted in topological version order
 * (older ancestor versions -> newer lock versions).
 */
export function collectVersionFamily(
  focusDataset: Dataset | null | undefined,
  projectDatasets: Dataset[],
  lineageEdges: LineageGraphEdge[] = []
): Dataset[] {
  if (!focusDataset || !focusDataset.project_id) {
    return [];
  }

  const boundProjectId = focusDataset.project_id;
  const byId = new Map<string, Dataset>();
  for (const ds of projectDatasets) {
    if (ds.project_id === boundProjectId) {
      byId.set(ds.id, ds);
    }
  }
  if (!byId.has(focusDataset.id)) {
    byId.set(focusDataset.id, focusDataset);
  }

  const childrenMap = new Map<string, Set<string>>();
  const parentsMap = new Map<string, Set<string>>();
  const addVersionEdge = (parentId: string | null | undefined, childId: string | null | undefined) => {
    if (!parentId || !childId || parentId === childId) return;
    if (!byId.has(parentId) || !byId.has(childId)) return;
    let cSet = childrenMap.get(parentId);
    if (!cSet) {
      cSet = new Set<string>();
      childrenMap.set(parentId, cSet);
    }
    cSet.add(childId);

    let pSet = parentsMap.get(childId);
    if (!pSet) {
      pSet = new Set<string>();
      parentsMap.set(childId, pSet);
    }
    pSet.add(parentId);
  };

  for (const ds of byId.values()) {
    if (ds.parent_dataset_id) {
      addVersionEdge(ds.parent_dataset_id, ds.id);
    }
  }

  for (const edge of lineageEdges) {
    if (edge.relationship === 'version_of') {
      addVersionEdge(edge.source_id, edge.target_id);
    }
  }

  // Undirected BFS from focusDataset across version_of edges
  const componentIds = new Set<string>([focusDataset.id]);
  const queue: string[] = [focusDataset.id];
  while (queue.length > 0) {
    const curr = queue.shift()!;
    for (const pId of parentsMap.get(curr) ?? []) {
      if (!componentIds.has(pId)) {
        componentIds.add(pId);
        queue.push(pId);
      }
    }
    for (const cId of childrenMap.get(curr) ?? []) {
      if (!componentIds.has(cId)) {
        componentIds.add(cId);
        queue.push(cId);
      }
    }
  }

  if (componentIds.size <= 1) {
    return [focusDataset];
  }

  // Kahn topological sort within component, tie-breaking by created_at asc, name asc, id asc
  const compareDatasets = (aId: string, bId: string): number => {
    const a = byId.get(aId)!;
    const b = byId.get(bId)!;
    const tDiff = new Date(a.created_at).getTime() - new Date(b.created_at).getTime();
    if (!Number.isNaN(tDiff) && tDiff !== 0) return tDiff;
    const nDiff = a.name.localeCompare(b.name);
    if (nDiff !== 0) return nDiff;
    return a.id.localeCompare(b.id);
  };

  const inDegree = new Map<string, number>();
  for (const id of componentIds) {
    let deg = 0;
    for (const pId of parentsMap.get(id) ?? []) {
      if (componentIds.has(pId)) deg += 1;
    }
    inDegree.set(id, deg);
  }

  const ready = Array.from(componentIds)
    .filter((id) => (inDegree.get(id) ?? 0) === 0)
    .sort(compareDatasets);

  const ordered: Dataset[] = [];
  const placed = new Set<string>();

  while (ready.length > 0) {
    const nextId = ready.shift()!;
    if (placed.has(nextId)) continue;
    placed.add(nextId);
    ordered.push(byId.get(nextId)!);

    const newlyReady: string[] = [];
    for (const cId of childrenMap.get(nextId) ?? []) {
      if (!componentIds.has(cId) || placed.has(cId)) continue;
      const nextDeg = (inDegree.get(cId) ?? 1) - 1;
      inDegree.set(cId, nextDeg);
      if (nextDeg <= 0) {
        newlyReady.push(cId);
      }
    }
    if (newlyReady.length > 0) {
      ready.push(...newlyReady);
      ready.sort(compareDatasets);
    }
  }

  // Cycle-fallback deterministic remainder
  if (placed.size < componentIds.size) {
    const remainder = Array.from(componentIds)
      .filter((id) => !placed.has(id))
      .sort(compareDatasets);
    for (const rId of remainder) {
      ordered.push(byId.get(rId)!);
    }
  }

  return ordered;
}

/**
 * Determine default `(baseDatasetId, targetDatasetId)` version pair when opening `Compare Versions`
 * on `focusDataset`. Returns `null` if `focusDataset` has no related versions in its project.
 */
export function resolveDefaultVersionComparisonPair(
  focusDataset: Dataset | null | undefined,
  projectDatasets: Dataset[],
  lineageEdges: LineageGraphEdge[] = []
): VersionComparisonPair | null {
  const family = collectVersionFamily(focusDataset, projectDatasets, lineageEdges);
  if (!focusDataset || family.length < 2) {
    return null;
  }

  const familyIds = new Set(family.map((d) => d.id));

  // Prefer direct version parent -> focusDataset when focusDataset is a newer version (e.g. V2)
  if (focusDataset.parent_dataset_id && familyIds.has(focusDataset.parent_dataset_id)) {
    return {
      baseDatasetId: focusDataset.parent_dataset_id,
      targetDatasetId: focusDataset.id,
      family,
    };
  }
  const incomingVerEdge = lineageEdges.find(
    (e) =>
      e.relationship === 'version_of' &&
      e.target_id === focusDataset.id &&
      familyIds.has(e.source_id)
  );
  if (incomingVerEdge) {
    return {
      baseDatasetId: incomingVerEdge.source_id,
      targetDatasetId: focusDataset.id,
      family,
    };
  }

  // Otherwise focusDataset is an older/root version (e.g. V1): compare focusDataset -> latest version in family
  const focusIndex = family.findIndex((d) => d.id === focusDataset.id);
  const latest = family[family.length - 1];
  if (latest.id !== focusDataset.id) {
    return {
      baseDatasetId: focusDataset.id,
      targetDatasetId: latest.id,
      family,
    };
  }

  const prev = family[Math.max(0, focusIndex - 1)];
  return {
    baseDatasetId: prev.id,
    targetDatasetId: focusDataset.id,
    family,
  };
}

export function canCompareDatasetVersions(
  focusDataset: Dataset | null | undefined,
  projectDatasets: Dataset[],
  lineageEdges: LineageGraphEdge[] = []
): boolean {
  return resolveDefaultVersionComparisonPair(focusDataset, projectDatasets, lineageEdges) !== null;
}

/**
 * Format a cell value for `old -> new` diff display, distinguishing `null`/`NaN`, `±Infinity`,
 * and empty strings cleanly.
 */
export function formatDiffCellValue(value: unknown): FormattedDiffCell {
  if (value === null || value === undefined) {
    return { text: 'null (NaN)', isNull: true };
  }
  if (typeof value === 'number') {
    if (Number.isNaN(value)) {
      return { text: 'null (NaN)', isNull: true };
    }
    if (value === Number.POSITIVE_INFINITY) {
      return { text: '+Infinity', isNull: false };
    }
    if (value === Number.NEGATIVE_INFINITY) {
      return { text: '-Infinity', isNull: false };
    }
  }
  if (value === '+Infinity') {
    return { text: '+Infinity', isNull: false };
  }
  if (value === '-Infinity') {
    return { text: '-Infinity', isNull: false };
  }
  if (value === '') {
    return { text: '"" (empty)', isNull: false };
  }
  return { text: String(value), isNull: false };
}

/**
 * Pure client-side search & column filter over returned `CellChangeItem[]`.
 */
export function filterDiffCellChanges(
  changes: CellChangeItem[],
  rawSearch: string,
  columnFilter: string
): CellChangeItem[] {
  const colNorm = columnFilter.trim();
  const qNorm = rawSearch.trim().toLowerCase();

  if (!colNorm && !qNorm) {
    return changes;
  }

  return changes.filter((item) => {
    if (colNorm && item.column !== colNorm) {
      return false;
    }
    if (!qNorm) {
      return true;
    }
    if (item.subject_id.toLowerCase().includes(qNorm)) return true;
    if (item.column.toLowerCase().includes(qNorm)) return true;
    if (item.column_label && item.column_label.toLowerCase().includes(qNorm)) return true;
    const oldText = formatDiffCellValue(item.old_value).text.toLowerCase();
    const newText = formatDiffCellValue(item.new_value).text.toLowerCase();
    return oldText.includes(qNorm) || newText.includes(qNorm);
  });
}

function asStringArray(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  return raw.filter((v): v is string => typeof v === 'string' && v.trim().length > 0);
}

function asNullableNumber(raw: unknown): number | null {
  return typeof raw === 'number' && Number.isFinite(raw) ? raw : null;
}

function asNullableString(raw: unknown): string | null {
  return typeof raw === 'string' && raw.trim().length > 0 ? raw.trim() : null;
}

/**
 * Parse backend `HTTP 400/422` `ApiError` into a structured diagnostic model for inline display.
 */
export function extractStructuredDiffError(error: unknown): StructuredDiffDiagnostic {
  const errObj = error as {
    status?: unknown;
    code?: unknown;
    message?: unknown;
    details?: Record<string, unknown>;
  } | null;

  const status = typeof errObj?.status === 'number' ? errObj.status : null;
  const details =
    errObj?.details && typeof errObj.details === 'object' ? errObj.details : {};

  const code =
    asNullableString(errObj?.code) ??
    asNullableString(details.code) ??
    null;

  const message =
    typeof errObj?.message === 'string' && errObj.message.trim()
      ? errObj.message.trim()
      : error instanceof Error
      ? error.message
      : 'Operation failed';

  const upstreamDatasetId = asNullableString(details.upstream_dataset_id);
  const upstreamDatasetName = asNullableString(details.upstream_dataset_name);

  return {
    status,
    code,
    message,
    keyColumn: asNullableString(details.key_column),
    duplicateKeyCount: asNullableNumber(details.duplicate_key_count),
    maxOccurrences: asNullableNumber(details.max_occurrences),
    oldNullOrBlankCount: asNullableNumber(details.old_null_or_blank_count),
    newNullOrBlankCount: asNullableNumber(details.new_null_or_blank_count),
    candidateExtraColumns: asStringArray(details.candidate_extra_columns),
    availableSharedColumns: asStringArray(details.available_shared_columns),
    missingOldColumns: asStringArray(details.missing_old_columns),
    missingNewColumns: asStringArray(details.missing_new_columns),
    upstreamDatasetId,
    upstreamDatasetName,
    isUpstreamStale: code === 'UPSTREAM_DATASET_STALE',
  };
}

/**
 * Monotonic + `ProjectEpochCoordinator`-guarded request tracker ensuring stale async diff or
 * re-derive responses from previous projects/datasets are always dropped cleanly.
 */
export class ScopedDatasetRequestGuard {
  private seq = 0;
  private activeOp: ScopedOperationHandle | null = null;
  private readonly opKey: string;

  constructor(opKey: string) {
    this.opKey = opKey;
  }

  invalidate(): void {
    this.seq += 1;
    this.activeOp?.abort();
    this.activeOp?.release();
    this.activeOp = null;
  }

  async run<T>(params: {
    coordinator: Pick<ProjectEpochCoordinator, 'beginOperation'>;
    projectId: string | null | undefined;
    datasetId: string;
    getCurrentDatasetId?: () => string | null | undefined;
    task: (signal: AbortSignal) => Promise<T>;
    onStart?: () => void;
    onSuccess?: (result: T) => void;
    onError?: (diagnostic: StructuredDiffDiagnostic, rawError: unknown) => void;
    onSettled?: () => void;
  }): Promise<T | null> {
    const scopedProjectId = (params.projectId ?? '').trim();
    if (!scopedProjectId) {
      return null;
    }

    this.invalidate();
    const currentSeq = ++this.seq;
    const op = params.coordinator.beginOperation(this.opKey, scopedProjectId);
    this.activeOp = op;

    const isStillValid = (): boolean => {
      if (!op.isCurrent() || this.seq !== currentSeq) {
        return false;
      }
      if (params.getCurrentDatasetId) {
        return params.getCurrentDatasetId() === params.datasetId;
      }
      return true;
    };

    if (!isStillValid()) {
      op.release();
      return null;
    }

    params.onStart?.();
    try {
      const res = await params.task(op.signal);
      if (!isStillValid()) {
        return null;
      }
      params.onSuccess?.(res);
      return res;
    } catch (err) {
      if (!isStillValid() || isAbortError(err)) {
        return null;
      }
      params.onError?.(extractStructuredDiffError(err), err);
      return null;
    } finally {
      if (this.seq === currentSeq) {
        this.activeOp = null;
        if (op.isCurrent()) {
          params.onSettled?.();
        }
      }
      op.release();
    }
  }
}
