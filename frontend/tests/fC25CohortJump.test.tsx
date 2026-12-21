// @vitest-environment jsdom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('../src/contexts/AppContext', () => ({ useApp: vi.fn() }));

import { CohortConsortView } from '../src/components/cohort/CohortConsortView';
import { useApp } from '../src/contexts/AppContext';
import { api } from '../src/services/api';
import type { CohortConsortSummary, CohortDraftDetail, CohortDraftSummary, DatasetVariablesResponse } from '../src/types';
import { createInitialAppState, ProjectEpochCoordinator } from '../src/utils/workspaceState';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

describe('SYN-READINESS-01 exact cohort draft navigation', () => {
  let root: Root;
  let container: HTMLDivElement;
  afterEach(async () => {
    if (root) await act(async () => root.unmount());
    container?.remove();
    vi.restoreAllMocks();
  });

  it('opens the intended project, dataset, file and pending draft in the existing builder', async () => {
    const state = createInitialAppState({ persistedProjectId: 'SYN-A' });
    state.selectedDatasetId = 'SYN-RAW';
    state.activeTab = 'cohort';
    state.cohortDraftNavigation = { projectId: 'SYN-A', datasetId: 'SYN-RAW', fileId: 'SYN-FILE', draftId: 'SYN-DRAFT' };
    const dispatch = vi.fn();
    vi.mocked(useApp).mockReturnValue({ state, dispatch, projectEpochCoordinator: new ProjectEpochCoordinator('SYN-A'), refreshDatasets: vi.fn(), viewDatasetMetadata: vi.fn(), viewScript: vi.fn() } as unknown as ReturnType<typeof useApp>);

    const variables = {
      project_id: 'SYN-A', dataset_id: 'SYN-RAW', dataset_name: 'SYN_RAW', file_id: 'SYN-FILE',
      filename: 'SYN_RAW.csv', row_count: 1, column_count: 1, patient_id_column: 'SUBJID',
      available_files: [], governance_notice: 'SYN only', variables: [],
    } as DatasetVariablesResponse;
    const consort = {
      project_id: 'SYN-A', dataset_id: 'SYN-RAW', dataset_name: 'SYN_RAW', file_id: 'SYN-FILE',
      filename: 'SYN_RAW.csv', subject_key: 'SUBJID', n0: 1, n_final: 0,
      total_rule_excluded_count: 0, total_missing_excluded_count: 0,
      total_pending_adjudication_count: 1, total_partial_date_excluded_count: 0,
      conservation_holds: true, confirm_ready: false, confirm_blocked_reason: 'SYN pending',
      final_subject_ids: [], normalized_criteria: [], governance_notice: 'SYN only', steps: [],
    } as CohortConsortSummary;
    const summary = {
      id: 'SYN-DRAFT', project_id: 'SYN-A', dataset_id: 'SYN-RAW', file_id: 'SYN-FILE',
      name: 'SYN_pending_draft', status: 'draft', step_count: 0,
    } as CohortDraftSummary;
    const detail = { ...summary, criteria: [], adjudications: [], consort, subject_key: 'SUBJID' } as CohortDraftDetail;
    vi.spyOn(api, 'getDatasetVariables').mockResolvedValue(variables);
    vi.spyOn(api, 'listCohortDrafts').mockResolvedValue([summary]);
    vi.spyOn(api, 'previewDatasetCohort').mockResolvedValue(consort);
    const getDraft = vi.spyOn(api, 'getCohortDraft').mockResolvedValue(detail);

    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
    await act(async () => root.render(<CohortConsortView />));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

    expect(vi.mocked(api.getDatasetVariables)).toHaveBeenCalledWith('SYN-RAW', 'SYN-A', { fileId: 'SYN-FILE' }, expect.any(AbortSignal));
    expect(getDraft).toHaveBeenCalledWith('SYN-DRAFT', 'SYN-A', expect.any(AbortSignal));
    expect((container.querySelector('[data-testid="cohort-draft-select"]') as HTMLSelectElement).value).toBe('SYN-DRAFT');
    expect(dispatch).toHaveBeenCalledWith({ type: 'SET_COHORT_DRAFT_NAVIGATION', payload: null });
  });
});
