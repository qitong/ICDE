import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type {
  DatasetVariableProfile,
  DatasetVariablesResponse,
} from '../../types';
import {
  buildDirtyUpdateItems,
  buildDraftMapFromVariables,
  CLINICAL_GOVERNANCE_FOOTNOTE,
  CodebookRequestGuard,
  filterVariablesBySearch,
  formatCompletenessSummary,
  formatFiveNumberSummary,
  isDraftRowDirty,
  isVariablesTabAvailable,
  resolveActiveCodebookTarget,
  runExportVariablesCodebookFlow,
  runLoadVariablesCodebookFlow,
  runResetVariablesCodebookFlow,
  runSaveVariablesCodebookFlow,
  startGuardedCodebookFileImport,
  type CodebookFileReaderLike,
} from '../variablesCodebook';
import {
  appReducer,
  createInitialAppState,
  ProjectEpochCoordinator,
} from '../workspaceState';

function makeSyntheticVariable(
  overrides: Partial<DatasetVariableProfile> & { column_name: string }
): DatasetVariableProfile {
  return {
    id: `var-${overrides.column_name}`,
    dataset_id: 'syn-ds-nsclc-01',
    file_id: 'syn-file-nsclc-01',
    column_order: 0,
    inferred_data_type: 'numeric',
    effective_data_type: 'numeric',
    is_type_overridden: false,
    label: null,
    unit: null,
    clinical_role: 'general',
    value_labels: null,
    missing_codes: [],
    description: null,
    total_count: 20,
    non_null_count: 20,
    missing_count: 0,
    null_missing_count: 0,
    sentinel_missing_count: 0,
    missing_rate: 0,
    unique_count: 2,
    unparseable_count: 0,
    quantiles: null,
    frequencies: null,
    other_count: 0,
    ...overrides,
  };
}

function makeSyntheticCodebookResponse(
  projectId: string,
  datasetId: string,
  fileId: string,
  variables: DatasetVariableProfile[]
): DatasetVariablesResponse {
  return {
    dataset_id: datasetId,
    dataset_name: 'SYN_PHASE1_COHORT',
    project_id: projectId,
    file_id: fileId,
    filename: 'SYN_PHASE1_COHORT.csv',
    row_count: 20,
    column_count: variables.length,
    patient_id_column: 'SUBJID',
    available_files: [
      {
        id: fileId,
        file_name: `${fileId}.csv`,
        original_name: 'SYN_PHASE1_COHORT.csv',
        file_type: 'csv',
        row_count: 20,
        column_count: variables.length,
      },
    ],
    governance_notice: CLINICAL_GOVERNANCE_FOOTNOTE,
    variables,
  };
}

