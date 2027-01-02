import type {
  AppState,
  ClinicalRole,
  CodebookExportFormat,
  DatasetVariableProfile,
  DatasetVariablesResponse,
  DatasetVariableUpdateItem,
  NumericQuantiles,
  VariableDataType,
} from '../types';
import { isAbortError, ProjectEpochCoordinator } from './workspaceState';

export const TABULAR_EXTENSIONS = new Set([
  'csv',
  'xlsx',
  'xls',
  'sas7bdat',
  'xpt',
  'parquet',
  'json',
  'ndjson',
]);

export const VARIABLE_DATA_TYPE_OPTIONS: Array<{
  value: VariableDataType;
  label: string;
}> = [
  { value: 'numeric', label: '数值型 (numeric)' },
  { value: 'categorical', label: '分类型 (categorical)' },
  { value: 'ordinal', label: '有序分类 (ordinal)' },
  { value: 'date', label: '日期型 (date)' },
  { value: 'text', label: '文本型 (text)' },
  { value: 'identifier', label: '标识码 (identifier)' },
];

export const CLINICAL_ROLE_OPTIONS: Array<{
  value: ClinicalRole;
  label: string;
}> = [
  { value: 'primary_key', label: '受试者主键 (primary_key)' },
  { value: 'treatment_arm', label: '治疗分组 (treatment_arm)' },
  { value: 'baseline_covariate', label: '基线协变量 (baseline_covariate)' },
  { value: 'endpoint', label: '终点指标 (endpoint)' },
  { value: 'censoring', label: '删失标志 (censoring)' },
  { value: 'visit_time', label: '访视时间 (visit_time)' },
  { value: 'general', label: '常规变量 (general)' },
];

export const CLINICAL_GOVERNANCE_FOOTNOTE =
  '仅展示客观非空/缺失计数、经验分位与频数分布（不做假设检验或缺失插补）；RAW 源文件保持 0o444 只读不变；汇总频数与极值不构成真实患者数据脱敏保证（当前仅限 SYN-* 合成数据）。';

export interface VariableDraftRow {
  column_name: string;
  effective_data_type: VariableDataType;
  label: string;
  unit: string;
  clinical_role: ClinicalRole;
  value_labels: Record<string, string>;
  missing_codes: string[];
  description: string;
}

export function isTabularFileType(fileType: string | null | undefined): boolean {
  return Boolean(fileType && TABULAR_EXTENSIONS.has(fileType.trim().toLowerCase()));
}

/**
 * Show `Variables` (`临床变量字典`) tab whenever a dataset or a tabular dataset file is active,
 * and hide it when a script, non-tabular file, or nothing is selected.
 */
export function isVariablesTabAvailable(
  state: Pick<AppState, 'selectedScriptId' | 'selectedDatasetId' | 'selectedFilePreview'>
): boolean {
  if (state.selectedScriptId) {
    return false;
  }
  if (state.selectedFilePreview) {
    return isTabularFileType(state.selectedFilePreview.fileType);
  }
  return Boolean(state.selectedDatasetId);
}

export function resolveActiveCodebookTarget(
  state: Pick<
    AppState,
    'currentProjectId' | 'selectedScriptId' | 'selectedDatasetId' | 'selectedFilePreview'
  >
): {
  projectId: string | null;
  datasetId: string | null;
  preferredFileId: string | undefined;
} {
  if (state.selectedScriptId) {
    return {
      projectId: state.currentProjectId,
      datasetId: null,
      preferredFileId: undefined,
    };
  }
  if (state.selectedFilePreview && isTabularFileType(state.selectedFilePreview.fileType)) {
    return {
      projectId: state.currentProjectId,
      datasetId: state.selectedFilePreview.datasetId,
      preferredFileId: state.selectedFilePreview.fileId,
    };
  }
  return {
    projectId: state.currentProjectId,
    datasetId: state.selectedDatasetId,
    preferredFileId: undefined,
  };
}

