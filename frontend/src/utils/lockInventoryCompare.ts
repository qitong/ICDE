import type { Dataset, DatasetFile, DatasetType, ProjectTree } from '../types';

export const UNCATEGORIZED_STUDY_LABEL = 'Uncategorized';
export const DEFAULT_LOCK_VERSION_LABEL = 'Default';

export const INVENTORY_CATEGORY_ORDER = [
  'needs_review',
  'both',
  'baseline_only',
  'target_only',
] as const;

export type InventoryCategory = (typeof INVENTORY_CATEGORY_ORDER)[number];
export type InventoryFilter = 'all' | InventoryCategory;
export type InventorySide = 'baseline' | 'target';

export interface LockInventoryRecord {
  side: InventorySide;
  fileName: string;
  datasetId: string;
  datasetName: string;
  datasetType: DatasetType;
  crfVersion: string | null;
  fileId: string | null;
  fileType: string | null;
  rowCount: number | null;
  columnCount: number | null;
  createdAt: string;
}

export interface LockInventoryRow {
  category: InventoryCategory;
  fileName: string;
  baselineRecord: LockInventoryRecord | null;
  targetRecord: LockInventoryRecord | null;
  reviewRecord: LockInventoryRecord | null;
}

export interface LockInventoryScope {
  projectId: string;
  studyName: string;
  baselineVersion: string;
  targetVersion: string;
}

export interface LockInventoryExclusion {
  uncategorizedCount: number;
  otherProjectCount: number;
  unassignedCount: number;
}

export interface LockInventoryComparison {
  status: 'ok' | 'same_version' | 'missing_selection';
  message: string | null;
  studyName: string;
  baselineVersion: string;
  targetVersion: string;
  baselineTotal: number;
  targetTotal: number;
  baselineEmpty: boolean;
  targetEmpty: boolean;
  counts: {
    all: number;
    both: number;
    baseline_only: number;
    target_only: number;
    needs_review: number;
  };
  rows: LockInventoryRow[];
  exclusion: LockInventoryExclusion;
}

export type DatasetInventoryDisposition =
  | 'eligible'
  | 'other_project'
  | 'unassigned'
  | 'uncategorized';

const SCOPE_SEPARATOR = '\u001f';

export function buildLockInventoryScopeKey(scope: LockInventoryScope): string {
  return [
    scope.projectId,
    scope.studyName,
    scope.baselineVersion,
    scope.targetVersion,
  ].join(SCOPE_SEPARATOR);
}

function cmpStr(a: string, b: string): number {
  if (a < b) return -1;
  if (a > b) return 1;
  return 0;
}

function isExcludedStudyLabel(studyName: string): boolean {
  return studyName === '' || studyName === UNCATEGORIZED_STUDY_LABEL;
}

function isExcludedVersionLabel(versionName: string): boolean {
  return versionName === '' || versionName === DEFAULT_LOCK_VERSION_LABEL;
}

export function classifyDatasetInventoryDisposition(
  dataset: Dataset,
  currentProjectId: string
): DatasetInventoryDisposition {
  if (dataset.project_id == null || dataset.project_id === '') {
    return 'unassigned';
  }
  if (dataset.project_id !== currentProjectId) {
    return 'other_project';
  }
  const study = (dataset.study_name ?? '').trim();
  const version = (dataset.version_name ?? '').trim();
  if (isExcludedStudyLabel(study) || isExcludedVersionLabel(version)) {
    return 'uncategorized';
  }
  return 'eligible';
}

export function countInventoryExclusions(
  datasets: readonly Dataset[],
  currentProjectId: string
): LockInventoryExclusion {
  const exclusion: LockInventoryExclusion = {
    uncategorizedCount: 0,
    otherProjectCount: 0,
    unassignedCount: 0,
  };
  for (const dataset of datasets) {
    const disposition = classifyDatasetInventoryDisposition(dataset, currentProjectId);
    if (disposition === 'uncategorized') exclusion.uncategorizedCount += 1;
    else if (disposition === 'other_project') exclusion.otherProjectCount += 1;
    else if (disposition === 'unassigned') exclusion.unassignedCount += 1;
  }
  return exclusion;
}

