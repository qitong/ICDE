import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  CohortComparePanel,
  CohortConsortView,
  CohortStepDrawer,
  ConsortWaterfallCard,
} from '../src/components/cohort';
import { TabBar } from '../src/components/workspace/TabBar';
import { AppProvider, useApp } from '../src/contexts/AppContext';
import type {
  CohortConsortSummary,
  CohortDraftCompareResponse,
  CohortDraftSummary,
  DatasetVariablesResponse,
} from '../src/types';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

function buildSyntheticConsortFixture(): CohortConsortSummary {
  return {
    dataset_id: 'syn-ds-100',
    dataset_name: 'SYN_ADSL_CONSORT_100',
    project_id: 'syn-proj-01',
    file_id: 'syn-file-100',
    filename: 'SYN_ADSL_CONSORT_100.csv',
    subject_key: 'SUBJID',
    n0: 100,
    n_final: 70,
    total_rule_excluded_count: 17,
    total_missing_excluded_count: 9,
    total_pending_adjudication_count: 3,
    total_partial_date_excluded_count: 1,
    conservation_holds: true,
    confirm_ready: false,
    confirm_blocked_reason: '仍有 3 例待评估',
    final_subject_ids: ['SYN-SUBJ-0037', 'SYN-SUBJ-0038'],
    normalized_criteria: [],
    governance_notice: '100% SYN-* synthetic governance',
    steps: [
      {
        step_id: 'inc_randdt',
        step_order: 1,
        criterion_type: 'inclusion',
        label: '纳入：随机化日期 (RANDDT) >= 2025-01-01',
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
        step_signature_sha256: '1122334455667788',
        n_in: 100,
        n_out: 76,
        rule_excluded_count: 12,
        missing_excluded_count: 8,
        partial_date_pending_count: 3,
        partial_date_excluded_count: 1,
        partial_date_passed_count: 0,
        conservation_holds: true,
        n0: 100,
        marginal_hit_count: 76,
        marginal_pass_count: 76,
        marginal_rule_excluded_count: 12,
        marginal_missing_count: 8,
        marginal_partial_date_count: 4,
        rule_excluded_subjects: [],
        missing_subjects: [
          {
            subject_id: 'SYN-SUBJ-0017',
            column_name: 'RANDDT',
            raw_value: '',
            column_values: { RANDDT: null },
          },
        ],
        partial_date_pending_subjects: [
          {
            subject_id: 'SYN-SUBJ-0021',
            column_name: 'RANDDT',
            raw_value: '2025-06',
            column_values: { RANDDT: '2025-06' },
          },
          {
            subject_id: 'SYN-SUBJ-0022',
            column_name: 'RANDDT',
            raw_value: '2025-UNK',
            column_values: { RANDDT: '2025-UNK' },
          },
          {
            subject_id: 'SYN-SUBJ-0023',
            column_name: 'RANDDT',
            raw_value: '2025',
            column_values: { RANDDT: '2025' },
          },
        ],
        partial_date_excluded_subjects: [
          {
            subject_id: 'SYN-SUBJ-0024',
            column_name: 'RANDDT',
            raw_value: '2025-XX',
            column_values: { RANDDT: '2025-XX' },
            adjudication_decision: 'exclude_at_step',
            adjudication_note: 'SYN excluded',
          },
        ],
        partial_date_passed_subjects: [],
      },
      {
        step_id: 'exc_pprot',
        step_order: 2,
        criterion_type: 'exclusion',
        label: '排除：重大方案违背 (PPROTFL) = Y (是)',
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
        step_signature_sha256: '9988776655443322',
        n_in: 76,
        n_out: 70,
        rule_excluded_count: 5,
        missing_excluded_count: 1,
        partial_date_pending_count: 0,
        partial_date_excluded_count: 0,
        partial_date_passed_count: 0,
        conservation_holds: true,
        n0: 100,
        marginal_hit_count: 8,
        marginal_pass_count: 91,
        marginal_rule_excluded_count: 8,
        marginal_missing_count: 1,
        marginal_partial_date_count: 0,
        rule_excluded_subjects: [],
        missing_subjects: [],
        partial_date_pending_subjects: [],
        partial_date_excluded_subjects: [],
        partial_date_passed_subjects: [],
      },
    ],
  };
}

