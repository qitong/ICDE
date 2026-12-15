import type {
  AppState,
  CohortAdjudicationDecision,
  CohortConfirmRequest,
  CohortConfirmResponse,
  CohortConsortSummary,
  CohortCriterionInput,
  CohortCriterionType,
  CohortDateAdjudicationInput,
  CohortDraftCompareResponse,
  CohortDraftDetail,
  CohortDraftSummary,
  CohortNLParseResponse,
  CohortOperator,
  CohortStepConsortResult,
  CompiledCohortStep,
  DatasetVariableProfile,
  DatasetVariablesResponse,
  VariableDataType,
} from '../types';
import { isTabularFileType } from './variablesCodebook';
import { isAbortError, ProjectEpochCoordinator } from './workspaceState';

export const COHORT_GOVERNANCE_FOOTNOTE =
  'CONSORT 主干严格按「先全纳入 → 后全排除」顺序排他扣减；空值与 #17 自定义缺失码归入「因缺失未评估」默认不入组；不完整临床日期进入「待评估组」须逐例人工裁定后方可固化（零自动补日/补月）；当前仅限 100% SYN-* 合成数据。';

export const COHORT_OPERATOR_OPTIONS: Array<{
  value: CohortOperator;
  label: string;
  shortLabel: string;
}> = [
  { value: 'eq', label: '等于 (=)', shortLabel: '=' },
  { value: 'neq', label: '不等于 (!=)', shortLabel: '!=' },
  { value: 'gte', label: '大于等于 (>=)', shortLabel: '>=' },
  { value: 'gt', label: '大于 (>)', shortLabel: '>' },
  { value: 'lte', label: '小于等于 (<=)', shortLabel: '<=' },
  { value: 'lt', label: '小于 (<)', shortLabel: '<' },
  { value: 'between', label: '区间介于 (between)', shortLabel: '介于' },
  { value: 'in', label: '属于集合 (in)', shortLabel: '∈' },
  { value: 'not_in', label: '不属于集合 (not_in)', shortLabel: '∉' },
  { value: 'not_null', label: '非空 (not_null)', shortLabel: '非空' },
  { value: 'is_null', label: '为空 (is_null)', shortLabel: '为空' },
];

const RANGE_EXCLUDED_OPERATORS = new Set<CohortOperator>([
  'gt',
  'gte',
  'lt',
  'lte',
  'between',
]);

export interface CohortTargetScope {
  projectId: string | null;
  datasetId: string | null;
  fileId: string | undefined;
}

export interface BuilderCriterionRow {
  localId: string;
  stepId?: string;
  criterionType: CohortCriterionType;
  columnName: string;
  operator: CohortOperator;
  valueText: string;
  secondValueText: string;
  label?: string;
}

export interface ConsortConservationCheck {
  stepsAllConserved: boolean;
  globalConserved: boolean;
  expectedN0: number;
  computedRhsTotal: number;
  violatedStepIds: string[];
}

export type CohortDrawerBranch =
  | 'pending'
  | 'rule'
  | 'missing'
  | 'partial_excluded'
  | 'partial_passed';

export type CohortGuardChannel =
  | 'bootstrap'
  | 'listDrafts'
  | 'selectDraft'
  | 'preview'
  | 'nlParse'
  | 'draftMutation'
  | 'adjudicate'
  | 'compare'
  | 'confirm';

export interface CohortBeginOptions {
  draftId?: string | null;
  compareKey?: string;
}

