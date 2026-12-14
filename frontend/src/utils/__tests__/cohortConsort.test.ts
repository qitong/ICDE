import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type {
  CohortConsortSummary,
  CohortDraftCompareResponse,
  CohortDraftDetail,
  CohortDraftSummary,
  DatasetVariableProfile,
  DatasetVariablesResponse,
} from '../../types';
import {
  builderRowsToCriteriaPayload,
  CohortRequestGuard,
  formatMarginalHitBadge,
  getAdjudicationActionLabels,
  getAllowedOperatorsForDataType,
  isCohortTabAvailable,
  isFreeTextVariableDisabled,
  normalizeBuilderRowsOrder,
  runCohortAdjudicateFlow,
  runCohortBootstrapFlow,
  runCohortCompareFlow,
  runCohortListDraftsFlow,
  runCohortPreviewFlow,
  runCohortSelectDraftFlow,
  verifyConsortConservation,
  type BuilderCriterionRow,
} from '../cohortConsort';
import {
  appReducer,
  createInitialAppState,
  ProjectEpochCoordinator,
} from '../workspaceState';

function makeSynVariable(
  columnName: string,
  effectiveDataType: DatasetVariableProfile['effective_data_type'],
  label: string
): DatasetVariableProfile {
  return {
    id: `var_${columnName}`,
    dataset_id: 'syn-ds-100',
    file_id: 'syn-file-100',
    column_name: columnName,
    column_order: 0,
    inferred_data_type: effectiveDataType,
    effective_data_type: effectiveDataType,
    is_type_overridden: false,
    label,
    unit: null,
    clinical_role: columnName === 'SUBJID' ? 'primary_key' : 'general',
    value_labels: null,
    missing_codes: [],
    description: null,
    total_count: 100,
    non_null_count: 100,
    missing_count: 0,
    null_missing_count: 0,
    sentinel_missing_count: 0,
    missing_rate: 0,
    unique_count: 2,
    unparseable_count: 0,
    quantiles: null,
    frequencies: null,
    other_count: 0,
  };
}

function makeSynConsortSummary(overrides?: Partial<CohortConsortSummary>): CohortConsortSummary {
  return {
    dataset_id: 'syn-ds-100',
    dataset_name: 'SYN_ADSL_CONSORT_100',
    project_id: 'syn-proj-a',
    file_id: 'syn-file-100',
    filename: 'SYN_ADSL_CONSORT_100.csv',
    subject_key: 'SUBJID',
    n0: 100,
    n_final: 75,
    total_rule_excluded_count: 18,
    total_missing_excluded_count: 4,
    total_pending_adjudication_count: 2,
    total_partial_date_excluded_count: 1,
    conservation_holds: true,
    confirm_ready: false,
    confirm_blocked_reason: '仍有 2 例待评估',
    final_subject_ids: ['SYN-SUBJ-0037'],
    normalized_criteria: [],
    governance_notice: 'SYN governance',
    steps: [
      {
        step_id: 'step_1',
        step_order: 1,
        criterion_type: 'inclusion',
        label: '纳入：RANDDT >= 2025-01-01',
        logic: 'AND',
        conditions: [
          {
            column_name: 'RANDDT',
            column_label: '随机化日期',
            effective_data_type: 'date',
            operator: 'gte',
            value: '2025-01-01',
          },
        ],
        column_name: 'RANDDT',
        operator: 'gte',
        value: '2025-01-01',
        step_signature_sha256: 'abc1234567890',
        n_in: 100,
        n_out: 80,
        rule_excluded_count: 13,
        missing_excluded_count: 4,
        partial_date_pending_count: 2,
        partial_date_excluded_count: 1,
        partial_date_passed_count: 1,
        conservation_holds: true,
        n0: 100,
        marginal_hit_count: 80,
        marginal_pass_count: 80,
        marginal_rule_excluded_count: 13,
        marginal_missing_count: 4,
        marginal_partial_date_count: 3,
        rule_excluded_subjects: [],
        missing_subjects: [],
        partial_date_pending_subjects: [],
        partial_date_excluded_subjects: [],
        partial_date_passed_subjects: [],
      },
      {
        step_id: 'step_2',
        step_order: 2,
        criterion_type: 'exclusion',
        label: '排除：PPROTFL = Y',
        logic: 'AND',
        conditions: [
          {
            column_name: 'PPROTFL',
            column_label: '重大方案违背',
            effective_data_type: 'categorical',
            operator: 'eq',
            value: 'Y',
          },
        ],
        column_name: 'PPROTFL',
        operator: 'eq',
        value: 'Y',
        step_signature_sha256: 'def1234567890',
        n_in: 80,
        n_out: 75,
        rule_excluded_count: 5,
        missing_excluded_count: 0,
        partial_date_pending_count: 0,
        partial_date_excluded_count: 0,
        partial_date_passed_count: 0,
        conservation_holds: true,
        n0: 100,
        marginal_hit_count: 8,
        marginal_pass_count: 92,
        marginal_rule_excluded_count: 8,
        marginal_missing_count: 0,
        marginal_partial_date_count: 0,
        rule_excluded_subjects: [],
        missing_subjects: [],
        partial_date_pending_subjects: [],
        partial_date_excluded_subjects: [],
        partial_date_passed_subjects: [],
      },
    ],
    ...overrides,
  };
}