describe('PIS-F06 (ICDE#6) 100% SYN-* CONSORT Waterfall, Partial-Date Drawer & Compare UI Suite', () => {
  let container: HTMLDivElement;
  let root: Root | null;

  beforeEach(() => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    vi.restoreAllMocks();
    localStorage.clear();
    if (root) {
      await act(async () => {
        root?.unmount();
      });
      root = null;
    }
    container.remove();
  });

  it('renders CONSORT trunk deductions, Missing branch, Pending Adjudication badge, N0 marginal hit count (8 / 100), and conservation check bar', async () => {
    const consort = buildSyntheticConsortFixture();
    const onInspect = vi.fn();

    await act(async () => {
      root?.render(
        <ConsortWaterfallCard consort={consort} onInspectStepBranch={onInspect} />
      );
    });

    const marginalPprot = container.querySelector('[data-testid="consort-marginal-exc_pprot"]');
    expect(marginalPprot?.textContent).toContain('独立边缘命中: 8 / 100');

    const rulePprot = container.querySelector('[data-testid="consort-branch-rule-exc_pprot"]');
    expect(rulePprot?.textContent).toContain('触发排除: -5');

    const missingRanddt = container.querySelector(
      '[data-testid="consort-branch-missing-inc_randdt"]'
    );
    expect(missingRanddt?.textContent).toContain('因缺失未评估 (Missing): -8');

    const pendingBtn = container.querySelector(
      '[data-testid="consort-branch-pending-inc_randdt"]'
    ) as HTMLButtonElement | null;
    expect(pendingBtn?.textContent).toContain('日期不完整·待评估组: 3 例待裁定');

    const conservationBar = container.querySelector('[data-testid="consort-conservation-bar"]');
    expect(conservationBar?.textContent).toContain('守恒恒等成立 (100 = 100)');

    await act(async () => {
      pendingBtn?.click();
    });
    expect(onInspect).toHaveBeenCalledTimes(1);
    expect(onInspect.mock.calls[0][0].step_id).toBe('inc_randdt');
    expect(onInspect.mock.calls[0][1]).toBe('pending');
  });

  it('supports subject-by-subject manual date adjudication (pass_step & exclude_at_step) with clinical notes in CohortStepDrawer', async () => {
    const consort = buildSyntheticConsortFixture();
    const dateStep = consort.steps[0];
    const onSubmitAdjudication = vi.fn(async () => {});

    await act(async () => {
      root?.render(
        <CohortStepDrawer
          step={dateStep}
          activeBranch="pending"
          onSelectBranch={() => {}}
          onClose={() => {}}
          hasSavedDraft={true}
          adjudicating={false}
          onSaveDraftBeforeAdjudication={async () => {}}
          onSubmitAdjudication={onSubmitAdjudication}
        />
      );
    });

    expect(container.textContent).toContain('SYN-SUBJ-0021');
    expect(container.textContent).toContain('2025-06');
    expect(container.textContent).toContain('SYN-SUBJ-0022');
    expect(container.textContent).toContain('2025-UNK');
    expect(container.textContent).toContain('SYN-SUBJ-0023');

    const passBtn = container.querySelector(
      '[data-testid="adjudicate-pass-SYN-SUBJ-0021"]'
    ) as HTMLButtonElement | null;
    const exclBtn = container.querySelector(
      '[data-testid="adjudicate-exclude-SYN-SUBJ-0023"]'
    ) as HTMLButtonElement | null;

    expect(passBtn).not.toBeNull();
    expect(exclBtn).not.toBeNull();

    await act(async () => {
      passBtn?.click();
    });
    expect(onSubmitAdjudication).toHaveBeenCalledWith(
      expect.objectContaining({
        stepId: 'inc_randdt',
        subjectId: 'SYN-SUBJ-0021',
        rawDateValue: '2025-06',
        columnName: 'RANDDT',
        decision: 'pass_step',
      })
    );

    await act(async () => {
      exclBtn?.click();
    });
    expect(onSubmitAdjudication).toHaveBeenCalledWith(
      expect.objectContaining({
        stepId: 'inc_randdt',
        subjectId: 'SYN-SUBJ-0023',
        rawDateValue: '2025',
        columnName: 'RANDDT',
        decision: 'exclude_at_step',
      })
    );
  });

  it('renders Draft v1 <-> Draft v2 side-by-side subject diffs and ΔN metrics accurately', async () => {
    const consortV1 = buildSyntheticConsortFixture();
    const consortV2: CohortConsortSummary = {
      ...consortV1,
      n_final: 72,
      total_pending_adjudication_count: 0,
      confirm_ready: true,
    };

    const drafts: CohortDraftSummary[] = [
      {
        id: 'syn-draft-v1',
        project_id: 'syn-proj-01',
        dataset_id: 'syn-ds-100',
        file_id: 'syn-file-100',
        name: 'SYN-FAS-v1',
        subject_key: 'SUBJID',
        step_count: 2,
        status: 'draft',
        created_at: '2026-12-14T00:00:00Z',
        updated_at: '2026-12-14T00:00:00Z',
      },
      {
        id: 'syn-draft-v2',
        project_id: 'syn-proj-01',
        dataset_id: 'syn-ds-100',
        file_id: 'syn-file-100',
        name: 'SYN-FAS-v2-Adjudicated',
        subject_key: 'SUBJID',
        step_count: 2,
        status: 'draft',
        created_at: '2026-12-14T00:05:00Z',
        updated_at: '2026-12-14T00:05:00Z',
      },
    ];

    const compareData: CohortDraftCompareResponse = {
      project_id: 'syn-proj-01',
      dataset_id: 'syn-ds-100',
      file_id: 'syn-file-100',
      subject_key: 'SUBJID',
      n0: 100,
      v1_draft: drafts[0],
      v2_draft: drafts[1],
      v1_consort: consortV1,
      v2_consort: consortV2,
      delta_final_count: 2,
      delta_pending_count: -3,
      delta_rule_excluded_count: 0,
      delta_missing_excluded_count: 0,
      delta_partial_date_excluded_count: 1,
      added_subject_ids: ['SYN-SUBJ-0021', 'SYN-SUBJ-0025'],
      removed_subject_ids: [],
      common_subject_ids: ['SYN-SUBJ-0037'],
      step_diffs: [
        {
          step_index: 1,
          v1_step: consortV1.steps[0],
          v2_step: consortV2.steps[0],
          delta_n_out: 2,
          delta_rule_excluded: 0,
          delta_missing_excluded: 0,
          delta_partial_pending: -3,
          delta_partial_excluded: 1,
          signature_changed: false,
        },
      ],
    };

    const onRunCompare = vi.fn();
    await act(async () => {
      root?.render(
        <CohortComparePanel
          drafts={drafts}
          v1Id="syn-draft-v1"
          v2Id="syn-draft-v2"
          comparing={false}
          compareResult={compareData}
          onChangeV1={() => {}}
          onChangeV2={() => {}}
          onRunCompare={onRunCompare}
          onClose={() => {}}
        />
      );
    });

    expect(container.textContent).toContain('70 → 72');
    expect(container.textContent).toContain('(+2)');
    expect(container.textContent).toContain('+SYN-SUBJ-0021');
    expect(container.textContent).toContain('+SYN-SUBJ-0025');

    const runBtn = container.querySelector('[data-testid="run-compare-btn"]') as HTMLButtonElement;
    await act(async () => {
      runBtn.click();
    });
    expect(onRunCompare).toHaveBeenCalledTimes(1);
  });

  it('mounts Cohort tab in TabBar, disables free-text columns in CohortConsortView builder, and gates Confirm button on pending dates', async () => {
    const consortPending = buildSyntheticConsortFixture();
    const varsPayload: DatasetVariablesResponse = {
      dataset_id: 'syn-ds-100',
      dataset_name: 'SYN_ADSL_CONSORT_100',
      project_id: 'syn-proj-01',
      file_id: 'syn-file-100',
      filename: 'SYN_ADSL_CONSORT_100.csv',
      row_count: 100,
      column_count: 3,
      patient_id_column: 'SUBJID',
      available_files: [],
      governance_notice: 'SYN',
      variables: [
        {
          id: 'v1',
          dataset_id: 'syn-ds-100',
          file_id: 'syn-file-100',
          column_name: 'SUBJID',
          column_order: 0,
          inferred_data_type: 'identifier',
          effective_data_type: 'identifier',
          is_type_overridden: false,
          label: '受试者主键',
          unit: null,
          clinical_role: 'primary_key',
          value_labels: null,
          missing_codes: [],
          description: null,
          total_count: 100,
          non_null_count: 100,
          missing_count: 0,
          null_missing_count: 0,
          sentinel_missing_count: 0,
          missing_rate: 0,
          unique_count: 100,
          unparseable_count: 0,
          quantiles: null,
          frequencies: null,
          other_count: 0,
        },
        {
          id: 'v2',
          dataset_id: 'syn-ds-100',
          file_id: 'syn-file-100',
          column_name: 'RANDFL',
          column_order: 1,
          inferred_data_type: 'categorical',
          effective_data_type: 'categorical',
          is_type_overridden: false,
          label: '随机化标志',
          unit: null,
          clinical_role: 'general',
          value_labels: { Y: '已随机', N: '未随机' },
          missing_codes: ['UNK'],
          description: null,
          total_count: 100,
          non_null_count: 96,
          missing_count: 4,
          null_missing_count: 2,
          sentinel_missing_count: 2,
          missing_rate: 0.04,
          unique_count: 2,
          unparseable_count: 0,
          quantiles: null,
          frequencies: null,
          other_count: 0,
        },
        {
          id: 'v3',
          dataset_id: 'syn-ds-100',
          file_id: 'syn-file-100',
          column_name: 'MED_HIST_NOTE',
          column_order: 2,
          inferred_data_type: 'text',
          effective_data_type: 'text',
          is_type_overridden: false,
          label: '既往病史自由文本',
          unit: null,
          clinical_role: 'general',
          value_labels: null,
          missing_codes: [],
          description: null,
          total_count: 100,
          non_null_count: 100,
          missing_count: 0,
          null_missing_count: 0,
          sentinel_missing_count: 0,
          missing_rate: 0,
          unique_count: 100,
          unparseable_count: 0,
          quantiles: null,
          frequencies: null,
          other_count: 0,
        },
      ],
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      const jsonResp = (body: unknown) =>
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });

      if (url.endsWith('/api/projects')) {
        return jsonResp([
          {
            id: 'syn-proj-01',
            name: 'SYN-ONCO-F06',
            description: null,
            created_at: '2026-12-14T00:00:00Z',
            updated_at: '2026-12-14T00:00:00Z',
          },
        ]);
      }
      if (url.includes('/api/projects/unassigned')) {
        return jsonResp({ dataset_count: 0, script_count: 0, datasets: [], scripts: [] });
      }
      if (url.includes('/tree')) {
        return jsonResp({ project_id: 'syn-proj-01', project_name: 'SYN-ONCO-F06', studies: [] });
      }
      if (url.includes('/variables')) {
        return jsonResp(varsPayload);
      }
      if (url.includes('/cohorts/drafts')) {
        return jsonResp([]);
      }
      if (url.includes('/cohorts/preview')) {
        return jsonResp(consortPending);
      }
      if (url.includes('/api/datasets')) {
        return jsonResp([]);
      }
      if (url.includes('/api/scripts')) {
        return jsonResp([]);
      }
      if (url.includes('/api/chat/conversations')) {
        return jsonResp([]);
      }
      return jsonResp({});
    });

    localStorage.setItem('icde_current_project_id', 'syn-proj-01');

    function DatasetSelectorHarness() {
      const { state, dispatch } = useApp();
      React.useEffect(() => {
        if (state.projects.length > 0 && state.currentProjectId === 'syn-proj-01' && !state.selectedDatasetId) {
          dispatch({ type: 'SET_SELECTED_DATASET', payload: 'syn-ds-100' });
          dispatch({ type: 'SET_ACTIVE_TAB', payload: 'cohort' });
        }
      }, [dispatch, state.currentProjectId, state.projects.length, state.selectedDatasetId]);
      return (
        <div>
          <TabBar />
          {state.selectedDatasetId ? <CohortConsortView /> : null}
        </div>
      );
    }

    await act(async () => {
      root?.render(
        <AppProvider>
          <DatasetSelectorHarness />
        </AppProvider>
      );
    });
    // Flush async bootstrap promises
    await act(async () => {
      await new Promise((r) => setTimeout(r, 40));
    });

    expect(container.textContent).toContain('Cohort');
    const confirmBtn = container.querySelector(
      '[data-testid="confirm-cohort-btn"]'
    ) as HTMLButtonElement;
    expect(confirmBtn).not.toBeNull();
    expect(confirmBtn.disabled).toBe(true);
    expect(confirmBtn.textContent).toContain('待裁定 (3) 后可固化');

    // Add an inclusion criterion row and verify MED_HIST_NOTE free-text option is disabled
    const addIncBtn = container.querySelector(
      '[data-testid="add-inclusion-btn"]'
    ) as HTMLButtonElement;
    await act(async () => {
      addIncBtn.click();
    });

    const freeTextOpt = container.querySelector(
      'option[value="MED_HIST_NOTE"]'
    ) as HTMLOptionElement | null;
    expect(freeTextOpt).not.toBeNull();
    expect(freeTextOpt?.disabled).toBe(true);
    expect(freeTextOpt?.textContent).toContain('自由文本不可直接筛选');
  });
});