export function resolveInventoryFileName(
  file: Pick<DatasetFile, 'original_name' | 'file_name'>
): string {
  if (file.original_name !== '') {
    return file.original_name;
  }
  return file.file_name ?? '';
}

function recordFromFile(
  dataset: Dataset,
  file: DatasetFile,
  side: InventorySide
): LockInventoryRecord {
  return {
    side,
    fileName: resolveInventoryFileName(file),
    datasetId: dataset.id,
    datasetName: dataset.name,
    datasetType: dataset.type,
    crfVersion: dataset.crf_version,
    fileId: file.id,
    fileType: file.file_type,
    rowCount: file.row_count,
    columnCount: file.column_count,
    createdAt: dataset.created_at,
  };
}

function recordFromEmptyDataset(dataset: Dataset, side: InventorySide): LockInventoryRecord {
  return {
    side,
    fileName: dataset.name,
    datasetId: dataset.id,
    datasetName: dataset.name,
    datasetType: dataset.type,
    crfVersion: dataset.crf_version,
    fileId: null,
    fileType: null,
    rowCount: dataset.row_count,
    columnCount: dataset.column_count,
    createdAt: dataset.created_at,
  };
}

export function extractLockInventoryRecords(params: {
  datasets: readonly Dataset[];
  projectId: string;
  studyName: string;
  versionName: string;
  side: InventorySide;
}): LockInventoryRecord[] {
  const studyName = params.studyName.trim();
  const versionName = params.versionName.trim();
  if (
    !params.projectId ||
    isExcludedStudyLabel(studyName) ||
    isExcludedVersionLabel(versionName)
  ) {
    return [];
  }

  const records: LockInventoryRecord[] = [];
  for (const dataset of params.datasets) {
    if (classifyDatasetInventoryDisposition(dataset, params.projectId) !== 'eligible') {
      continue;
    }
    if ((dataset.study_name ?? '').trim() !== studyName) continue;
    if ((dataset.version_name ?? '').trim() !== versionName) continue;

    const files = dataset.files ?? [];
    if (files.length === 0) {
      records.push(recordFromEmptyDataset(dataset, params.side));
      continue;
    }
    for (const file of files) {
      records.push(recordFromFile(dataset, file, params.side));
    }
  }
  return records;
}

export function listCategorizedStudyNames(params: {
  datasets: readonly Dataset[];
  projectTree: ProjectTree | null;
  projectId: string;
}): string[] {
  const names = new Set<string>();
  for (const dataset of params.datasets) {
    if (classifyDatasetInventoryDisposition(dataset, params.projectId) !== 'eligible') {
      continue;
    }
    names.add((dataset.study_name ?? '').trim());
  }
  if (params.projectTree && params.projectTree.project_id === params.projectId) {
    for (const study of params.projectTree.studies) {
      const studyName = study.name.trim();
      if (isExcludedStudyLabel(studyName)) continue;
      const hasCategorizedVersion = study.versions.some((version) => {
        const versionName = version.name.trim();
        return !isExcludedVersionLabel(versionName);
      });
      if (hasCategorizedVersion) names.add(studyName);
    }
  }
  return Array.from(names).sort(cmpStr);
}

export function listCategorizedLockVersions(params: {
  datasets: readonly Dataset[];
  projectTree: ProjectTree | null;
  projectId: string;
  studyName: string;
}): string[] {
  const studyName = params.studyName.trim();
  if (!params.projectId || isExcludedStudyLabel(studyName)) {
    return [];
  }

  const names = new Set<string>();
  for (const dataset of params.datasets) {
    if (classifyDatasetInventoryDisposition(dataset, params.projectId) !== 'eligible') {
      continue;
    }
    if ((dataset.study_name ?? '').trim() !== studyName) continue;
    names.add((dataset.version_name ?? '').trim());
  }

  if (params.projectTree && params.projectTree.project_id === params.projectId) {
    for (const study of params.projectTree.studies) {
      if (study.name.trim() !== studyName) continue;
      for (const version of study.versions) {
        const versionName = version.name.trim();
        if (isExcludedVersionLabel(versionName)) continue;
        names.add(versionName);
      }
    }
  }

  return Array.from(names).sort(cmpStr);
}