describe('PIS-F06 (ICDE#6) Pure State, Conservation Identity, Ordering & Epoch Race Guards', () => {
  it('shows Cohort tab only when a dataset or tabular file (.csv/.xlsx/.xls) is active and resets on project switch', () => {
    let state = createInitialAppState({ persistedProjectId: 'syn-proj-1' });
    assert.equal(isCohortTabAvailable(state), false);

    state = appReducer(state, { type: 'SET_SELECTED_DATASET', payload: 'syn-ds-100' });
    assert.equal(isCohortTabAvailable(state), true);

    state = appReducer(state, { type: 'SET_ACTIVE_TAB', payload: 'cohort' });
    assert.equal(state.activeTab, 'cohort');

    // Script selection hides Cohort tab
    state = appReducer(state, { type: 'SET_SELECTED_SCRIPT', payload: 'syn-script-1' });
    assert.equal(isCohortTabAvailable(state), false);

    // Project workspace reset returns activeTab to 'content'
    state = appReducer(state, { type: 'RESET_PROJECT_WORKSPACE', payload: 'syn-proj-2' });
    assert.equal(state.activeTab, 'content');
    assert.equal(isCohortTabAvailable(state), false);
  });

  it('enforces free-text disabling, closed-set operator filtering, and fixed Inclusion -> Exclusion normalization', () => {
    const textVar = makeSynVariable('MED_HIST_NOTE', 'text', '既往病史自由文本');
    const catVar = makeSynVariable('PPROTFL', 'categorical', '重大方案违背');
    const numVar = makeSynVariable('AGE', 'numeric', '基线年龄');

    assert.equal(isFreeTextVariableDisabled(textVar), true);
    assert.equal(isFreeTextVariableDisabled(catVar), false);
    assert.equal(isFreeTextVariableDisabled(numVar), false);

    const catOps = getAllowedOperatorsForDataType('categorical').map((o) => o.value);
    assert.equal(catOps.includes('gt'), false);
    assert.equal(catOps.includes('between'), false);
    assert.equal(catOps.includes('eq'), true);

    const numOps = getAllowedOperatorsForDataType('numeric').map((o) => o.value);
    assert.equal(numOps.includes('between'), true);

    const mixedRows: BuilderCriterionRow[] = [
      {
        localId: 'r1',
        criterionType: 'exclusion',
        columnName: 'PPROTFL',
        operator: 'eq',
        valueText: 'Y',
        secondValueText: '',
      },
      {
        localId: 'r2',
        criterionType: 'inclusion',
        columnName: 'AGE',
        operator: 'between',
        valueText: '18',
        secondValueText: '75',
      },
    ];

    const ordered = normalizeBuilderRowsOrder(mixedRows);
    assert.deepEqual(
      ordered.map((r) => r.criterionType),
      ['inclusion', 'exclusion']
    );

    const payload = builderRowsToCriteriaPayload(mixedRows, {
      AGE: numVar,
      PPROTFL: catVar,
    });
    assert.deepEqual(payload, [
      { criterion_type: 'inclusion', column_name: 'AGE', operator: 'between', value: [18, 75] },
      { criterion_type: 'exclusion', column_name: 'PPROTFL', operator: 'eq', value: 'Y' },
    ]);
  });

  it('verifies step-wise and global CONSORT mathematical conservation identities and marginal N0 formatting', () => {
    const validConsort = makeSynConsortSummary();
    const okCheck = verifyConsortConservation(validConsort);
    assert.equal(okCheck.stepsAllConserved, true);
    assert.equal(okCheck.globalConserved, true);
    assert.equal(okCheck.computedRhsTotal, 100);
    assert.equal(formatMarginalHitBadge(validConsort.steps[1]), '独立边缘命中: 8 / 100');

    const incLabels = getAdjudicationActionLabels('inclusion');
    const excLabels = getAdjudicationActionLabels('exclusion');
    assert.ok(incLabels.passLabel.includes('满足本条纳入'));
    assert.ok(excLabels.excludeLabel.includes('触发排除'));

    // Broken conservation detection
    const broken = makeSynConsortSummary({ n_final: 76 });
    const badCheck = verifyConsortConservation(broken);
    assert.equal(badCheck.globalConserved, false);
  });

  it('aborts and drops stale preview, bootstrap, and adjudication responses when switching project or dataset mid-flight', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-proj-a');
    const guard = new CohortRequestGuard();
    const scopeA = { projectId: 'syn-proj-a', datasetId: 'syn-ds-100', fileId: 'syn-file-100' };
    guard.syncTarget(scopeA);

    let resolveSlowPreview: ((val: CohortConsortSummary) => void) | null = null;
    let capturedAbortSignal: AbortSignal | undefined;
    const resolvedPreviews: string[] = [];

    const slowPreviewPromise = runCohortPreviewFlow({
      scope: scopeA,
      criteria: [],
      coordinator,
      guard,
      api: {
        previewDatasetCohort: (_dsId, _payload, _pid, signal) => {
          capturedAbortSignal = signal;
          return new Promise<CohortConsortSummary>((resolve) => {
            resolveSlowPreview = resolve;
          });
        },
      },
      onLoading: () => {},
      onError: () => {},
      onResolved: (res) => {
        resolvedPreviews.push(res.project_id);
      },
    });

    // Switch active project from Project A to Project B BEFORE Project A's preview settles
    coordinator.advanceEpoch('syn-proj-b');
    guard.syncTarget({ projectId: 'syn-proj-b', datasetId: 'syn-ds-200', fileId: undefined });
    assert.equal(capturedAbortSignal?.aborted, true);

    resolveSlowPreview!(makeSynConsortSummary({ project_id: 'syn-proj-a' }));
    const outcome = await slowPreviewPromise;
    assert.equal(outcome, null);
    assert.deepEqual(resolvedPreviews, []);

    // Canonicalization test on Project B default fileId: undefined -> resolved 'syn-file-200'
    let resolvedBootstrap = false;
    const bootOk = await runCohortBootstrapFlow({
      scope: { projectId: 'syn-proj-b', datasetId: 'syn-ds-200', fileId: undefined },
      coordinator,
      guard,
      api: {
        getDatasetVariables: async (): Promise<DatasetVariablesResponse> => ({
          dataset_id: 'syn-ds-200',
          dataset_name: 'SYN_B',
          project_id: 'syn-proj-b',
          file_id: 'syn-file-200',
          filename: 'SYN_B.csv',
          row_count: 100,
          column_count: 2,
          patient_id_column: 'SUBJID',
          available_files: [],
          governance_notice: 'SYN',
          variables: [makeSynVariable('SUBJID', 'identifier', '主键')],
        }),
        listCohortDrafts: async () => [],
        previewDatasetCohort: async () =>
          makeSynConsortSummary({
            project_id: 'syn-proj-b',
            dataset_id: 'syn-ds-200',
            file_id: 'syn-file-200',
          }),
      },
      onLoading: () => {},
      onError: () => {},
      onResolved: () => {
        resolvedBootstrap = true;
      },
    });
    assert.equal(bootOk, true);
    assert.equal(resolvedBootstrap, true);

    // Subsequent adjudication on canonicalized fileId 'syn-file-200' commits cleanly
    let committedAdj = false;
    await runCohortAdjudicateFlow({
      scope: { projectId: 'syn-proj-b', datasetId: 'syn-ds-200', fileId: 'syn-file-200' },
      draftId: 'syn-draft-b1',
      items: [{ step_id: 'step_1', subject_id: 'SYN-SUBJ-0021', decision: 'pass_step' }],
      coordinator,
      guard,
      api: {
        upsertCohortDateAdjudications: async (): Promise<CohortDraftDetail> => ({
          id: 'syn-draft-b1',
          project_id: 'syn-proj-b',
          dataset_id: 'syn-ds-200',
          file_id: 'syn-file-200',
          name: 'SYN-Draft-B1',
          subject_key: 'SUBJID',
          criteria: [],
          status: 'draft',
          created_at: '2026-12-14T00:00:00Z',
          updated_at: '2026-12-14T00:00:00Z',
          adjudications: [],
          consort: makeSynConsortSummary({
            project_id: 'syn-proj-b',
            dataset_id: 'syn-ds-200',
            file_id: 'syn-file-200',
            total_pending_adjudication_count: 0,
            confirm_ready: true,
          }),
        }),
      },
      onLoading: () => {},
      onError: () => {},
      onResolved: () => {
        committedAdj = true;
      },
    });
    assert.equal(committedAdj, true);
  });

  it('P1-4: aborts and drops Draft A pending adjudication on Draft A -> Draft B switch and Dataset A pending listCohortDrafts on Dataset A -> Dataset B switch', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-proj-a');
    const guard = new CohortRequestGuard();
    const scopeDsA = { projectId: 'syn-proj-a', datasetId: 'syn-ds-a', fileId: 'syn-file-a' };
    guard.syncTarget(scopeDsA);
    guard.syncDraft('syn-draft-a');

    // 1. Draft A -> Draft B switch while Draft A adjudication is pending
    let resolveDraftAAdj: ((val: CohortDraftDetail) => void) | null = null;
    let draftAAdjSignal: AbortSignal | undefined;
    const committedDraftIds: string[] = [];

    const draftAAdjPromise = runCohortAdjudicateFlow({
      scope: scopeDsA,
      draftId: 'syn-draft-a',
      items: [{ step_id: 'step_1', subject_id: 'SYN-SUBJ-0021', decision: 'pass_step' }],
      coordinator,
      guard,
      api: {
        upsertCohortDateAdjudications: (_draftId, _items, _pid, signal) => {
          draftAAdjSignal = signal;
          return new Promise<CohortDraftDetail>((resolve) => {
            resolveDraftAAdj = resolve;
          });
        },
      },
      onLoading: () => {},
      onError: () => {},
      onResolved: (detail) => {
        committedDraftIds.push(detail.id);
      },
    });

    // Switch active draft from Draft A to Draft B BEFORE Draft A's adjudication resolves
    await runCohortSelectDraftFlow({
      scope: scopeDsA,
      draftId: 'syn-draft-b',
      coordinator,
      guard,
      api: {
        getCohortDraft: async (): Promise<CohortDraftDetail> => ({
          id: 'syn-draft-b',
          project_id: 'syn-proj-a',
          dataset_id: 'syn-ds-a',
          file_id: 'syn-file-a',
          name: 'SYN-Draft-B',
          subject_key: 'SUBJID',
          criteria: [],
          status: 'draft',
          created_at: '2026-12-14T00:00:00Z',
          updated_at: '2026-12-14T00:00:00Z',
          adjudications: [],
          consort: makeSynConsortSummary({
            project_id: 'syn-proj-a',
            dataset_id: 'syn-ds-a',
            file_id: 'syn-file-a',
            n_final: 61,
          }),
        }),
      },
      onLoading: () => {},
      onError: () => {},
      onResolved: (detail) => {
        committedDraftIds.push(detail.id);
      },
    });

    assert.equal(draftAAdjSignal?.aborted, true);
    assert.equal(guard.getActiveDraftId(), 'syn-draft-b');

    // Late resolution of Draft A's adjudication MUST be dropped and never overwrite Draft B
    resolveDraftAAdj!({
      id: 'syn-draft-a',
      project_id: 'syn-proj-a',
      dataset_id: 'syn-ds-a',
      file_id: 'syn-file-a',
      name: 'SYN-Draft-A-Stale',
      subject_key: 'SUBJID',
      criteria: [],
      status: 'draft',
      created_at: '2026-12-14T00:00:00Z',
      updated_at: '2026-12-14T00:00:00Z',
      adjudications: [],
      consort: makeSynConsortSummary({
        project_id: 'syn-proj-a',
        dataset_id: 'syn-ds-a',
        file_id: 'syn-file-a',
        n_final: 75,
      }),
    });
    const staleAdjResult = await draftAAdjPromise;
    assert.equal(staleAdjResult, null);
    assert.deepEqual(committedDraftIds, ['syn-draft-b']);

    // 2. Dataset A -> Dataset B switch within same project while Dataset A `listCohortDrafts` is pending
    let resolveDsAList: ((val: CohortDraftSummary[]) => void) | null = null;
    let dsAListSignal: AbortSignal | undefined;
    let activeDraftListNames: string[] = [];

    const dsAListPromise = runCohortListDraftsFlow({
      scope: scopeDsA,
      coordinator,
      guard,
      api: {
        listCohortDrafts: (_dsId, _pid, _opts, signal) => {
          dsAListSignal = signal;
          return new Promise<CohortDraftSummary[]>((resolve) => {
            resolveDsAList = resolve;
          });
        },
      },
      onResolved: (list) => {
        activeDraftListNames = list.map((d) => d.name);
      },
    });

    // Switch to Dataset B inside the SAME project `syn-proj-a`
    const scopeDsB = { projectId: 'syn-proj-a', datasetId: 'syn-ds-b', fileId: 'syn-file-b' };
    guard.syncTarget(scopeDsB);
    assert.equal(dsAListSignal?.aborted, true);

    await runCohortListDraftsFlow({
      scope: scopeDsB,
      coordinator,
      guard,
      api: {
        listCohortDrafts: async (): Promise<CohortDraftSummary[]> => [
          {
            id: 'syn-draft-ds-b-1',
            project_id: 'syn-proj-a',
            dataset_id: 'syn-ds-b',
            file_id: 'syn-file-b',
            name: 'SYN-DatasetB-Draft-Only',
            subject_key: 'SUBJID',
            step_count: 1,
            status: 'draft',
            created_at: '2026-12-14T00:00:00Z',
            updated_at: '2026-12-14T00:00:00Z',
          },
        ],
      },
      onResolved: (list) => {
        activeDraftListNames = list.map((d) => d.name);
      },
    });
    assert.deepEqual(activeDraftListNames, ['SYN-DatasetB-Draft-Only']);

    // Late resolution from Dataset A MUST be dropped and leave Dataset B's list untouched
    resolveDsAList!([
      {
        id: 'syn-draft-ds-a-1',
        project_id: 'syn-proj-a',
        dataset_id: 'syn-ds-a',
        file_id: 'syn-file-a',
        name: 'SYN-DatasetA-Stale-List',
        subject_key: 'SUBJID',
        step_count: 2,
        status: 'draft',
        created_at: '2026-12-14T00:00:00Z',
        updated_at: '2026-12-14T00:00:00Z',
      },
    ]);
    const staleListRes = await dsAListPromise;
    assert.equal(staleListRes, null);
    assert.deepEqual(activeDraftListNames, ['SYN-DatasetB-Draft-Only']);
  });

  it('R2 P1-2: binds compare channel to draftEpoch & compare pair and cleans up loading without sticking when syncDraft or syncComparePair runs mid-flight', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-proj-a');
    const guard = new CohortRequestGuard();
    const scope = { projectId: 'syn-proj-a', datasetId: 'syn-ds-a', fileId: 'syn-file-a' };
    guard.syncTarget(scope);
    guard.syncDraft('SYN-DRAFT-A');

    const makeSummary = (id: string, name: string): CohortDraftSummary => ({
      id,
      project_id: 'syn-proj-a',
      dataset_id: 'syn-ds-a',
      file_id: 'syn-file-a',
      name,
      subject_key: 'SUBJID',
      step_count: 1,
      status: 'draft',
      created_at: '2026-12-14T00:00:00Z',
      updated_at: '2026-12-14T00:00:00Z',
    });

    // 1. Exact Codex R2 P1-2 sequence: compare A vs B under active draft A -> syncDraft('SYN-DRAFT-C') -> resolve old compare
    let resolveDelayedCompare: ((val: CohortDraftCompareResponse) => void) | null = null;
    let compareSignal: AbortSignal | undefined;
    let comparing = false;
    const committed: CohortDraftCompareResponse[] = [];

    const comparePromise = runCohortCompareFlow({
      scope,
      v1DraftId: 'SYN-DRAFT-A',
      v2DraftId: 'SYN-DRAFT-B',
      coordinator,
      guard,
      api: {
        compareCohortDrafts: (_v1, _v2, _pid, signal) => {
          compareSignal = signal;
          return new Promise<CohortDraftCompareResponse>((resolve) => {
            resolveDelayedCompare = resolve;
          });
        },
      },
      onLoading: (val) => {
        comparing = val;
      },
      onError: () => {},
      onResolved: (diff) => {
        committed.push(diff);
      },
    });

    assert.equal(comparing, true);

    // Switch active draft to SYN-DRAFT-C while compare A vs B is still in flight
    guard.syncDraft('SYN-DRAFT-C');
    assert.equal(compareSignal?.aborted, true);

    const fakeDiffPayload: CohortDraftCompareResponse = {
      project_id: 'syn-proj-a',
      dataset_id: 'syn-ds-a',
      file_id: 'syn-file-a',
      subject_key: 'SUBJID',
      n0: 100,
      v1_draft: makeSummary('SYN-DRAFT-A', 'SYN-DRAFT-A'),
      v2_draft: makeSummary('SYN-DRAFT-B', 'SYN-DRAFT-B'),
      v1_consort: makeSynConsortSummary({ project_id: 'syn-proj-a', dataset_id: 'syn-ds-a', file_id: 'syn-file-a' }),
      v2_consort: makeSynConsortSummary({ project_id: 'syn-proj-a', dataset_id: 'syn-ds-a', file_id: 'syn-file-a' }),
      delta_final_count: 0,
      delta_pending_count: 0,
      delta_rule_excluded_count: 0,
      delta_missing_excluded_count: 0,
      delta_partial_date_excluded_count: 0,
      added_subject_ids: [],
      removed_subject_ids: [],
      common_subject_ids: [],
      step_diffs: [],
    };

    resolveDelayedCompare!(fakeDiffPayload);
    const compareOutcome = await comparePromise;
    assert.equal(compareOutcome, null);
    assert.deepEqual(committed, []);
    assert.equal(comparing, false);

    // 2. Changing compare pair (v1, v2) via syncComparePair mid-flight also aborts & cleans up loading
    let resolvePairCompare: ((val: CohortDraftCompareResponse) => void) | null = null;
    let pairSignal: AbortSignal | undefined;
    const pairCommitted: CohortDraftCompareResponse[] = [];
    const pairPromise = runCohortCompareFlow({
      scope,
      v1DraftId: 'SYN-DRAFT-A',
      v2DraftId: 'SYN-DRAFT-B',
      coordinator,
      guard,
      api: {
        compareCohortDrafts: (_v1, _v2, _pid, signal) => {
          pairSignal = signal;
          return new Promise<CohortDraftCompareResponse>((resolve) => {
            resolvePairCompare = resolve;
          });
        },
      },
      onLoading: (val) => {
        comparing = val;
      },
      onError: () => {},
      onResolved: (diff) => {
        pairCommitted.push(diff);
      },
    });
    assert.equal(comparing, true);
    guard.syncComparePair('SYN-DRAFT-A', 'SYN-DRAFT-C');
    assert.equal(pairSignal?.aborted, true);
    resolvePairCompare!(fakeDiffPayload);
    assert.equal(await pairPromise, null);
    assert.deepEqual(pairCommitted, []);
    assert.equal(comparing, false);
  });
});