export function createDraftFromProfile(profile: DatasetVariableProfile): VariableDraftRow {
  return {
    column_name: profile.column_name,
    effective_data_type: profile.effective_data_type,
    label: profile.label ?? '',
    unit: profile.unit ?? '',
    clinical_role: profile.clinical_role,
    value_labels: profile.value_labels ? { ...profile.value_labels } : {},
    missing_codes: [...(profile.missing_codes || [])],
    description: profile.description ?? '',
  };
}

export function buildDraftMapFromVariables(
  variables: DatasetVariableProfile[]
): Record<string, VariableDraftRow> {
  const map: Record<string, VariableDraftRow> = {};
  for (const v of variables) {
    map[v.column_name] = createDraftFromProfile(v);
  }
  return map;
}

function shallowEqualStringMap(
  a: Record<string, string>,
  b: Record<string, string>
): boolean {
  const aKeys = Object.keys(a);
  const bKeys = Object.keys(b);
  if (aKeys.length !== bKeys.length) return false;
  for (const k of aKeys) {
    if (!Object.prototype.hasOwnProperty.call(b, k) || a[k] !== b[k]) {
      return false;
    }
  }
  return true;
}

function equalStringArrays(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

function draftLabelChanged(
  profile: DatasetVariableProfile,
  draft: VariableDraftRow,
  preserveLabel: boolean
): boolean {
  const saved = profile.label ?? '';
  return preserveLabel ? draft.label !== saved : draft.label.trim() !== saved.trim();
}

export function isDraftRowDirty(
  profile: DatasetVariableProfile,
  draft: VariableDraftRow | undefined,
  preserveLabel = false
): boolean {
  if (!draft) return false;
  if (draft.effective_data_type !== profile.effective_data_type) return true;
  if (draft.clinical_role !== profile.clinical_role) return true;
  if (draftLabelChanged(profile, draft, preserveLabel)) return true;
  if (draft.unit.trim() !== (profile.unit ?? '').trim()) return true;
  if (draft.description.trim() !== (profile.description ?? '').trim()) return true;
  if (!shallowEqualStringMap(draft.value_labels, profile.value_labels ?? {})) return true;
  if (!equalStringArrays(draft.missing_codes, profile.missing_codes ?? [])) return true;
  return false;
}

export function buildDirtyUpdateItems(
  variables: DatasetVariableProfile[],
  drafts: Record<string, VariableDraftRow>,
  onlyColumnName?: string,
  preserveLabel = false
): DatasetVariableUpdateItem[] {
  const updates: DatasetVariableUpdateItem[] = [];
  for (const profile of variables) {
    if (onlyColumnName && profile.column_name !== onlyColumnName) {
      continue;
    }
    const draft = drafts[profile.column_name];
    if (!draft || !isDraftRowDirty(profile, draft, preserveLabel)) {
      continue;
    }
    const cleanedLabels: Record<string, string> = {};
    for (const [rawCode, rawMeaning] of Object.entries(draft.value_labels)) {
      const code = rawCode.trim();
      if (code) {
        cleanedLabels[code] = rawMeaning.trim();
      }
    }
    updates.push({
      column_name: profile.column_name,
      effective_data_type: draft.effective_data_type,
      ...(!preserveLabel || draftLabelChanged(profile, draft, preserveLabel)
        ? { label: (preserveLabel ? draft.label : draft.label.trim()) || null }
        : {}),
      unit: draft.unit.trim() || null,
      clinical_role: draft.clinical_role,
      value_labels: Object.keys(cleanedLabels).length > 0 ? cleanedLabels : null,
      missing_codes: draft.missing_codes
        .map((c) => c.trim())
        .filter((c, idx, arr) => c.length > 0 && arr.indexOf(c) === idx),
      description: draft.description.trim() || null,
    });
  }
  return updates;
}

export function filterVariablesBySearch(
  variables: DatasetVariableProfile[],
  drafts: Record<string, VariableDraftRow>,
  rawQuery: string
): DatasetVariableProfile[] {
  const needle = rawQuery.trim().toLowerCase();
  if (!needle) return variables;
  return variables.filter((v) => {
    const draft = drafts[v.column_name];
    const label = draft ? draft.label : v.label ?? '';
    const role = draft ? draft.clinical_role : v.clinical_role;
    const effType = draft ? draft.effective_data_type : v.effective_data_type;
    const roleLabel =
      CLINICAL_ROLE_OPTIONS.find((r) => r.value === role)?.label ?? role;
    return (
      v.column_name.toLowerCase().includes(needle) ||
      label.toLowerCase().includes(needle) ||
      role.toLowerCase().includes(needle) ||
      roleLabel.toLowerCase().includes(needle) ||
      effType.toLowerCase().includes(needle)
    );
  });
}

export function formatMissingRatePercent(missingRate: number): string {
  const pct = Number.isFinite(missingRate) ? missingRate * 100 : 0;
  return `${pct.toFixed(1)}%`;
}

export function formatCompletenessSummary(
  profile: Pick<
    DatasetVariableProfile,
    'missing_count' | 'total_count' | 'missing_rate' | 'null_missing_count' | 'sentinel_missing_count'
  >
): {
  headline: string;
  sentinelDetail: string | null;
} {
  const headline = `${profile.missing_count} / ${profile.total_count} (${formatMissingRatePercent(
    profile.missing_rate
  )})`;
  const sentinelDetail =
    profile.sentinel_missing_count > 0
      ? `空值: ${profile.null_missing_count} · 自定义缺失码: ${profile.sentinel_missing_count}`
      : null;
  return { headline, sentinelDetail };
}

export function formatQuantileValue(val: number): string {
  if (!Number.isFinite(val)) return '—';
  if (Number.isInteger(val)) return String(val);
  return Number(val.toFixed(2)).toString();
}

export function formatFiveNumberSummary(quantiles: NumericQuantiles | null): string {
  if (!quantiles) return '无有效数值';
  return [
    `Min ${formatQuantileValue(quantiles.min)}`,
    `P25 ${formatQuantileValue(quantiles.p25)}`,
    `Med ${formatQuantileValue(quantiles.median)}`,
    `P75 ${formatQuantileValue(quantiles.p75)}`,
    `Max ${formatQuantileValue(quantiles.max)}`,
  ].join(' · ');
}

export function detectCodebookFormatFromFilename(filename: string): CodebookExportFormat {
  return filename.trim().toLowerCase().endsWith('.csv') ? 'csv' : 'json';
}

// ============== Race-Condition & Stale-Request Epoch Guards ==============

export interface CodebookScopeSnapshot {
  projectId: string | null;
  datasetId: string | null;
  fileId: string | undefined;
}

export interface CodebookApiContract {
  getDatasetVariables: (
    datasetId: string,
    projectId: string,
    options?: { fileId?: string },
    signal?: AbortSignal
  ) => Promise<DatasetVariablesResponse>;
  updateDatasetVariables: (
    datasetId: string,
    variables: DatasetVariableUpdateItem[],
    projectId: string,
    options?: { fileId?: string },
    signal?: AbortSignal
  ) => Promise<DatasetVariablesResponse>;
  resetDatasetVariables: (
    datasetId: string,
    projectId: string,
    options?: {
      columnNames?: string[];
      resetTypeOnly?: boolean;
      fileId?: string;
    },
    signal?: AbortSignal
  ) => Promise<DatasetVariablesResponse>;
  importDatasetVariables: (
    datasetId: string,
    payload: { format: CodebookExportFormat; content: string },
    projectId: string,
    options?: { fileId?: string },
    signal?: AbortSignal
  ) => Promise<DatasetVariablesResponse>;
  exportDatasetVariables: (
    datasetId: string,
    format: CodebookExportFormat,
    projectId: string,
    options?: { fileId?: string },
    signal?: AbortSignal
  ) => Promise<{ content: string; filename: string; contentType: string }>;
}

export interface CodebookFileReaderLike<TFile = never, TEvent = void> {
  result: unknown;
  onload: ((ev: TEvent) => unknown) | null;
  onerror: ((ev: TEvent) => unknown) | null;
  abort: () => void;
  readAsText: (file: TFile) => void;
}

export interface MutableBox<T> {
  current: T;
}

/**
 * Tracks monotonic navigation (`loadSeq`) and mutation (`mutationSeq`) epochs tied to
 * `(projectId, datasetId, fileId)` on top of `ProjectEpochCoordinator`.
 *
 * Invariant (P1-A):
 * - ONLY navigation (`beginLoad`, `syncTarget`, `invalidateAll`, and `canonicalizeResolvedLoad`
 *   for the currently active load) may establish or change `activeScope` / `activeTargetKey`.
 * - Non-load operations (`save`, `reset`, `import`, `export`) MUST match the settled active scope
 *   (`activeTargetKey !== '' && !isLoadInFlight() && matchesActiveScope(scope)`) BEFORE issuing
 *   any `FileReader` or HTTP request, and NEVER overwrite `activeScope` or `loadSeq`.
 */
export class CodebookRequestGuard {
  private loadSeq = 0;
  private inFlightLoadSeq: number | null = null;
  private mutationSeq = 0;
  private activeTargetKey = '';
  private activeScope: CodebookScopeSnapshot = {
    projectId: null,
    datasetId: null,
    fileId: undefined,
  };
  private activeReader: CodebookFileReaderLike<unknown, unknown> | null = null;

  private static makeKey(scope: CodebookScopeSnapshot): string {
    return `${scope.projectId ?? ''}::${scope.datasetId ?? ''}::${scope.fileId ?? ''}`;
  }

  getActiveTargetKey(): string {
    return this.activeTargetKey;
  }

  getActiveScope(): CodebookScopeSnapshot {
    return { ...this.activeScope };
  }

  isLoadInFlight(): boolean {
    return this.inFlightLoadSeq !== null;
  }

  matchesActiveScope(scope: CodebookScopeSnapshot): boolean {
    if (
      !scope.projectId ||
      !scope.datasetId ||
      this.activeScope.projectId !== scope.projectId ||
      this.activeScope.datasetId !== scope.datasetId
    ) {
      return false;
    }
    if (scope.fileId === undefined) {
      return true;
    }
    return this.activeScope.fileId === scope.fileId;
  }

  syncTarget(scope: CodebookScopeSnapshot): void {
    const nextKey = CodebookRequestGuard.makeKey(scope);
    if (nextKey !== this.activeTargetKey) {
      this.loadSeq += 1;
      this.inFlightLoadSeq = null;
      this.mutationSeq += 1;
      this.activeScope = { ...scope };
      this.activeTargetKey = nextKey;
      this.abortActiveReader();
    }
  }

  beginLoad(scope: CodebookScopeSnapshot): { loadSeq: number; targetKey: string } {
    const targetKey = CodebookRequestGuard.makeKey(scope);
    this.loadSeq += 1;
    this.inFlightLoadSeq = this.loadSeq;
    this.mutationSeq += 1;
    this.activeScope = { ...scope };
    this.activeTargetKey = targetKey;
    this.abortActiveReader();
    return { loadSeq: this.loadSeq, targetKey };
  }

  finishLoad(loadSeq: number): void {
    if (this.inFlightLoadSeq === loadSeq) {
      this.inFlightLoadSeq = null;
    }
  }

  /**
   * Canonicalize an initially-unspecified `fileId: undefined` load scope to the backend's
   * resolved `resp.file_id` ONLY when `(loadSeq, expectedTargetKey)` is still the active load.
   */
  canonicalizeResolvedLoad(
    loadSeq: number,
    expectedTargetKey: string,
    resolvedFileId: string
  ): string | null {
    if (!this.isLoadCurrent(loadSeq, expectedTargetKey)) {
      return null;
    }
    const nextScope: CodebookScopeSnapshot = {
      projectId: this.activeScope.projectId,
      datasetId: this.activeScope.datasetId,
      fileId: resolvedFileId,
    };
    const canonicalKey = CodebookRequestGuard.makeKey(nextScope);
    this.activeScope = nextScope;
    this.activeTargetKey = canonicalKey;
    if (this.inFlightLoadSeq === loadSeq) {
      this.inFlightLoadSeq = null;
    }
    return canonicalKey;
  }

  isLoadCurrent(loadSeq: number, targetKey: string): boolean {
    return this.loadSeq === loadSeq && this.activeTargetKey === targetKey;
  }

  /**
   * Validate that `scope` matches the currently settled active scope WITHOUT changing
   * `activeScope`, `activeTargetKey`, or `loadSeq`. Returns `null` if no scope is active,
   * a load is in flight, or `scope` refers to a stale project/dataset/file.
   */
  beginMutation(scope: CodebookScopeSnapshot): {
    loadSeq: number;
    mutationSeq: number;
    targetKey: string;
    resolvedFileId: string | undefined;
  } | null {
    if (
      this.activeTargetKey === '' ||
      this.isLoadInFlight() ||
      !this.matchesActiveScope(scope)
    ) {
      return null;
    }
    this.mutationSeq += 1;
    this.abortActiveReader();
    return {
      loadSeq: this.loadSeq,
      mutationSeq: this.mutationSeq,
      targetKey: this.activeTargetKey,
      resolvedFileId: scope.fileId ?? this.activeScope.fileId,
    };
  }

  isMutationCurrent(loadSeq: number, mutationSeq: number, targetKey: string): boolean {
    return (
      !this.isLoadInFlight() &&
      this.loadSeq === loadSeq &&
      this.mutationSeq === mutationSeq &&
      this.activeTargetKey === targetKey
    );
  }

  verifyExportScope(scope: CodebookScopeSnapshot): {
    loadSeq: number;
    targetKey: string;
    resolvedFileId: string | undefined;
  } | null {
    if (
      this.activeTargetKey === '' ||
      this.isLoadInFlight() ||
      !this.matchesActiveScope(scope)
    ) {
      return null;
    }
    return {
      loadSeq: this.loadSeq,
      targetKey: this.activeTargetKey,
      resolvedFileId: scope.fileId ?? this.activeScope.fileId,
    };
  }

  isExportCurrent(loadSeq: number, targetKey: string): boolean {
    return (
      !this.isLoadInFlight() &&
      this.loadSeq === loadSeq &&
      this.activeTargetKey === targetKey
    );
  }

  attachReader<TFile, TEvent>(reader: CodebookFileReaderLike<TFile, TEvent>): void {
    this.abortActiveReader();
    this.activeReader = reader as unknown as CodebookFileReaderLike<unknown, unknown>;
  }

  clearReader<TFile, TEvent>(reader: CodebookFileReaderLike<TFile, TEvent>): void {
    if (this.activeReader === (reader as unknown as CodebookFileReaderLike<unknown, unknown>)) {
      this.activeReader = null;
    }
  }

  abortActiveReader(): void {
    const reader = this.activeReader;
    this.activeReader = null;
    if (reader) {
      try {
        reader.abort();
      } catch {
        // Ignore abort errors on settled FileReader instances
      }
    }
  }

  invalidateAll(): void {
    this.loadSeq += 1;
    this.inFlightLoadSeq = null;
    this.mutationSeq += 1;
    this.activeScope = { projectId: null, datasetId: null, fileId: undefined };
    this.activeTargetKey = '';
    this.abortActiveReader();
  }
}

export async function runLoadVariablesCodebookFlow(params: {
  scope: CodebookScopeSnapshot;
  coordinator: ProjectEpochCoordinator;
  guard: CodebookRequestGuard;
  api: Pick<CodebookApiContract, 'getDatasetVariables'>;
  onLoading: (loading: boolean) => void;
  onError: (message: string | null) => void;
  onResolved: (data: DatasetVariablesResponse) => void;
}): Promise<{ committed: boolean }> {
  const { scope, coordinator, guard, api, onLoading, onError, onResolved } = params;
  if (!scope.projectId || !scope.datasetId) {
    return { committed: false };
  }

  coordinator.abortKeys(['datasetVariablesMutate', 'datasetVariablesExport']);
  const { loadSeq, targetKey } = guard.beginLoad(scope);
  let currentTargetKey = targetKey;
  const op = coordinator.beginOperation('datasetVariablesLoad', scope.projectId);
  if (!op.isCurrent()) {
    guard.finishLoad(loadSeq);
    op.release();
    return { committed: false };
  }

  const isLive = () => op.isCurrent() && guard.isLoadCurrent(loadSeq, currentTargetKey);

  onLoading(true);
  onError(null);

  try {
    const resp = await api.getDatasetVariables(
      scope.datasetId,
      scope.projectId,
      { fileId: scope.fileId },
      op.signal
    );
    if (
      !isLive() ||
      resp.project_id !== scope.projectId ||
      resp.dataset_id !== scope.datasetId ||
      (scope.fileId !== undefined && resp.file_id !== scope.fileId)
    ) {
      return { committed: false };
    }
    const canonicalKey = guard.canonicalizeResolvedLoad(loadSeq, currentTargetKey, resp.file_id);
    if (!canonicalKey) {
      return { committed: false };
    }
    currentTargetKey = canonicalKey;
    onResolved(resp);
    return { committed: true };
  } catch (err) {
    if (!isLive() || isAbortError(err)) {
      return { committed: false };
    }
    onError(err instanceof Error ? err.message : '加载临床变量字典失败');
    return { committed: false };
  } finally {
    guard.finishLoad(loadSeq);
    if (isLive()) {
      onLoading(false);
    }
    op.release();
  }
}

export async function runSaveVariablesCodebookFlow(params: {
  scope: CodebookScopeSnapshot;
  updates: DatasetVariableUpdateItem[];
  coordinator: ProjectEpochCoordinator;
  guard: CodebookRequestGuard;
  api: Pick<CodebookApiContract, 'updateDatasetVariables'>;
  onSaving: (saving: boolean) => void;
  onError: (message: string | null) => void;
  onSaved: (data: DatasetVariablesResponse) => void;
}): Promise<{ committed: boolean }> {
  const { scope, updates, coordinator, guard, api, onSaving, onError, onSaved } = params;
  if (!scope.projectId || !scope.datasetId || updates.length === 0) {
    return { committed: false };
  }

  const token = guard.beginMutation(scope);
  if (!token) {
    return { committed: false };
  }

  const capturedEpoch = coordinator.currentEpoch;
  const op = coordinator.beginOperation('datasetVariablesMutate', scope.projectId);
  if (!op.isCurrent()) {
    op.release();
    return { committed: false };
  }

  const isLive = () =>
    op.isCurrent() &&
    coordinator.currentEpoch === capturedEpoch &&
    guard.isMutationCurrent(token.loadSeq, token.mutationSeq, token.targetKey);

  onSaving(true);
  onError(null);

  try {
    const resp = await api.updateDatasetVariables(
      scope.datasetId,
      updates,
      scope.projectId,
      { fileId: token.resolvedFileId },
      op.signal
    );
    if (
      !isLive() ||
      resp.project_id !== scope.projectId ||
      resp.dataset_id !== scope.datasetId ||
      (token.resolvedFileId !== undefined && resp.file_id !== token.resolvedFileId)
    ) {
      return { committed: false };
    }
    onSaved(resp);
    return { committed: true };
  } catch (err) {
    if (!isLive() || isAbortError(err)) {
      return { committed: false };
    }
    onError(err instanceof Error ? err.message : '保存变量字典失败');
    return { committed: false };
  } finally {
    if (isLive()) {
      onSaving(false);
    }
    op.release();
  }
}

export async function runResetVariablesCodebookFlow(params: {
  scope: CodebookScopeSnapshot;
  columnNames?: string[];
  resetTypeOnly?: boolean;
  coordinator: ProjectEpochCoordinator;
  guard: CodebookRequestGuard;
  api: Pick<CodebookApiContract, 'resetDatasetVariables'>;
  onSaving: (saving: boolean) => void;
  onError: (message: string | null) => void;
  onReset: (data: DatasetVariablesResponse) => void;
}): Promise<{ committed: boolean }> {
  const {
    scope,
    columnNames,
    resetTypeOnly = false,
    coordinator,
    guard,
    api,
    onSaving,
    onError,
    onReset,
  } = params;
  if (!scope.projectId || !scope.datasetId) {
    return { committed: false };
  }

  const token = guard.beginMutation(scope);
  if (!token) {
    return { committed: false };
  }

  const capturedEpoch = coordinator.currentEpoch;
  const op = coordinator.beginOperation('datasetVariablesMutate', scope.projectId);
  if (!op.isCurrent()) {
    op.release();
    return { committed: false };
  }

  const isLive = () =>
    op.isCurrent() &&
    coordinator.currentEpoch === capturedEpoch &&
    guard.isMutationCurrent(token.loadSeq, token.mutationSeq, token.targetKey);

  onSaving(true);
  onError(null);

  try {
    const resp = await api.resetDatasetVariables(
      scope.datasetId,
      scope.projectId,
      {
        columnNames,
        resetTypeOnly,
        fileId: token.resolvedFileId,
      },
      op.signal
    );
    if (
      !isLive() ||
      resp.project_id !== scope.projectId ||
      resp.dataset_id !== scope.datasetId ||
      (token.resolvedFileId !== undefined && resp.file_id !== token.resolvedFileId)
    ) {
      return { committed: false };
    }
    onReset(resp);
    return { committed: true };
  } catch (err) {
    if (!isLive() || isAbortError(err)) {
      return { committed: false };
    }
    onError(err instanceof Error ? err.message : '重置字段类型失败');
    return { committed: false };
  } finally {
    if (isLive()) {
      onSaving(false);
    }
    op.release();
  }
}

export async function runExportVariablesCodebookFlow(params: {
  scope: CodebookScopeSnapshot;
  format: CodebookExportFormat;
  coordinator: ProjectEpochCoordinator;
  guard: CodebookRequestGuard;
  api: Pick<CodebookApiContract, 'exportDatasetVariables'>;
  onExporting: (exporting: boolean) => void;
  onError: (message: string | null) => void;
  onExported: (result: { content: string; filename: string; contentType: string }) => void;
}): Promise<{ committed: boolean }> {
  const { scope, format, coordinator, guard, api, onExporting, onError, onExported } = params;
  if (!scope.projectId || !scope.datasetId) {
    return { committed: false };
  }

  const token = guard.verifyExportScope(scope);
  if (!token) {
    return { committed: false };
  }

  const capturedEpoch = coordinator.currentEpoch;
  const op = coordinator.beginOperation('datasetVariablesExport', scope.projectId);
  if (!op.isCurrent()) {
    op.release();
    return { committed: false };
  }

  const isLive = () =>
    op.isCurrent() &&
    coordinator.currentEpoch === capturedEpoch &&
    guard.isExportCurrent(token.loadSeq, token.targetKey);

  onExporting(true);
  onError(null);

  try {
    const exported = await api.exportDatasetVariables(
      scope.datasetId,
      format,
      scope.projectId,
      { fileId: token.resolvedFileId },
      op.signal
    );
    if (!isLive()) {
      return { committed: false };
    }
    onExported(exported);
    return { committed: true };
  } catch (err) {
    if (!isLive() || isAbortError(err)) {
      return { committed: false };
    }
    onError(err instanceof Error ? err.message : '导出变量字典失败');
    return { committed: false };
  } finally {
    if (isLive()) {
      onExporting(false);
    }
    op.release();
  }
}

/**
 * Epoch-, target-, and `FileReader`-guarded codebook file import flow (`.json` / `.csv`).
 * Ensures that switching projects, datasets, or files while `FileReader` is reading OR while
 * `importDatasetVariables` is in flight aborts and drops the stale import completely without
 * calling the backend API or disturbing any pending navigation load.
 */
export function startGuardedCodebookFileImport<TFile extends { name: string }, TEvent = void>(
  params: {
    file: TFile;
    scope: CodebookScopeSnapshot;
    mountedRef: MutableBox<boolean>;
    coordinator: ProjectEpochCoordinator;
    guard: CodebookRequestGuard;
    createReader: () => CodebookFileReaderLike<TFile, TEvent>;
    api: Pick<CodebookApiContract, 'importDatasetVariables'>;
    onSaving: (saving: boolean) => void;
    onError: (message: string | null) => void;
    onImported: (data: DatasetVariablesResponse) => void;
  }
): { promise: Promise<{ committed: boolean }> } {
  const {
    file,
    scope,
    mountedRef,
    coordinator,
    guard,
    createReader,
    api,
    onSaving,
    onError,
    onImported,
  } = params;

  if (!scope.projectId || !scope.datasetId) {
    return { promise: Promise.resolve({ committed: false }) };
  }

  const token = guard.beginMutation(scope);
  if (!token) {
    return { promise: Promise.resolve({ committed: false }) };
  }

  const projectId = scope.projectId;
  const datasetId = scope.datasetId;
  const format = detectCodebookFormatFromFilename(file.name);
  const capturedEpoch = coordinator.currentEpoch;
  const op = coordinator.beginOperation('datasetVariablesMutate', projectId);

  if (!op.isCurrent()) {
    op.release();
    return { promise: Promise.resolve({ committed: false }) };
  }

  const isLive = () =>
    mountedRef.current === true &&
    op.isCurrent() &&
    coordinator.currentEpoch === capturedEpoch &&
    guard.isMutationCurrent(token.loadSeq, token.mutationSeq, token.targetKey);

  onSaving(true);
  onError(null);

  const reader = createReader();
  guard.attachReader(reader);

  const onSignalAbort = () => {
    guard.clearReader(reader);
    try {
      reader.abort();
    } catch {
      // Ignore abort errors
    }
  };
  op.signal.addEventListener('abort', onSignalAbort, { once: true });

  const promise = new Promise<{ committed: boolean }>((resolve) => {
    reader.onload = async () => {
      guard.clearReader(reader);
      if (!isLive()) {
        op.signal.removeEventListener('abort', onSignalAbort);
        op.release();
        resolve({ committed: false });
        return;
      }

      const rawText = reader.result;
      if (typeof rawText !== 'string') {
        if (isLive()) {
          onSaving(false);
          onError('无法读取导入的字典文件内容');
        }
        op.signal.removeEventListener('abort', onSignalAbort);
        op.release();
        resolve({ committed: false });
        return;
      }

      try {
        const resp = await api.importDatasetVariables(
          datasetId,
          { format, content: rawText },
          projectId,
          { fileId: token.resolvedFileId },
          op.signal
        );
        if (
          !isLive() ||
          resp.project_id !== projectId ||
          resp.dataset_id !== datasetId ||
          (token.resolvedFileId !== undefined && resp.file_id !== token.resolvedFileId)
        ) {
          resolve({ committed: false });
          return;
        }
        onImported(resp);
        resolve({ committed: true });
      } catch (err) {
        if (!isLive() || isAbortError(err)) {
          resolve({ committed: false });
          return;
        }
        onError(err instanceof Error ? err.message : '导入临床变量字典失败');
        resolve({ committed: false });
      } finally {
        if (isLive()) {
          onSaving(false);
        }
        op.signal.removeEventListener('abort', onSignalAbort);
        op.release();
      }
    };

    reader.onerror = () => {
      guard.clearReader(reader);
      if (isLive()) {
        onSaving(false);
        onError('读取本地字典文件失败');
      }
      op.signal.removeEventListener('abort', onSignalAbort);
      op.release();
      resolve({ committed: false });
    };

    reader.readAsText(file);
  });

  return { promise };
}