function indexByFileName(
  records: readonly LockInventoryRecord[]
): Map<string, LockInventoryRecord[]> {
  const grouped = new Map<string, LockInventoryRecord[]>();
  for (const record of records) {
    const existing = grouped.get(record.fileName);
    if (existing) existing.push(record);
    else grouped.set(record.fileName, [record]);
  }
  return grouped;
}

function compareRecords(a: LockInventoryRecord, b: LockInventoryRecord): number {
  const sideDelta = (a.side === 'baseline' ? 0 : 1) - (b.side === 'baseline' ? 0 : 1);
  if (sideDelta !== 0) return sideDelta;
  return (
    cmpStr(a.datasetName, b.datasetName) ||
    cmpStr(a.createdAt, b.createdAt) ||
    cmpStr(a.datasetId, b.datasetId) ||
    cmpStr(a.fileId ?? '', b.fileId ?? '')
  );
}

function primaryRecord(row: LockInventoryRow): LockInventoryRecord {
  return row.reviewRecord ?? row.baselineRecord ?? row.targetRecord!;
}

function compareRows(a: LockInventoryRow, b: LockInventoryRow): number {
  const rank =
    INVENTORY_CATEGORY_ORDER.indexOf(a.category) -
    INVENTORY_CATEGORY_ORDER.indexOf(b.category);
  if (rank !== 0) return rank;
  const byName = cmpStr(a.fileName, b.fileName);
  if (byName !== 0) return byName;
  const byRecord = compareRecords(primaryRecord(a), primaryRecord(b));
  if (byRecord !== 0) return byRecord;
  const aTarget = a.targetRecord;
  const bTarget = b.targetRecord;
  return (
    cmpStr(aTarget?.datasetName ?? '', bTarget?.datasetName ?? '') ||
    cmpStr(aTarget?.createdAt ?? '', bTarget?.createdAt ?? '') ||
    cmpStr(aTarget?.datasetId ?? '', bTarget?.datasetId ?? '') ||
    cmpStr(aTarget?.fileId ?? '', bTarget?.fileId ?? '')
  );
}

function emptyCounts(): LockInventoryComparison['counts'] {
  return {
    all: 0,
    both: 0,
    baseline_only: 0,
    target_only: 0,
    needs_review: 0,
  };
}