describe('S2 Clinical Variable Codebook (F17): Tab Visibility, Draft State, Formatting & Epoch Race Guards', () => {
  it('shows Variables tab only when a dataset or tabular file (.csv/.xlsx/.xls) is active, and resets on project switch', () => {
    let state = createInitialAppState({ persistedProjectId: 'syn-proj-nsclc' });
    assert.equal(isVariablesTabAvailable(state), false);

    // Dataset selected -> Variables tab available
    state = appReducer(state, { type: 'SET_SELECTED_DATASET', payload: 'syn-ds-01' });
    assert.equal(isVariablesTabAvailable(state), true);

    // Tabular CSV file selected -> Variables tab available with preferredFileId
    state = appReducer(state, {
      type: 'SET_SELECTED_FILE_PREVIEW',
      payload: {
        datasetId: 'syn-ds-01',
        fileId: 'syn-file-csv',
        fileName: 'SYN_COHORT.csv',
        fileType: 'csv',
      },
    });
    assert.equal(isVariablesTabAvailable(state), true);
    assert.deepEqual(resolveActiveCodebookTarget(state), {
      projectId: 'syn-proj-nsclc',
      datasetId: 'syn-ds-01',
      preferredFileId: 'syn-file-csv',
    });

    // Non-tabular PDF file -> Variables tab hidden
    state = appReducer(state, {
      type: 'SET_SELECTED_FILE_PREVIEW',
      payload: {
        datasetId: 'syn-ds-01',
        fileId: 'syn-file-pdf',
        fileName: 'SYN_PROTOCOL.pdf',
        fileType: 'pdf',
      },
    });
    assert.equal(isVariablesTabAvailable(state), false);

    // Script selected -> Variables tab hidden
    state = appReducer(state, { type: 'SET_SELECTED_FILE_PREVIEW', payload: null });
    state = appReducer(state, { type: 'SET_SELECTED_SCRIPT', payload: 'syn-sc-01' });
    assert.equal(isVariablesTabAvailable(state), false);

    // Project switch while on `variables` tab resets tab back to `content` and clears dataset selection
    state = appReducer(state, { type: 'SET_SELECTED_SCRIPT', payload: null });
    state = appReducer(state, { type: 'SET_ACTIVE_TAB', payload: 'variables' });
    state = appReducer(state, { type: 'RESET_PROJECT_WORKSPACE', payload: 'syn-proj-htn' });
    assert.equal(state.activeTab, 'content');
    assert.equal(isVariablesTabAvailable(state), false);
  });

  it('tracks dirty drafts, filters variables by name/Chinese label/role, and formats completeness & 5-number quantiles', () => {
    const vars: DatasetVariableProfile[] = [
      makeSyntheticVariable({
        column_name: 'CNSR',
        inferred_data_type: 'numeric',
        effective_data_type: 'numeric',
      }),
      makeSyntheticVariable({
        column_name: 'AGE',
        inferred_data_type: 'numeric',
        effective_data_type: 'numeric',
        total_count: 20,
        non_null_count: 17,
        missing_count: 3,
        null_missing_count: 2,
        sentinel_missing_count: 1,
        missing_rate: 0.15,
        quantiles: { min: 42, p25: 50, median: 58, p75: 68, max: 75 },
      }),
    ];

    const drafts = buildDraftMapFromVariables(vars);
    assert.equal(isDraftRowDirty(vars[0], drafts.CNSR), false);
    assert.deepEqual(buildDirtyUpdateItems(vars, drafts), []);

    // Edit CNSR only
    drafts.CNSR = {
      ...drafts.CNSR,
      effective_data_type: 'categorical',
      clinical_role: 'censoring',
      label: '总生存删失标志',
      value_labels: { '0': '死亡事件', '1': '删失' },
      missing_codes: ['UNK', 'UNK', ' 999 '],
    };
    assert.equal(isDraftRowDirty(vars[0], drafts.CNSR), true);

    const updates = buildDirtyUpdateItems(vars, drafts);
    assert.equal(updates.length, 1);
    assert.deepEqual(updates[0], {
      column_name: 'CNSR',
      effective_data_type: 'categorical',
      label: '总生存删失标志',
      unit: null,
      clinical_role: 'censoring',
      value_labels: { '0': '死亡事件', '1': '删失' },
      missing_codes: ['UNK', '999'],
      description: null,
    });

    // Live search matches Chinese label and clinical role
    assert.equal(filterVariablesBySearch(vars, drafts, '删失标志').length, 1);
    assert.equal(filterVariablesBySearch(vars, drafts, 'censoring')[0].column_name, 'CNSR');
    assert.equal(filterVariablesBySearch(vars, drafts, 'age')[0].column_name, 'AGE');

    // Completeness & 5-number summary formatting
    const comp = formatCompletenessSummary(vars[1]);
    assert.equal(comp.headline, '3 / 20 (15.0%)');
    assert.equal(comp.sentinelDetail, '空值: 2 · 自定义缺失码: 1');
    assert.equal(
      formatFiveNumberSummary(vars[1].quantiles),
      'Min 42 · P25 50 · Med 58 · P75 68 · Max 75'
    );
  });

  it('aborts and drops stale GET/PATCH/reset/export responses and FileReader codebook imports when switching projects or datasets mid-flight', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-proj-nsclc');
    const guard = new CodebookRequestGuard();

    let deferredLoadResolve: ((resp: DatasetVariablesResponse) => void) | null = null;
    let loadSignalAborted = false;

    const committedPayloads: DatasetVariablesResponse[] = [];
    const scopeNsclc = {
      projectId: 'syn-proj-nsclc',
      datasetId: 'syn-ds-nsclc',
      fileId: 'syn-file-nsclc',
    };

    const loadPromise = runLoadVariablesCodebookFlow({
      scope: scopeNsclc,
      coordinator,
      guard,
      api: {
        getDatasetVariables: (_dsId, _pid, _opts, signal) =>
          new Promise<DatasetVariablesResponse>((resolve) => {
            signal?.addEventListener('abort', () => {
              loadSignalAborted = true;
            });
            deferredLoadResolve = resolve;
          }),
      },
      onLoading: () => {},
      onError: () => {},
      onResolved: (resp) => committedPayloads.push(resp),
    });

    // Switch active project from SYN-PROJ-NSCLC -> SYN-PROJ-HTN while GET is in flight
    coordinator.advanceEpoch('syn-proj-htn');
    assert.equal(loadSignalAborted, true);

    // Late resolution from SYN-PROJ-NSCLC must be dropped (`committed: false`, 0 state writes)
    deferredLoadResolve!(
      makeSyntheticCodebookResponse('syn-proj-nsclc', 'syn-ds-nsclc', 'syn-file-nsclc', [
        makeSyntheticVariable({ column_name: 'CNSR', label: 'STALE_NSCLC_LABEL' }),
      ])
    );
    const loadOutcome = await loadPromise;
    assert.equal(loadOutcome.committed, false);
    assert.equal(committedPayloads.length, 0);

    // Test FileReader codebook import race across project switch (both during FileReader read AND during POST /import)
    let fakeReaderAborted = false;
    const fakeReader: CodebookFileReaderLike<{ name: string }> = {
      result: null,
      onload: null,
      onerror: null,
      abort: () => {
        fakeReaderAborted = true;
      },
      readAsText: () => {
        // Async completion controlled by test
      },
    };

    let importApiCalled = 0;
    const scopeHtn = {
      projectId: 'syn-proj-htn',
      datasetId: 'syn-ds-htn',
      fileId: 'syn-file-htn',
    };

    const { promise: importPromise } = startGuardedCodebookFileImport({
      file: { name: 'syn_htn_codebook.csv' },
      scope: scopeHtn,
      mountedRef: { current: true },
      coordinator,
      guard,
      createReader: () => fakeReader,
      api: {
        importDatasetVariables: async () => {
          importApiCalled += 1;
          return makeSyntheticCodebookResponse('syn-proj-htn', 'syn-ds-htn', 'syn-file-htn', []);
        },
      },
      onSaving: () => {},
      onError: () => {},
      onImported: (resp) => committedPayloads.push(resp),
    });

    // Switch project BEFORE FileReader onload fires -> reader is aborted and import API is NEVER called!
    coordinator.advanceEpoch('syn-proj-cardio');
    assert.equal(fakeReaderAborted, true);
    fakeReader.result = 'column_name,label\nSBP,收缩压\n';
    await fakeReader.onload?.();

    const importOutcome = await importPromise;
    assert.equal(importOutcome.committed, false);
    assert.equal(importApiCalled, 0);
    assert.equal(committedPayloads.length, 0);

    // Also verify dataset switch within the same project invalidates stale PATCH / reset / export
    const scopeCardioDs1 = {
      projectId: 'syn-proj-cardio',
      datasetId: 'syn-ds-cardio-1',
      fileId: 'syn-file-1',
    };
    const scopeCardioDs2 = {
      projectId: 'syn-proj-cardio',
      datasetId: 'syn-ds-cardio-2',
      fileId: 'syn-file-2',
    };

    let resolveSaveDs1: ((resp: DatasetVariablesResponse) => void) | null = null;
    const saveDs1Promise = runSaveVariablesCodebookFlow({
      scope: scopeCardioDs1,
      updates: [{ column_name: 'SBP', label: 'STALE_DS1' }],
      coordinator,
      guard,
      api: {
        updateDatasetVariables: () =>
          new Promise<DatasetVariablesResponse>((resolve) => {
            resolveSaveDs1 = resolve;
          }),
      },
      onSaving: () => {},
      onError: () => {},
      onSaved: (resp) => committedPayloads.push(resp),
    });

    // Researcher switches to Dataset 2 before Dataset 1 PATCH finishes
    guard.syncTarget(scopeCardioDs2);
    resolveSaveDs1!(
      makeSyntheticCodebookResponse('syn-proj-cardio', 'syn-ds-cardio-1', 'syn-file-1', [])
    );
    const saveDs1Outcome = await saveDs1Promise;
    assert.equal(saveDs1Outcome.committed, false);
    assert.equal(committedPayloads.length, 0);

    // Valid reset and export on active Dataset 2 succeed cleanly
    let exportedFile = '';
    const resetDs2Outcome = await runResetVariablesCodebookFlow({
      scope: scopeCardioDs2,
      columnNames: ['SBP'],
      resetTypeOnly: true,
      coordinator,
      guard,
      api: {
        resetDatasetVariables: async () =>
          makeSyntheticCodebookResponse('syn-proj-cardio', 'syn-ds-cardio-2', 'syn-file-2', [
            makeSyntheticVariable({
              dataset_id: 'syn-ds-cardio-2',
              file_id: 'syn-file-2',
              column_name: 'SBP',
            }),
          ]),
      },
      onSaving: () => {},
      onError: () => {},
      onReset: (resp) => committedPayloads.push(resp),
    });
    assert.equal(resetDs2Outcome.committed, true);
    assert.equal(committedPayloads.length, 1);
    assert.equal(committedPayloads[0].dataset_id, 'syn-ds-cardio-2');

    const exportDs2Outcome = await runExportVariablesCodebookFlow({
      scope: scopeCardioDs2,
      format: 'json',
      coordinator,
      guard,
      api: {
        exportDatasetVariables: async () => ({
          content: '{"variables":[]}',
          filename: 'SYN_CARDIO_2_codebook.json',
          contentType: 'application/json',
        }),
      },
      onExporting: () => {},
      onError: () => {},
      onExported: ({ filename }) => {
        exportedFile = filename;
      },
    });
    assert.equal(exportDs2Outcome.committed, true);
    assert.equal(exportedFile, 'SYN_CARDIO_2_codebook.json');
  });

  it('canonicalizes default dataset selection (fileId: undefined -> resolved file_id) so JSON & CSV exports commit cleanly while still rejecting cross-file/dataset/project stale exports (P1-1)', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-proj-nsclc');
    const guard = new CodebookRequestGuard();

    // 1. Default dataset click: loadVariables invoked with `fileId: undefined`
    const defaultDatasetScope = {
      projectId: 'syn-proj-nsclc',
      datasetId: 'syn-ds-default',
      fileId: undefined,
    };

    let loadedResponse: DatasetVariablesResponse | null = null;
    let loadingState = false;

    const loadRes = await runLoadVariablesCodebookFlow({
      scope: defaultDatasetScope,
      coordinator,
      guard,
      api: {
        getDatasetVariables: async (dsId, pid, opts) => {
          assert.equal(opts?.fileId, undefined);
          return makeSyntheticCodebookResponse(pid, dsId, 'syn-file-1', [
            makeSyntheticVariable({
              dataset_id: dsId,
              file_id: 'syn-file-1',
              column_name: 'SUBJID',
              clinical_role: 'primary_key',
            }),
          ]);
        },
      },
      onLoading: (l) => {
        loadingState = l;
      },
      onError: (err) => {
        assert.equal(err, null);
      },
      onResolved: (resp) => {
        loadedResponse = resp;
      },
    });

    assert.equal(loadRes.committed, true);
    assert.equal(loadingState, false);
    assert.ok(loadedResponse);
    assert.equal((loadedResponse as DatasetVariablesResponse).file_id, 'syn-file-1');
    assert.deepEqual(guard.getActiveScope(), {
      projectId: 'syn-proj-nsclc',
      datasetId: 'syn-ds-default',
      fileId: 'syn-file-1',
    });

    // 2. Immediately export JSON & CSV using the resolved `codebookData.file_id` ('syn-file-1'),
    //    AND verify `fileId: undefined` fallback also uses canonicalized 'syn-file-1'.
    const exportedCalls: Array<{ format: string; requestedFileId: string | undefined; filename: string }> = [];

    for (const fmt of ['json', 'csv'] as const) {
      const expOutcome = await runExportVariablesCodebookFlow({
        scope: {
          projectId: 'syn-proj-nsclc',
          datasetId: 'syn-ds-default',
          fileId: 'syn-file-1',
        },
        format: fmt,
        coordinator,
        guard,
        api: {
          exportDatasetVariables: async (_dsId, format, _pid, opts) => ({
            content: format === 'json' ? '{"variables":[]}' : 'column_name\nSUBJID\n',
            filename: `SYN_DEFAULT_codebook.${format}`,
            contentType: format === 'json' ? 'application/json' : 'text/csv',
            ...(exportedCalls.push({
              format,
              requestedFileId: opts?.fileId,
              filename: `SYN_DEFAULT_codebook.${format}`,
            }) && {}),
          }),
        },
        onExporting: () => {},
        onError: (err) => assert.equal(err, null),
        onExported: () => {},
      });
      assert.equal(expOutcome.committed, true);
    }

    const fallbackExport = await runExportVariablesCodebookFlow({
      scope: {
        projectId: 'syn-proj-nsclc',
        datasetId: 'syn-ds-default',
        fileId: undefined,
      },
      format: 'json',
      coordinator,
      guard,
      api: {
        exportDatasetVariables: async (_dsId, format, _pid, opts) => {
          exportedCalls.push({
            format,
            requestedFileId: opts?.fileId,
            filename: 'SYN_DEFAULT_FALLBACK_codebook.json',
          });
          return {
            content: '{"variables":[]}',
            filename: 'SYN_DEFAULT_FALLBACK_codebook.json',
            contentType: 'application/json',
          };
        },
      },
      onExporting: () => {},
      onError: () => {},
      onExported: () => {},
    });
    assert.equal(fallbackExport.committed, true);
    assert.deepEqual(exportedCalls, [
      { format: 'json', requestedFileId: 'syn-file-1', filename: 'SYN_DEFAULT_codebook.json' },
      { format: 'csv', requestedFileId: 'syn-file-1', filename: 'SYN_DEFAULT_codebook.csv' },
      {
        format: 'json',
        requestedFileId: 'syn-file-1',
        filename: 'SYN_DEFAULT_FALLBACK_codebook.json',
      },
    ]);

    // 3. Stale export rejection when switching to another file ('syn-file-2'), dataset, or project mid-export
    let resolveInFlightExport:
      | ((res: { content: string; filename: string; contentType: string }) => void)
      | null = null;
    let staleExportCommittedCount = 0;

    const inFlightFileExport = runExportVariablesCodebookFlow({
      scope: {
        projectId: 'syn-proj-nsclc',
        datasetId: 'syn-ds-default',
        fileId: 'syn-file-1',
      },
      format: 'csv',
      coordinator,
      guard,
      api: {
        exportDatasetVariables: () =>
          new Promise((resolve) => {
            resolveInFlightExport = resolve;
          }),
      },
      onExporting: () => {},
      onError: () => {},
      onExported: () => {
        staleExportCommittedCount += 1;
      },
    });

    // User switches file dropdown to 'syn-file-2' while 'syn-file-1' export is in flight
    guard.syncTarget({
      projectId: 'syn-proj-nsclc',
      datasetId: 'syn-ds-default',
      fileId: 'syn-file-2',
    });
    resolveInFlightExport!({
      content: 'STALE',
      filename: 'STALE.csv',
      contentType: 'text/csv',
    });
    const staleFileOutcome = await inFlightFileExport;
    assert.equal(staleFileOutcome.committed, false);
    assert.equal(staleExportCommittedCount, 0);

    // Calling export with mismatched fileId ('syn-file-1' while active is 'syn-file-2') is immediately rejected
    const mismatchedExport = await runExportVariablesCodebookFlow({
      scope: {
        projectId: 'syn-proj-nsclc',
        datasetId: 'syn-ds-default',
        fileId: 'syn-file-1',
      },
      format: 'json',
      coordinator,
      guard,
      api: {
        exportDatasetVariables: async () => {
          throw new Error('Should not be called on mismatched file scope');
        },
      },
      onExporting: () => {},
      onError: () => {},
      onExported: () => {
        staleExportCommittedCount += 1;
      },
    });
    assert.equal(mismatchedExport.committed, false);
    assert.equal(staleExportCommittedCount, 0);
  });
});