export function isCohortTabAvailable(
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

export function resolveActiveCohortTarget(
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

export function isFreeTextVariableDisabled(
  variable: Pick<DatasetVariableProfile, 'effective_data_type'>
): boolean {
  const eff = (variable.effective_data_type || '').trim().toLowerCase();
  return eff === 'text' || eff === 'free_text';
}

export function getAllowedOperatorsForDataType(
  dataType: VariableDataType | string | undefined
): Array<{ value: CohortOperator; label: string; shortLabel: string }> {
  const norm = (dataType || '').trim().toLowerCase();
  if (norm === 'numeric' || norm === 'date' || norm === 'ordinal') {
    return COHORT_OPERATOR_OPTIONS;
  }
  return COHORT_OPERATOR_OPTIONS.filter((opt) => !RANGE_EXCLUDED_OPERATORS.has(opt.value));
}

export function normalizeBuilderRowsOrder(rows: BuilderCriterionRow[]): BuilderCriterionRow[] {
  const inclusions = rows.filter((r) => r.criterionType === 'inclusion');
  const exclusions = rows.filter((r) => r.criterionType === 'exclusion');
  return [...inclusions, ...exclusions];
}

export function createDefaultBuilderRow(
  criterionType: CohortCriterionType,
  variables: DatasetVariableProfile[],
  subjectKey: string | null | undefined,
  seqSeed: number
): BuilderCriterionRow {
  const selectable = variables.filter(
    (v) => !isFreeTextVariableDisabled(v) && v.column_name !== subjectKey
  );
  const chosen = selectable[0] ?? variables.find((v) => !isFreeTextVariableDisabled(v));
  const colName = chosen ? chosen.column_name : '';
  const effType = chosen?.effective_data_type ?? 'categorical';
  const defaultOp: CohortOperator = effType === 'numeric' ? 'gte' : 'eq';
  let defaultVal = '';
  if (chosen?.value_labels) {
    const keys = Object.keys(chosen.value_labels);
    if (keys.length > 0) {
      defaultVal = keys[0];
    }
  } else if (chosen?.frequencies && chosen.frequencies.length > 0) {
    defaultVal = chosen.frequencies[0].value;
  } else if (effType === 'date') {
    defaultVal = '2025-01-01';
  } else if (effType === 'numeric') {
    defaultVal = chosen?.quantiles ? String(chosen.quantiles.min) : '18';
  }

  return {
    localId: `row_${criterionType}_${seqSeed}`,
    criterionType,
    columnName: colName,
    operator: defaultOp,
    valueText: defaultVal,
    secondValueText: effType === 'date' ? '2025-12-31' : '75',
  };
}

export function compiledStepToBuilderRow(
  step: CompiledCohortStep,
  fallbackIndex: number
): BuilderCriterionRow {
  const primaryCond = step.conditions[0];
  const colName = step.column_name || primaryCond?.column_name || '';
  const op: CohortOperator = step.operator || primaryCond?.operator || 'eq';
  const rawVal = step.value !== undefined ? step.value : primaryCond?.value;

  let valueText = '';
  let secondValueText = '';
  if (op === 'between' && Array.isArray(rawVal) && rawVal.length === 2) {
    valueText = String(rawVal[0] ?? '');
    secondValueText = String(rawVal[1] ?? '');
  } else if ((op === 'in' || op === 'not_in') && Array.isArray(rawVal)) {
    valueText = rawVal.map((item) => String(item)).join(', ');
  } else if (rawVal !== null && rawVal !== undefined) {
    valueText = String(rawVal);
  }

  return {
    localId: step.step_id || `row_${fallbackIndex}`,
    stepId: step.step_id,
    criterionType: step.criterion_type,
    columnName: colName,
    operator: op,
    valueText,
    secondValueText,
    label: step.label,
  };
}

function coerceScalarByType(rawText: string, dataType: string | undefined): unknown {
  const trimmed = rawText.trim();
  if (dataType === 'numeric') {
    if (!trimmed) return '';
    const parsed = Number(trimmed);
    return Number.isFinite(parsed) ? parsed : trimmed;
  }
  return trimmed;
}

export function builderRowsToCriteriaPayload(
  rows: BuilderCriterionRow[],
  variablesByCol: Record<string, DatasetVariableProfile>
): CohortCriterionInput[] {
  const ordered = normalizeBuilderRowsOrder(rows);
  return ordered.map((row) => {
    const profile = variablesByCol[row.columnName];
    const effType = profile?.effective_data_type;
    let value: unknown = null;

    if (row.operator === 'is_null' || row.operator === 'not_null') {
      value = null;
    } else if (row.operator === 'between') {
      const useNumeric = effType === 'numeric' || effType === 'ordinal';
      value = [
        coerceScalarByType(row.valueText, useNumeric ? 'numeric' : effType),
        coerceScalarByType(row.secondValueText, useNumeric ? 'numeric' : effType),
      ];
    } else if (row.operator === 'in' || row.operator === 'not_in') {
      const tokens = row.valueText
        .split(/[,，]+/)
        .map((t) => t.trim())
        .filter((t) => t.length > 0);
      value = tokens.map((tok) => coerceScalarByType(tok, effType));
    } else {
      const useNumeric =
        effType === 'numeric' ||
        (effType === 'ordinal' && RANGE_EXCLUDED_OPERATORS.has(row.operator));
      value = coerceScalarByType(row.valueText, useNumeric ? 'numeric' : effType);
    }

    const payload: CohortCriterionInput = {
      criterion_type: row.criterionType,
      column_name: row.columnName,
      operator: row.operator,
      value,
    };
    if (row.stepId) {
      payload.step_id = row.stepId;
    }
    return payload;
  });
}

export function verifyConsortConservation(
  consort: Pick<
    CohortConsortSummary,
    | 'n0'
    | 'n_final'
    | 'total_rule_excluded_count'
    | 'total_missing_excluded_count'
    | 'total_pending_adjudication_count'
    | 'total_partial_date_excluded_count'
    | 'steps'
  >
): ConsortConservationCheck {
  const violatedStepIds: string[] = [];
  for (let i = 0; i < consort.steps.length; i++) {
    const step = consort.steps[i];
    const stepRhs =
      step.n_out +
      step.rule_excluded_count +
      step.missing_excluded_count +
      step.partial_date_pending_count +
      step.partial_date_excluded_count;
    const prevOut = i === 0 ? consort.n0 : consort.steps[i - 1].n_out;
    if (step.n_in !== prevOut || step.n_in !== stepRhs) {
      violatedStepIds.push(step.step_id);
    }
  }

  const computedRhsTotal =
    consort.n_final +
    consort.total_rule_excluded_count +
    consort.total_missing_excluded_count +
    consort.total_pending_adjudication_count +
    consort.total_partial_date_excluded_count;

  const finalMatchesLastStep =
    consort.steps.length === 0
      ? consort.n_final === consort.n0
      : consort.n_final === consort.steps[consort.steps.length - 1].n_out;

  return {
    stepsAllConserved: violatedStepIds.length === 0,
    globalConserved: computedRhsTotal === consort.n0 && finalMatchesLastStep,
    expectedN0: consort.n0,
    computedRhsTotal,
    violatedStepIds,
  };
}

export function formatMarginalHitBadge(
  step: Pick<CohortStepConsortResult, 'marginal_hit_count' | 'n0'>
): string {
  return `独立边缘命中: ${step.marginal_hit_count} / ${step.n0}`;
}

export function getAdjudicationActionLabels(criterionType: CohortCriterionType): {
  passLabel: string;
  excludeLabel: string;
} {
  if (criterionType === 'inclusion') {
    return {
      passLabel: '判定满足本条纳入（继续后续步骤）',
      excludeLabel: '判定不满足（本步筛除）',
    };
  }
  return {
    passLabel: '判定未触发本条排除（继续后续步骤）',
    excludeLabel: '判定触发排除（本步排除）',
  };
}

/**
 * Per-(projectId, datasetId, fileId) monotonic sequence + AbortController guard preventing
 * stale Cohort preview, draft load, NL parse, adjudication, compare, or confirm responses from
 * leaking across rapid switches or out-of-order network completions.
 */
export class CohortRequestGuard {
  private static readonly DRAFT_SCOPED_CHANNELS: ReadonlyArray<CohortGuardChannel> = [
    'selectDraft',
    'preview',
    'nlParse',
    'draftMutation',
    'adjudicate',
    'compare',
    'confirm',
  ];
  private static readonly DRAFT_SCOPED_SET = new Set<CohortGuardChannel>(
    CohortRequestGuard.DRAFT_SCOPED_CHANNELS
  );

  private activeScopeKey = '';
  private targetEpoch = 0;
  private activeDraftId: string | null = null;
  private draftEpoch = 0;
  private activeCompareKey = '';
  private channelSeq = new Map<CohortGuardChannel, number>();
  private channelControllers = new Map<CohortGuardChannel, AbortController>();

  private static buildKey(scope: CohortTargetScope): string {
    return `${scope.projectId ?? ''}::${scope.datasetId ?? ''}::${scope.fileId ?? ''}`;
  }

  private static normalizeDraftId(draftId: string | null | undefined): string | null {
    return draftId && draftId.trim() ? draftId.trim() : null;
  }

  syncTarget(scope: CohortTargetScope): void {
    const nextKey = CohortRequestGuard.buildKey(scope);
    if (nextKey !== this.activeScopeKey) {
      this.activeScopeKey = nextKey;
      this.targetEpoch += 1;
      this.activeDraftId = null;
      this.draftEpoch += 1;
      this.activeCompareKey = '';
      this.abortAllChannels();
    }
  }

  syncDraft(draftId: string | null | undefined): void {
    const normalized = CohortRequestGuard.normalizeDraftId(draftId);
    if (normalized !== this.activeDraftId) {
      this.activeDraftId = normalized;
      this.draftEpoch += 1;
      this.activeCompareKey = '';
      this.abortChannels(CohortRequestGuard.DRAFT_SCOPED_CHANNELS);
    }
  }

  syncComparePair(
    v1DraftId: string | null | undefined,
    v2DraftId: string | null | undefined
  ): void {
    const v1 = v1DraftId && v1DraftId.trim() ? v1DraftId.trim() : '';
    const v2 = v2DraftId && v2DraftId.trim() ? v2DraftId.trim() : '';
    const nextKey = v1 && v2 ? `${v1}::${v2}` : '';
    if (nextKey !== this.activeCompareKey) {
      this.activeCompareKey = nextKey;
      this.abortChannels(['compare']);
    }
  }

  getActiveDraftId(): string | null {
    return this.activeDraftId;
  }

  canonicalizeResolvedFileId(
    requestedScope: CohortTargetScope,
    resolvedFileId: string
  ): void {
    if (requestedScope.fileId) {
      return;
    }
    const requestedKey = CohortRequestGuard.buildKey(requestedScope);
    if (this.activeScopeKey === requestedKey && resolvedFileId) {
      this.activeScopeKey = CohortRequestGuard.buildKey({
        projectId: requestedScope.projectId,
        datasetId: requestedScope.datasetId,
        fileId: resolvedFileId,
      });
    }
  }

  invalidateAll(): void {
    this.targetEpoch += 1;
    this.draftEpoch += 1;
    this.activeScopeKey = '';
    this.activeDraftId = null;
    this.activeCompareKey = '';
    this.abortAllChannels();
  }

  private abortChannels(channels: ReadonlyArray<CohortGuardChannel>): void {
    for (const ch of channels) {
      const ctrl = this.channelControllers.get(ch);
      if (ctrl) {
        this.channelControllers.delete(ch);
        ctrl.abort();
      }
    }
  }

  private abortAllChannels(): void {
    const controllers = Array.from(this.channelControllers.values());
    this.channelControllers.clear();
    for (const ctrl of controllers) {
      ctrl.abort();
    }
  }

  begin(
    channel: CohortGuardChannel,
    scope: CohortTargetScope,
    coordinator: ProjectEpochCoordinator,
    options?: CohortBeginOptions
  ): {
    signal: AbortSignal;
    isCurrent: () => boolean;
    shouldClearLoading: () => boolean;
    release: () => void;
  } {
    const expectedKey = CohortRequestGuard.buildKey(scope);
    if (!this.activeScopeKey) {
      this.activeScopeKey = expectedKey;
    }

    const isDraftScopedChannel = CohortRequestGuard.DRAFT_SCOPED_SET.has(channel);
    const hasDraftScope = options !== undefined && 'draftId' in options;
    const expectedDraftId = hasDraftScope
      ? CohortRequestGuard.normalizeDraftId(options?.draftId)
      : null;
    if (hasDraftScope && this.activeDraftId === null && expectedDraftId !== null) {
      this.activeDraftId = expectedDraftId;
    }

    const hasCompareScope = Boolean(options?.compareKey);
    const expectedCompareKey = options?.compareKey ?? '';
    if (hasCompareScope) {
      this.activeCompareKey = expectedCompareKey;
    }

    const capturedTargetEpoch = this.targetEpoch;
    const capturedDraftEpoch = this.draftEpoch;
    const nextSeq = (this.channelSeq.get(channel) ?? 0) + 1;
    this.channelSeq.set(channel, nextSeq);

    const prevCtrl = this.channelControllers.get(channel);
    if (prevCtrl) {
      prevCtrl.abort();
    }

    const op = coordinator.beginOperation(undefined, scope.projectId);
    const localController = op.controller;
    this.channelControllers.set(channel, localController);

    const isScopeMatch = () => {
      if (this.activeScopeKey === expectedKey) {
        return true;
      }
      if (!scope.fileId && scope.projectId && scope.datasetId) {
        const prefix = `${scope.projectId}::${scope.datasetId}::`;
        return this.activeScopeKey.startsWith(prefix);
      }
      return false;
    };

    const isDraftMatch = () => {
      if (isDraftScopedChannel && this.draftEpoch !== capturedDraftEpoch) {
        return false;
      }
      if (!hasDraftScope) {
        return true;
      }
      return this.draftEpoch === capturedDraftEpoch && this.activeDraftId === expectedDraftId;
    };

    const isCompareMatch = () => {
      if (!hasCompareScope) {
        return true;
      }
      return this.activeCompareKey === expectedCompareKey;
    };

    return {
      signal: localController.signal,
      isCurrent: () =>
        !localController.signal.aborted &&
        op.isCurrent() &&
        this.targetEpoch === capturedTargetEpoch &&
        this.channelSeq.get(channel) === nextSeq &&
        isScopeMatch() &&
        isDraftMatch() &&
        isCompareMatch(),
      shouldClearLoading: () => {
        const activeCtrl = this.channelControllers.get(channel);
        return activeCtrl === undefined || activeCtrl === localController;
      },
      release: () => {
        if (this.channelControllers.get(channel) === localController) {
          this.channelControllers.delete(channel);
        }
        op.release();
      },
    };
  }
}

export interface CohortApiClient {
  getDatasetVariables: (
    datasetId: string,
    projectId: string,
    options?: { fileId?: string },
    signal?: AbortSignal
  ) => Promise<DatasetVariablesResponse>;
  listCohortDrafts: (
    datasetId: string,
    projectId: string,
    options?: { fileId?: string },
    signal?: AbortSignal
  ) => Promise<CohortDraftSummary[]>;
  previewDatasetCohort: (
    datasetId: string,
    payload: {
      criteria: CohortCriterionInput[];
      file_id?: string;
      subject_key?: string;
    },
    projectId: string,
    signal?: AbortSignal
  ) => Promise<CohortConsortSummary>;
  parseCohortNaturalLanguage: (
    datasetId: string,
    payload: { prompt: string; file_id?: string; subject_key?: string },
    projectId: string,
    signal?: AbortSignal
  ) => Promise<CohortNLParseResponse>;
  createCohortDraft: (
    datasetId: string,
    payload: {
      name: string;
      description?: string;
      nl_prompt?: string;
      file_id?: string;
      subject_key?: string;
      criteria: CohortCriterionInput[];
    },
    projectId: string,
    signal?: AbortSignal
  ) => Promise<CohortDraftDetail>;
  getCohortDraft: (
    draftId: string,
    projectId: string,
    signal?: AbortSignal
  ) => Promise<CohortDraftDetail>;
  updateCohortDraft: (
    draftId: string,
    payload: {
      name?: string;
      description?: string;
      nl_prompt?: string;
      file_id?: string;
      subject_key?: string;
      criteria?: CohortCriterionInput[];
    },
    projectId: string,
    signal?: AbortSignal
  ) => Promise<CohortDraftDetail>;
  deleteCohortDraft: (
    draftId: string,
    projectId: string,
    signal?: AbortSignal
  ) => Promise<void>;
  upsertCohortDateAdjudications: (
    draftId: string,
    items: CohortDateAdjudicationInput[],
    projectId: string,
    signal?: AbortSignal
  ) => Promise<CohortDraftDetail>;
  compareCohortDrafts: (
    v1DraftId: string,
    v2DraftId: string,
    projectId: string,
    signal?: AbortSignal
  ) => Promise<CohortDraftCompareResponse>;
  confirmCohortDraft: (
    draftId: string,
    payload: CohortConfirmRequest,
    projectId: string,
    signal?: AbortSignal
  ) => Promise<CohortConfirmResponse>;
}

export async function runCohortBootstrapFlow(params: {
  scope: CohortTargetScope;
  coordinator: ProjectEpochCoordinator;
  guard: CohortRequestGuard;
  api: Pick<
    CohortApiClient,
    'getDatasetVariables' | 'listCohortDrafts' | 'previewDatasetCohort'
  >;
  onLoading: (loading: boolean) => void;
  onError: (msg: string | null) => void;
  onResolved: (result: {
    variablesResp: DatasetVariablesResponse;
    drafts: CohortDraftSummary[];
    initialConsort: CohortConsortSummary;
  }) => void;
}): Promise<boolean> {
  const { scope, coordinator, guard, api, onLoading, onError, onResolved } = params;
  if (!scope.projectId || !scope.datasetId) {
    return false;
  }

  const handle = guard.begin('bootstrap', scope, coordinator);
  if (!handle.isCurrent()) {
    handle.release();
    return false;
  }

  onLoading(true);
  onError(null);

  try {
    const variablesResp = await api.getDatasetVariables(
      scope.datasetId,
      scope.projectId,
      scope.fileId ? { fileId: scope.fileId } : undefined,
      handle.signal
    );
    if (!handle.isCurrent()) {
      return false;
    }

    guard.canonicalizeResolvedFileId(scope, variablesResp.file_id);

    const [drafts, initialConsort] = await Promise.all([
      api.listCohortDrafts(
        scope.datasetId,
        scope.projectId,
        { fileId: variablesResp.file_id },
        handle.signal
      ),
      api.previewDatasetCohort(
        scope.datasetId,
        { criteria: [], file_id: variablesResp.file_id },
        scope.projectId,
        handle.signal
      ),
    ]);

    if (!handle.isCurrent()) {
      return false;
    }

    onResolved({ variablesResp, drafts, initialConsort });
    return true;
  } catch (err) {
    if (!handle.isCurrent() || isAbortError(err)) {
      return false;
    }
    onError(err instanceof Error ? err.message : '加载数据集入排元数据失败');
    return false;
  } finally {
    if (handle.shouldClearLoading()) {
      onLoading(false);
    }
    handle.release();
  }
}

export async function runCohortPreviewFlow(params: {
  scope: CohortTargetScope;
  criteria: CohortCriterionInput[];
  subjectKey?: string;
  coordinator: ProjectEpochCoordinator;
  guard: CohortRequestGuard;
  api: Pick<CohortApiClient, 'previewDatasetCohort'>;
  onLoading: (loading: boolean) => void;
  onError: (msg: string | null) => void;
  onResolved: (consort: CohortConsortSummary) => void;
}): Promise<CohortConsortSummary | null> {
  const { scope, criteria, subjectKey, coordinator, guard, api, onLoading, onError, onResolved } =
    params;
  if (!scope.projectId || !scope.datasetId) {
    return null;
  }

  const handle = guard.begin('preview', scope, coordinator);
  if (!handle.isCurrent()) {
    handle.release();
    return null;
  }

  onLoading(true);
  onError(null);

  try {
    const consort = await api.previewDatasetCohort(
      scope.datasetId,
      {
        criteria,
        file_id: scope.fileId,
        subject_key: subjectKey,
      },
      scope.projectId,
      handle.signal
    );
    if (!handle.isCurrent()) {
      return null;
    }
    onResolved(consort);
    return consort;
  } catch (err) {
    if (!handle.isCurrent() || isAbortError(err)) {
      return null;
    }
    onError(err instanceof Error ? err.message : 'CONSORT 纳排预览计算失败');
    return null;
  } finally {
    if (handle.shouldClearLoading()) {
      onLoading(false);
    }
    handle.release();
  }
}

export async function runCohortListDraftsFlow(params: {
  scope: CohortTargetScope;
  coordinator: ProjectEpochCoordinator;
  guard: CohortRequestGuard;
  api: Pick<CohortApiClient, 'listCohortDrafts'>;
  onResolved: (drafts: CohortDraftSummary[]) => void;
}): Promise<CohortDraftSummary[] | null> {
  const { scope, coordinator, guard, api, onResolved } = params;
  if (!scope.projectId || !scope.datasetId) {
    return null;
  }

  const handle = guard.begin('listDrafts', scope, coordinator);
  if (!handle.isCurrent()) {
    handle.release();
    return null;
  }

  try {
    const list = await api.listCohortDrafts(
      scope.datasetId,
      scope.projectId,
      scope.fileId ? { fileId: scope.fileId } : undefined,
      handle.signal
    );
    if (!handle.isCurrent()) {
      return null;
    }
    const scopedList = list.filter(
      (d) => d.project_id === scope.projectId && d.dataset_id === scope.datasetId
    );
    onResolved(scopedList);
    return scopedList;
  } catch {
    // Background draft list refresh suppresses transient/abort errors
    return null;
  } finally {
    handle.release();
  }
}

export async function runCohortSelectDraftFlow(params: {
  scope: CohortTargetScope;
  draftId: string;
  coordinator: ProjectEpochCoordinator;
  guard: CohortRequestGuard;
  api: Pick<CohortApiClient, 'getCohortDraft'>;
  onLoading: (loading: boolean) => void;
  onError: (msg: string | null) => void;
  onResolved: (detail: CohortDraftDetail) => void;
}): Promise<CohortDraftDetail | null> {
  const { scope, draftId, coordinator, guard, api, onLoading, onError, onResolved } = params;
  if (!scope.projectId || !scope.datasetId || !draftId) {
    return null;
  }

  guard.syncDraft(draftId);
  const handle = guard.begin('selectDraft', scope, coordinator, { draftId });
  if (!handle.isCurrent()) {
    handle.release();
    return null;
  }

  onLoading(true);
  onError(null);

  try {
    const detail = await api.getCohortDraft(draftId, scope.projectId, handle.signal);
    if (
      !handle.isCurrent() ||
      detail.id !== draftId ||
      detail.project_id !== scope.projectId ||
      detail.dataset_id !== scope.datasetId
    ) {
      return null;
    }
    onResolved(detail);
    return detail;
  } catch (err) {
    if (!handle.isCurrent() || isAbortError(err)) {
      return null;
    }
    onError(err instanceof Error ? err.message : '读取已保存草案失败');
    return null;
  } finally {
    if (handle.shouldClearLoading()) {
      onLoading(false);
    }
    handle.release();
  }
}

export async function runCohortAdjudicateFlow(params: {
  scope: CohortTargetScope;
  draftId: string;
  items: CohortDateAdjudicationInput[];
  coordinator: ProjectEpochCoordinator;
  guard: CohortRequestGuard;
  api: Pick<CohortApiClient, 'upsertCohortDateAdjudications'>;
  onLoading: (loading: boolean) => void;
  onError: (msg: string | null) => void;
  onResolved: (detail: CohortDraftDetail) => void;
}): Promise<CohortDraftDetail | null> {
  const { scope, draftId, items, coordinator, guard, api, onLoading, onError, onResolved } = params;
  if (!scope.projectId || !scope.datasetId || !draftId) {
    return null;
  }

  const handle = guard.begin('adjudicate', scope, coordinator, { draftId });
  if (!handle.isCurrent()) {
    handle.release();
    return null;
  }

  onLoading(true);
  onError(null);

  try {
    const detail = await api.upsertCohortDateAdjudications(
      draftId,
      items,
      scope.projectId,
      handle.signal
    );
    if (
      !handle.isCurrent() ||
      detail.id !== draftId ||
      detail.project_id !== scope.projectId ||
      detail.dataset_id !== scope.datasetId
    ) {
      return null;
    }
    onResolved(detail);
    return detail;
  } catch (err) {
    if (!handle.isCurrent() || isAbortError(err)) {
      return null;
    }
    onError(err instanceof Error ? err.message : '提交不完整日期人工裁定失败');
    return null;
  } finally {
    if (handle.shouldClearLoading()) {
      onLoading(false);
    }
    handle.release();
  }
}

export async function runCohortCompareFlow(params: {
  scope: CohortTargetScope;
  v1DraftId: string;
  v2DraftId: string;
  coordinator: ProjectEpochCoordinator;
  guard: CohortRequestGuard;
  api: Pick<CohortApiClient, 'compareCohortDrafts'>;
  onLoading: (loading: boolean) => void;
  onError: (msg: string | null) => void;
  onResolved: (diff: CohortDraftCompareResponse) => void;
}): Promise<CohortDraftCompareResponse | null> {
  const { scope, v1DraftId, v2DraftId, coordinator, guard, api, onLoading, onError, onResolved } =
    params;
  if (!scope.projectId || !scope.datasetId || !v1DraftId || !v2DraftId) {
    return null;
  }

  const compareKey = `${v1DraftId}::${v2DraftId}`;
  const handle = guard.begin('compare', scope, coordinator, { compareKey });
  if (!handle.isCurrent()) {
    handle.release();
    return null;
  }

  onLoading(true);
  onError(null);

  try {
    const diff = await api.compareCohortDrafts(
      v1DraftId,
      v2DraftId,
      scope.projectId,
      handle.signal
    );
    if (
      !handle.isCurrent() ||
      diff.project_id !== scope.projectId ||
      diff.dataset_id !== scope.datasetId ||
      diff.v1_draft.id !== v1DraftId ||
      diff.v2_draft.id !== v2DraftId
    ) {
      return null;
    }
    onResolved(diff);
    return diff;
  } catch (err) {
    if (!handle.isCurrent() || isAbortError(err)) {
      return null;
    }
    onError(err instanceof Error ? err.message : '草案并排差异对比失败');
    return null;
  } finally {
    if (handle.shouldClearLoading()) {
      onLoading(false);
    }
    handle.release();
  }
}

export async function runCohortConfirmFlow(params: {
  scope: CohortTargetScope;
  draftId: string;
  payload: CohortConfirmRequest;
  coordinator: ProjectEpochCoordinator;
  guard: CohortRequestGuard;
  api: Pick<CohortApiClient, 'confirmCohortDraft'>;
  onLoading: (loading: boolean) => void;
  onError: (msg: string | null) => void;
  onResolved: (resp: CohortConfirmResponse) => void;
}): Promise<CohortConfirmResponse | null> {
  const { scope, draftId, payload, coordinator, guard, api, onLoading, onError, onResolved } =
    params;
  if (!scope.projectId || !scope.datasetId || !draftId) {
    return null;
  }

  const handle = guard.begin('confirm', scope, coordinator, { draftId });
  if (!handle.isCurrent()) {
    handle.release();
    return null;
  }

  onLoading(true);
  onError(null);

  try {
    const confirmed = await api.confirmCohortDraft(
      draftId,
      payload,
      scope.projectId,
      handle.signal
    );
    if (
      !handle.isCurrent() ||
      confirmed.draft.id !== draftId ||
      confirmed.draft.project_id !== scope.projectId ||
      confirmed.draft.dataset_id !== scope.datasetId
    ) {
      return null;
    }
    onResolved(confirmed);
    return confirmed;
  } catch (err) {
    if (!handle.isCurrent() || isAbortError(err)) {
      return null;
    }
    onError(err instanceof Error ? err.message : '固化 DERIVED 分析集失败');
    return null;
  } finally {
    if (handle.shouldClearLoading()) {
      onLoading(false);
    }
    handle.release();
  }
}

export type { CohortAdjudicationDecision };