export function compareLockInventory(params: {
  datasets: readonly Dataset[];
  projectId: string;
  studyName: string;
  baselineVersion: string;
  targetVersion: string;
}): LockInventoryComparison {
  const studyName = params.studyName.trim();
  const baselineVersion = params.baselineVersion.trim();
  const targetVersion = params.targetVersion.trim();
  const exclusion = countInventoryExclusions(params.datasets, params.projectId);

  const base: Omit<LockInventoryComparison, 'status' | 'message' | 'rows' | 'counts' | 'baselineEmpty' | 'targetEmpty' | 'baselineTotal' | 'targetTotal'> = {
    studyName,
    baselineVersion,
    targetVersion,
    exclusion,
  };

  if (
    !params.projectId ||
    isExcludedStudyLabel(studyName) ||
    isExcludedVersionLabel(baselineVersion) ||
    isExcludedVersionLabel(targetVersion)
  ) {
    return {
      ...base,
      status: 'missing_selection',
      message: '请选择已编目的研究以及两个锁库分期。',
      baselineTotal: 0,
      targetTotal: 0,
      baselineEmpty: false,
      targetEmpty: false,
      counts: emptyCounts(),
      rows: [],
    };
  }

  if (baselineVersion === targetVersion) {
    return {
      ...base,
      status: 'same_version',
      message: '基准分期与目标分期相同，无法生成锁库清单对比。请选择两个不同的锁库分期。',
      baselineTotal: 0,
      targetTotal: 0,
      baselineEmpty: false,
      targetEmpty: false,
      counts: emptyCounts(),
      rows: [],
    };
  }

  const baselineRecords = extractLockInventoryRecords({
    datasets: params.datasets,
    projectId: params.projectId,
    studyName,
    versionName: baselineVersion,
    side: 'baseline',
  });
  const targetRecords = extractLockInventoryRecords({
    datasets: params.datasets,
    projectId: params.projectId,
    studyName,
    versionName: targetVersion,
    side: 'target',
  });

  const baselineByName = indexByFileName(baselineRecords);
  const targetByName = indexByFileName(targetRecords);
  const fileNames = new Set<string>([
    ...baselineByName.keys(),
    ...targetByName.keys(),
  ]);

  const rows: LockInventoryRow[] = [];
  for (const fileName of fileNames) {
    const baseline = baselineByName.get(fileName) ?? [];
    const target = targetByName.get(fileName) ?? [];
    if (baseline.length > 1 || target.length > 1) {
      const combined = [...baseline, ...target].sort(compareRecords);
      for (const record of combined) {
        rows.push({
          category: 'needs_review',
          fileName,
          baselineRecord: record.side === 'baseline' ? record : null,
          targetRecord: record.side === 'target' ? record : null,
          reviewRecord: record,
        });
      }
      continue;
    }
    if (baseline.length === 1 && target.length === 1) {
      rows.push({
        category: 'both',
        fileName,
        baselineRecord: baseline[0],
        targetRecord: target[0],
        reviewRecord: null,
      });
      continue;
    }
    if (baseline.length === 1) {
      rows.push({
        category: 'baseline_only',
        fileName,
        baselineRecord: baseline[0],
        targetRecord: null,
        reviewRecord: null,
      });
      continue;
    }
    if (target.length === 1) {
      rows.push({
        category: 'target_only',
        fileName,
        baselineRecord: null,
        targetRecord: target[0],
        reviewRecord: null,
      });
    }
  }

  rows.sort(compareRows);
  const counts = emptyCounts();
  counts.all = rows.length;
  for (const row of rows) {
    counts[row.category] += 1;
  }

  return {
    ...base,
    status: 'ok',
    message: null,
    baselineTotal: baselineRecords.length,
    targetTotal: targetRecords.length,
    baselineEmpty: baselineRecords.length === 0,
    targetEmpty: targetRecords.length === 0,
    counts,
    rows,
  };
}

export function filterInventoryRows(
  rows: readonly LockInventoryRow[],
  filter: InventoryFilter
): LockInventoryRow[] {
  if (filter === 'all') return [...rows];
  return rows.filter((row) => row.category === filter);
}

export interface LockInventoryRequestHandle {
  readonly ticket: number;
  readonly scopeKey: string;
  readonly signal: AbortSignal;
  isCurrent: () => boolean;
}

export const listCategorizedStudies = listCategorizedStudyNames;
export const extractLockVersionInventory = extractLockInventoryRecords;

/**
 * Monotonic ticket + AbortController scoped to
 * `(projectId, studyName, baselineVersion, targetVersion)`.
 * A newer begin(), invalidate(), or aborted signal makes every earlier handle stale.
 */
export class LockInventoryRequestGuard {
  private ticket = 0;
  private activeScopeKey: string | null = null;
  private controller: AbortController | null = null;

  invalidate(): void {
    this.ticket += 1;
    this.activeScopeKey = null;
    if (this.controller) {
      this.controller.abort();
      this.controller = null;
    }
  }

  begin(scope: LockInventoryScope): LockInventoryRequestHandle {
    if (this.controller) {
      this.controller.abort();
    }
    this.ticket += 1;
    const ticket = this.ticket;
    const scopeKey = buildLockInventoryScopeKey(scope);
    const controller = new AbortController();
    this.controller = controller;
    this.activeScopeKey = scopeKey;
    return {
      ticket,
      scopeKey,
      signal: controller.signal,
      isCurrent: () =>
        this.ticket === ticket &&
        this.activeScopeKey === scopeKey &&
        !controller.signal.aborted,
    };
  }
}
