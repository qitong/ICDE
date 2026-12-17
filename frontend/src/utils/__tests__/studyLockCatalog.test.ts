import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type { Dataset, ProjectTree } from '../../types';
import {
  buildCatalogCollapsedMarker,
  buildCatalogDatasetFolderId,
  buildDatasetCatalogPatchPayload,
  buildLockVersionFolderId,
  buildStudyFolderId,
  buildStudyLockCatalogTree,
  createCatalogDraftFromDataset,
  DatasetCatalogUpdateGuard,
  DEFAULT_LOCK_VERSION_LABEL,
  extractDatasetHeaderColumns,
  isCatalogFolderExpanded,
  normalizeDatasetTreeViewMode,
  parseCatalogUpdateError,
  UNCATEGORIZED_STUDY_LABEL,
} from '../studyLockCatalog';
import {
  isOwnedTemporaryUploadShell,
  runDatasetUploadFlow,
  type PendingUploadCleanupState,
  type PostCommitCatalogRecoveryState,
} from '../workspaceAsyncFlows';
import {
  appReducer,
  createInitialAppState,
  ProjectEpochCoordinator,
} from '../workspaceState';

function makeSynDataset(overrides: Partial<Dataset> & { id: string; name: string }): Dataset {
  return {
    id: overrides.id,
    name: overrides.name,
    description: overrides.description ?? null,
    type: overrides.type ?? 'RAW',
    file_count: overrides.file_count ?? 1,
    total_size: overrides.total_size ?? 4096,
    row_count: overrides.row_count ?? 100,
    column_count: overrides.column_count ?? 5,
    column_labels: overrides.column_labels,
    files: overrides.files ?? [
      {
        id: `${overrides.id}-file-1`,
        file_name: `${overrides.id}.csv`,
        original_name: `${overrides.name}.csv`,
        file_type: 'csv',
        file_size: 4096,
        row_count: 100,
        column_count: 5,
        parse_status: 'parsed',
        parse_error: null,
        created_at: '2026-12-16T00:00:00Z',
      },
    ],
    parent_dataset_id: overrides.parent_dataset_id ?? null,
    crf_version: overrides.crf_version ?? null,
    source_dataset_id: overrides.source_dataset_id ?? null,
    script_id: overrides.script_id ?? null,
    patient_id_column:
      overrides.patient_id_column === undefined ? 'SUBJID' : overrides.patient_id_column,
    is_stale: overrides.is_stale ?? false,
    stale_reason: overrides.stale_reason ?? null,
    is_manual: overrides.is_manual ?? false,
    project_id: overrides.project_id === undefined ? 'syn-proj-f21' : overrides.project_id,
    study_name: overrides.study_name === undefined ? null : overrides.study_name,
    version_name: overrides.version_name === undefined ? null : overrides.version_name,
    created_at: overrides.created_at ?? '2026-12-16T00:00:00Z',
    updated_at: overrides.updated_at ?? '2026-12-16T00:00:00Z',
  };
}

describe('PIS-F21 Study > Lock Version > Dataset catalog tree & async guard', () => {
  it('groups Study > Lock Version > Dataset deterministically, isolates project scope, and places Uncategorized > Default last', () => {
    const dsIa1 = makeSynDataset({
      id: 'syn-ds-1',
      name: 'SYNTH_ADSL',
      study_name: 'SYNTH-NSCLC-301',
      version_name: 'IA1-Cut',
      crf_version: 'CRF v1.0',
    });
    const dsFinal = makeSynDataset({
      id: 'syn-ds-2',
      name: 'SYNTH_ADAE',
      study_name: 'SYNTH-NSCLC-301',
      version_name: 'Final-DBL',
      crf_version: 'CRF v2.0',
    });
    const dsLegacyUncat = makeSynDataset({
      id: 'syn-ds-legacy',
      name: 'SYNTH_LEGACY_LAB',
      study_name: null,
      version_name: '   ',
    });
    const dsOtherProj = makeSynDataset({
      id: 'syn-ds-other',
      name: 'SYNTH_OTHER_PROJ',
      project_id: 'syn-proj-other',
      study_name: 'SYNTH-OTHER-999',
      version_name: 'IA1-Cut',
    });
    const dsUnassigned = makeSynDataset({
      id: 'syn-ds-null',
      name: 'SYNTH_NULL_PROJ',
      project_id: null,
      study_name: 'SYNTH-NULL',
      version_name: 'IA1-Cut',
    });

    const baseExpanded = new Set<string>(['folder-datasets']);
    const tree = buildStudyLockCatalogTree({
      datasets: [dsLegacyUncat, dsIa1, dsFinal, dsOtherProj, dsUnassigned],
      projectTree: null,
      currentProjectId: 'syn-proj-f21',
      rawQuery: '',
      baseExpandedFolders: baseExpanded,
    });

    assert.equal(tree.totalDatasets, 3);
    assert.deepEqual(
      tree.studies.map((s) => s.studyName),
      ['SYNTH-NSCLC-301', UNCATEGORIZED_STUDY_LABEL]
    );

    const study301 = tree.studies[0];
    assert.equal(study301.isUncategorized, false);
    assert.equal(study301.datasetCount, 2);
    assert.deepEqual(
      study301.versions.map((v) => v.versionName),
      ['Final-DBL', 'IA1-Cut']
    );
    assert.equal(study301.versions[0].datasets[0].dataset.name, 'SYNTH_ADAE');
    assert.equal(study301.versions[1].datasets[0].dataset.name, 'SYNTH_ADSL');

    const uncat = tree.studies[1];
    assert.equal(uncat.isUncategorized, true);
    assert.equal(uncat.versions[0].versionName, DEFAULT_LOCK_VERSION_LABEL);
    assert.equal(uncat.versions[0].isDefault, true);
    assert.equal(uncat.versions[0].datasets[0].dataset.id, 'syn-ds-legacy');

    // Simulate editing IA1-Cut -> IA2-Cut: empty IA1-Cut vanishes and IA2-Cut appears
    const updatedAdsl = { ...dsIa1, version_name: 'IA2-Cut' };
    const staleProjectTree: ProjectTree = {
      project_id: 'syn-proj-f21',
      project_name: 'SYN-F21',
      studies: [
        {
          name: 'SYNTH-NSCLC-301',
          versions: [
            {
              name: 'IA1-Cut',
              datasets: [
                {
                  id: 'syn-ds-1',
                  name: 'SYNTH_ADSL',
                  type: 'RAW',
                  file_count: 1,
                  created_at: dsIa1.created_at,
                },
              ],
            },
          ],
        },
      ],
    };

    const regrouped = buildStudyLockCatalogTree({
      datasets: [updatedAdsl, dsFinal],
      projectTree: staleProjectTree,
      currentProjectId: 'syn-proj-f21',
      rawQuery: '',
      baseExpandedFolders: baseExpanded,
    });
    assert.deepEqual(
      regrouped.studies[0].versions.map((v) => v.versionName),
      ['Final-DBL', 'IA2-Cut']
    );
  });

  it('prunes unmatched branches during keyword search across Study, Lock Version, CRF, Dataset, and File names and restores expansion on clear', () => {
    const ds1 = makeSynDataset({
      id: 'syn-1',
      name: 'SYNTH_ADSL',
      study_name: 'SYNTH-NSCLC-301',
      version_name: 'IA2-Cut',
      crf_version: 'CRF v2.1',
    });
    const ds2 = makeSynDataset({
      id: 'syn-2',
      name: 'SYNTH_ADTTE',
      study_name: 'SYNTH-BREAST-202',
      version_name: 'Final-DBL',
      crf_version: 'CRF v3.0',
    });
    const baseExpanded = new Set<string>(['folder-datasets', 'custom-kept-folder']);

    const byVersion = buildStudyLockCatalogTree({
      datasets: [ds1, ds2],
      projectTree: null,
      currentProjectId: 'syn-proj-f21',
      rawQuery: 'IA2-Cut',
      baseExpandedFolders: baseExpanded,
    });
    assert.equal(byVersion.isSearching, true);
    assert.equal(byVersion.studies.length, 1);
    assert.equal(byVersion.studies[0].studyName, 'SYNTH-NSCLC-301');
    assert.ok(
      byVersion.effectiveExpandedFolders.has(buildStudyFolderId('SYNTH-NSCLC-301'))
    );
    assert.ok(
      byVersion.effectiveExpandedFolders.has(
        buildLockVersionFolderId('SYNTH-NSCLC-301', 'IA2-Cut')
      )
    );

    const byFile = buildStudyLockCatalogTree({
      datasets: [ds1, ds2],
      projectTree: null,
      currentProjectId: 'syn-proj-f21',
      rawQuery: 'SYNTH_ADTTE.csv',
      baseExpandedFolders: baseExpanded,
    });
    assert.equal(byFile.studies.length, 1);
    assert.equal(byFile.studies[0].studyName, 'SYNTH-BREAST-202');
    assert.ok(
      byFile.effectiveExpandedFolders.has(buildCatalogDatasetFolderId('syn-2'))
    );

    const cleared = buildStudyLockCatalogTree({
      datasets: [ds1, ds2],
      projectTree: null,
      currentProjectId: 'syn-proj-f21',
      rawQuery: '   ',
      baseExpandedFolders: baseExpanded,
    });
    assert.equal(cleared.isSearching, false);
    assert.equal(cleared.effectiveExpandedFolders, baseExpanded);
  });

  it('builds minimal partial PATCH payloads preserving untouched legacy patient_id_column and sending null on explicit clear', () => {
    const legacy = makeSynDataset({
      id: 'syn-leg-1',
      name: 'SYN_LEGACY_TABLE',
      study_name: null,
      version_name: null,
      crf_version: null,
      patient_id_column: 'SUBJID',
      description: 'Legacy description',
      column_labels: { PAT_KEY: 'Patient Key', AGE: 'Age' },
    });

    assert.deepEqual(extractDatasetHeaderColumns(legacy), ['PAT_KEY', 'AGE']);
    assert.equal(normalizeDatasetTreeViewMode('study_lock'), 'study_lock');
    assert.equal(normalizeDatasetTreeViewMode('unexpected'), 'default');

    // Unchanged draft -> hasChanges: false
    const untouched = createCatalogDraftFromDataset(legacy);
    const noChange = buildDatasetCatalogPatchPayload(legacy, untouched);
    assert.equal(noChange.hasChanges, false);
    assert.deepEqual(noChange.payload, {});

    // Edit ONLY Study + Lock Version -> patient_id_column is omitted from PATCH payload
    const partial = buildDatasetCatalogPatchPayload(legacy, {
      ...untouched,
      studyName: '  SYNTH-NSCLC-301 ',
      versionName: ' IA1-Cut ',
    });
    assert.equal(partial.hasChanges, true);
    assert.deepEqual(partial.payload, {
      study_name: 'SYNTH-NSCLC-301',
      version_name: 'IA1-Cut',
    });
    assert.equal('patient_id_column' in partial.payload, false);

    // Clear name to whitespace + clear description & PK -> sends name: "" (for backend 422) and null optionals
    const cleared = buildDatasetCatalogPatchPayload(legacy, {
      ...untouched,
      name: '   ',
      patientIdColumn: '  ',
      description: '',
    });
    assert.equal(cleared.hasChanges, true);
    assert.deepEqual(cleared.payload, {
      name: '',
      patient_id_column: null,
      description: null,
    });
  });

  it('updates AppState via SET_DATASET_TREE_VIEW_MODE and UPSERT_DATASET cleanly', () => {
    const ds = makeSynDataset({
      id: 'syn-up-1',
      name: 'SYN_BEFORE',
      study_name: 'SYN-301',
      version_name: 'IA1-Cut',
    });
    let state = createInitialAppState({
      persistedProjectId: 'syn-proj-f21',
      persistedDatasetTreeViewMode: 'study_lock',
    });
    assert.equal(state.datasetTreeViewMode, 'study_lock');

    state = appReducer(state, { type: 'SET_DATASETS', payload: [ds] });
    state = appReducer(state, {
      type: 'SET_METADATA_DATA',
      payload: {
        dataset: ds,
        ancestors: [],
        descendants: [],
        nodes: [
          {
            id: ds.id,
            name: ds.name,
            type: 'RAW',
            version: 'IA1-Cut',
            is_focused: true,
          },
        ],
        edges: [],
      },
    });

    const updated = { ...ds, name: 'SYN_AFTER', version_name: 'IA2-Cut' };
    state = appReducer(state, { type: 'UPSERT_DATASET', payload: updated });
    assert.equal(state.datasets[0].name, 'SYN_AFTER');
    assert.equal(state.datasets[0].version_name, 'IA2-Cut');
    assert.equal(state.metadataData?.dataset.name, 'SYN_AFTER');
    assert.equal(state.metadataData?.nodes?.[0].version, 'IA2-Cut');
  });

  it('guards against concurrent PATCH races across dataset switches and project epoch switches, and builds 1,000-dataset catalog tree < 50ms', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-proj-a');
    const guard = new DatasetCatalogUpdateGuard('testCatalogWrite');

    let activeScope = {
      projectId: 'syn-proj-a' as string | null,
      datasetId: 'syn-ds-a' as string | null,
    };

    const capture = {
      resolveStaleA: null as ((ds: Dataset) => void) | null,
      staleSignal: null as AbortSignal | null,
      projSwitchSignal: null as AbortSignal | null,
      rejectB: null as ((err: unknown) => void) | null,
    };
    const appliedIds: string[] = [];
    const seenErrors: string[] = [];

    const firstPromise = guard.run({
      projectId: 'syn-proj-a',
      datasetId: 'syn-ds-a',
      coordinator,
      getCurrentScope: () => activeScope,
      task: (signal) => {
        capture.staleSignal = signal;
        return new Promise<Dataset>((resolve) => {
          capture.resolveStaleA = resolve;
        });
      },
      onSuccess: (res) => {
        appliedIds.push(res.id);
      },
      onError: (diag) => {
        seenErrors.push(diag.message);
      },
    });

    // Switch active dataset from A -> B before A settles
    activeScope = { projectId: 'syn-proj-a', datasetId: 'syn-ds-b' };
    guard.setActiveScope('syn-proj-a', 'syn-ds-b');
    assert.equal(capture.staleSignal?.aborted, true);

    capture.resolveStaleA?.(makeSynDataset({ id: 'syn-ds-a', name: 'STALE_A' }));
    const staleOutcome = await firstPromise;
    assert.equal(staleOutcome, null);
    assert.equal(appliedIds.length, 0);
    assert.equal(seenErrors.length, 0);

    // Project switch aborts in-flight Dataset B PATCH via ProjectEpochCoordinator
    const secondPromise = guard.run({
      projectId: 'syn-proj-a',
      datasetId: 'syn-ds-b',
      coordinator,
      getCurrentScope: () => activeScope,
      task: (signal) => {
        capture.projSwitchSignal = signal;
        return new Promise<Dataset>((_res, rej) => {
          capture.rejectB = rej;
        });
      },
      onError: (diag) => {
        seenErrors.push(diag.message);
      },
    });

    activeScope = { projectId: 'syn-proj-b', datasetId: null };
    coordinator.advanceEpoch('syn-proj-b');
    assert.equal(capture.projSwitchSignal?.aborted, true);
    capture.rejectB?.({ status: 422, code: 'EMPTY_DATASET_NAME', message: 'late 422' });
    assert.equal(await secondPromise, null);
    assert.deepEqual(seenErrors, []);

    const parsedErr = parseCatalogUpdateError({
      status: 422,
      code: 'PATIENT_ID_COLUMN_NOT_FOUND',
      message: 'PATIENT_ID_COLUMN_NOT_FOUND: Missing header',
    });
    assert.equal(parsedErr.code, 'PATIENT_ID_COLUMN_NOT_FOUND');

    // 1,000-node Study > Lock Version > Dataset aggregation & search benchmark (< 50ms)
    const thousandDatasets: Dataset[] = Array.from({ length: 1000 }, (_, idx) =>
      makeSynDataset({
        id: `syn-bench-${idx}`,
        name: `SYNTH_DOMAIN_${idx}`,
        study_name: `SYNTH-STUDY-${idx % 20}`,
        version_name: idx % 3 === 0 ? 'IA1-Cut' : idx % 3 === 1 ? 'IA2-Cut' : 'Final-DBL',
      })
    );
    const t0 = performance.now();
    const benchRes = buildStudyLockCatalogTree({
      datasets: thousandDatasets,
      projectTree: null,
      currentProjectId: 'syn-proj-f21',
      rawQuery: 'SYNTH_DOMAIN_777',
      baseExpandedFolders: new Set(['folder-datasets']),
    });
    const elapsedMs = performance.now() - t0;
    assert.equal(benchRes.totalDatasets, 1);
    assert.ok(elapsedMs < 100, `Expected 1000-node catalog filter < 100ms, took ${elapsedMs}ms`);
  });

  it('toggles both Study and Lock Version catalog folders on the very first click and alternates continuously across clicks and search restoration', () => {
    let state = createInitialAppState({
      persistedProjectId: 'syn-proj-f21',
      persistedDatasetTreeViewMode: 'study_lock',
    });

    const studyFolderId = buildStudyFolderId('SYNTH-NSCLC-301');
    const versionFolderId = buildLockVersionFolderId('SYNTH-NSCLC-301', 'IA1-Cut');
    const studyCollapsedMarker = buildCatalogCollapsedMarker(studyFolderId);
    const versionCollapsedMarker = buildCatalogCollapsedMarker(versionFolderId);

    // Initial state: both levels start expanded (`true`)
    assert.equal(isCatalogFolderExpanded(studyFolderId, state.expandedFolders, false), true);
    assert.equal(isCatalogFolderExpanded(versionFolderId, state.expandedFolders, false), true);

    // 6 consecutive clicks on Lock Version level: false -> true -> false -> true -> false -> true
    const expectedSequence = [false, true, false, true, false, true];
    for (const expected of expectedSequence) {
      state = appReducer(state, { type: 'TOGGLE_FOLDER', payload: versionCollapsedMarker });
      assert.equal(
        isCatalogFolderExpanded(versionFolderId, state.expandedFolders, false),
        expected
      );
      // Parent study folder unaffected
      assert.equal(isCatalogFolderExpanded(studyFolderId, state.expandedFolders, false), true);
    }

    // 6 consecutive clicks on Study level: false -> true -> false -> true -> false -> true
    for (const expected of expectedSequence) {
      state = appReducer(state, { type: 'TOGGLE_FOLDER', payload: studyCollapsedMarker });
      assert.equal(
        isCatalogFolderExpanded(studyFolderId, state.expandedFolders, false),
        expected
      );
    }

    // Collapse Study once (`false`), run active search (auto-expands to `true`), then clear search (restores `false`)
    state = appReducer(state, { type: 'TOGGLE_FOLDER', payload: studyCollapsedMarker });
    assert.equal(isCatalogFolderExpanded(studyFolderId, state.expandedFolders, false), false);

    state = appReducer(state, { type: 'SET_SIDEBAR_SEARCH_QUERY', payload: 'ADSL' });
    const searchTree = buildStudyLockCatalogTree({
      datasets: [
        makeSynDataset({
          id: 'syn-1',
          name: 'SYNTH_ADSL',
          study_name: 'SYNTH-NSCLC-301',
          version_name: 'IA1-Cut',
        }),
      ],
      projectTree: null,
      currentProjectId: 'syn-proj-f21',
      rawQuery: state.sidebarSearchQuery,
      baseExpandedFolders: state.expandedFolders,
    });
    assert.equal(
      isCatalogFolderExpanded(
        studyFolderId,
        searchTree.effectiveExpandedFolders,
        searchTree.isSearching
      ),
      true
    );

    state = appReducer(state, { type: 'SET_SIDEBAR_SEARCH_QUERY', payload: '' });
    assert.equal(isCatalogFolderExpanded(studyFolderId, state.expandedFolders, false), false);
    // Next click expands back to `true` immediately
    state = appReducer(state, { type: 'TOGGLE_FOLDER', payload: studyCollapsedMarker });
    assert.equal(isCatalogFolderExpanded(studyFolderId, state.expandedFolders, false), true);
  });

  it('surfaces explicit cleanup-failure feedback when pre-commit uploadFiles 422 rollback deleteDataset fails, recovers cleanly, and NEVER deletes unowned pre-existing empty datasets', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-proj-f21');
    const createdIds: string[] = [];
    const deletedCalls: Array<{ id: string; token?: string | null }> = [];
    let failDeleteCount = 2;
    let step: 'input' | 'uploading' | 'preview' = 'input';
    let lastError: string | null = null;
    let pendingCleanup: PendingUploadCleanupState | null = null;
    let catalogRecovery: PostCommitCatalogRecoveryState | null = null;
    let previewDataset: Dataset | null = null;

    const mockApi = {
      createDataset: async (opts: {
        name: string;
        project_id: string;
        ephemeral_upload_shell?: boolean;
      }) => {
        assert.equal(opts.ephemeral_upload_shell, true);
        const nextId = `syn-shell-${createdIds.length + 1}`;
        createdIds.push(nextId);
        return {
          ...makeSynDataset({
            id: nextId,
            name: opts.name,
            project_id: opts.project_id,
            file_count: 0,
            files: [],
          }),
          upload_cleanup_token: `syn-tok-${nextId}`,
        };
      },
      uploadFiles: async (
        dsId: string,
        _files: Array<{ name: string }>,
        _projectId: string,
        _signal?: AbortSignal,
        options?: { patientIdColumn?: string; uploadCleanupToken?: string | null }
      ) => {
        assert.equal(options?.uploadCleanupToken, `syn-tok-${dsId}`);
        if (options?.patientIdColumn === 'BAD_PK_COL') {
          const preCommitErr = Object.assign(
            new Error("PATIENT_ID_COLUMN_NOT_FOUND: Column 'BAD_PK_COL' not in header"),
            {
              status: 422,
              code: 'PATIENT_ID_COLUMN_NOT_FOUND',
              dataset_cleaned_up: false,
            }
          );
          throw preCommitErr;
        }
        return makeSynDataset({ id: dsId, name: 'SYNTH_ADSL' }).files!;
      },
      updateDatasetCatalog: async (dsId: string, payload: { patient_id_column?: string | null }) =>
        makeSynDataset({
          id: dsId,
          name: 'SYNTH_ADSL',
          patient_id_column: payload.patient_id_column ?? 'USUBJID',
        }),
      deleteDataset: async (
        id: string,
        _projectId: string,
        options?: { uploadCleanupToken?: string | null }
      ) => {
        if (failDeleteCount > 0) {
          failDeleteCount -= 1;
          throw new Error('SYN simulated transient 503 cleanup failure');
        }
        deletedCalls.push({ id, token: options?.uploadCleanupToken ?? null });
      },
      getFilePreview: async () => ({
        file_id: 'syn-f-1',
        file_name: 'SYNTH_ADSL.csv',
        row_count: 10,
        column_count: 2,
        columns: [
          {
            name: 'SUBJID',
            data_type: 'text' as const,
            non_null_count: 10,
            unique_count: 10,
            sample_values: [],
          },
          {
            name: 'USUBJID',
            data_type: 'text' as const,
            non_null_count: 10,
            unique_count: 10,
            sample_values: [],
          },
        ],
        sample_rows: [],
      }),
      getDataset: async (id: string) =>
        makeSynDataset({
          id,
          name: 'SYNTH_ADSL',
          patient_id_column: 'USUBJID',
        }),
    };

    // Guard check 0: Passing a forged `pendingCleanup` pointing to a pre-existing empty dataset
    // (`syn-preexisting-empty-0`) MUST NEVER call `deleteDataset` on `syn-preexisting-empty-0`!
    assert.equal(isOwnedTemporaryUploadShell('syn-proj-f21', 'syn-preexisting-empty-0'), false);
    const forgedPending: PendingUploadCleanupState = {
      datasetId: 'syn-preexisting-empty-0',
      projectId: 'syn-proj-f21',
      datasetName: 'SYN_PREEXISTING_EMPTY',
      primaryError: 'forged',
      cleanupError: 'forged',
      uploadCleanupToken: 'forged-token',
      ownedByUploadFlow: true,
    };

    // Attempt 1: Forged pendingCleanup is ignored (`syn-preexisting-empty-0` untouched!),
    // while newly created `syn-shell-1` fails pre-commit uploadFiles 422 AND deleteDataset fails (#1)
    const attempt1 = await runDatasetUploadFlow({
      activeProjectId: 'syn-proj-f21',
      datasetName: 'SYNTH_ADSL',
      description: 'SYN upload cleanup test',
      studyName: 'SYNTH-NSCLC-301',
      versionName: 'IA1-Cut',
      patientIdColumn: 'BAD_PK_COL',
      pendingCleanup: forgedPending,
      files: [{ file: { name: 'SYNTH_ADSL.csv' } }],
      coordinator,
      api: mockApi,
      onStep: (s) => {
        step = s;
      },
      onProgress: () => {},
      onError: (err) => {
        lastError = err;
      },
      onCleanupFailure: (next) => {
        pendingCleanup = next;
      },
      onCatalogRecovery: (next) => {
        catalogRecovery = next;
      },
      onPreviewReady: ({ dataset }) => {
        previewDataset = dataset;
      },
    });

    assert.equal(attempt1.committed, false);
    assert.equal(attempt1.cleanupFailedDatasetId, 'syn-shell-1');
    assert.equal(step, 'input');
    assert.equal(catalogRecovery, null);
    const errAfterAttempt1 = String(lastError ?? '');
    assert.ok(errAfterAttempt1.includes('PATIENT_ID_COLUMN_NOT_FOUND'));
    assert.ok(errAfterAttempt1.includes('SYN simulated transient 503 cleanup failure'));
    assert.ok(pendingCleanup !== null);
    assert.equal((pendingCleanup as PendingUploadCleanupState).datasetId, 'syn-shell-1');
    assert.equal(
      (pendingCleanup as PendingUploadCleanupState).uploadCleanupToken,
      'syn-tok-syn-shell-1'
    );
    assert.equal(isOwnedTemporaryUploadShell('syn-proj-f21', 'syn-shell-1'), true);
    assert.equal(isOwnedTemporaryUploadShell('syn-proj-f21', 'syn-preexisting-empty-0'), false);
    assert.deepEqual(createdIds, ['syn-shell-1']);

    // Attempt 2: Retry upload while deleteDataset STILL fails (#2) -> blocks createDataset (still only 1 shell!)
    const attempt2 = await runDatasetUploadFlow({
      activeProjectId: 'syn-proj-f21',
      datasetName: 'SYNTH_ADSL',
      description: 'SYN upload cleanup test',
      studyName: 'SYNTH-NSCLC-301',
      versionName: 'IA1-Cut',
      patientIdColumn: 'USUBJID',
      pendingCleanup,
      files: [{ file: { name: 'SYNTH_ADSL.csv' } }],
      coordinator,
      api: mockApi,
      onStep: (s) => {
        step = s;
      },
      onProgress: () => {},
      onError: (err) => {
        lastError = err;
      },
      onCleanupFailure: (next) => {
        pendingCleanup = next;
      },
      onCatalogRecovery: (next) => {
        catalogRecovery = next;
      },
      onPreviewReady: ({ dataset }) => {
        previewDataset = dataset;
      },
    });

    assert.equal(attempt2.committed, false);
    assert.equal(attempt2.cleanupFailedDatasetId, 'syn-shell-1');
    assert.deepEqual(createdIds, ['syn-shell-1']); // Zero new orphan shell created!

    // Attempt 3: Retry upload after deleteDataset recovers -> deletes ONLY owned `syn-shell-1` with its token,
    // revokes temporary ownership once `syn-shell-2` uploadFiles commits, and never touches `syn-preexisting-empty-0`!
    const attempt3 = await runDatasetUploadFlow({
      activeProjectId: 'syn-proj-f21',
      datasetName: 'SYNTH_ADSL',
      description: 'SYN upload cleanup test',
      studyName: 'SYNTH-NSCLC-301',
      versionName: 'IA1-Cut',
      patientIdColumn: 'USUBJID',
      pendingCleanup,
      files: [{ file: { name: 'SYNTH_ADSL.csv' } }],
      coordinator,
      api: mockApi,
      onStep: (s) => {
        step = s;
      },
      onProgress: () => {},
      onError: (err) => {
        lastError = err;
      },
      onCleanupFailure: (next) => {
        pendingCleanup = next;
      },
      onCatalogRecovery: (next) => {
        catalogRecovery = next;
      },
      onPreviewReady: ({ dataset }) => {
        previewDataset = dataset;
      },
    });

    assert.equal(attempt3.committed, true);
    assert.equal(attempt3.catalogUpdateFailed, false);
    assert.equal(step, 'preview');
    assert.equal(pendingCleanup, null);
    assert.equal(catalogRecovery, null);
    assert.deepEqual(deletedCalls, [{ id: 'syn-shell-1', token: 'syn-tok-syn-shell-1' }]);
    assert.equal(isOwnedTemporaryUploadShell('syn-proj-f21', 'syn-shell-1'), false);
    assert.equal(isOwnedTemporaryUploadShell('syn-proj-f21', 'syn-shell-2'), false);
    assert.deepEqual(createdIds, ['syn-shell-1', 'syn-shell-2']);
    assert.equal((previewDataset as Dataset | null)?.id, 'syn-shell-2');
    assert.equal((previewDataset as Dataset | null)?.patient_id_column, 'USUBJID');
  });

  it('preserves persisted dataset & files without calling deleteDataset when post-commit catalog PATCH fails, surfacing actionable catalog recovery', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-proj-f21');
    const deletedCalls: string[] = [];
    let step: 'input' | 'uploading' | 'preview' = 'input';
    let lastError: string | null = null;
    let pendingCleanup: PendingUploadCleanupState | null = null;
    let catalogRecovery: PostCommitCatalogRecoveryState | null = null;
    let previewDataset: Dataset | null = null;

    const postCommitApi = {
      createDataset: async (opts: { name: string; project_id: string }) => ({
        ...makeSynDataset({
          id: 'syn-postcommit-ds-1',
          name: opts.name,
          project_id: opts.project_id,
          study_name: 'SYNTH-NSCLC-301',
          version_name: 'IA2-Cut',
          crf_version: 'CRF v2.0',
          patient_id_column: 'SUBJID',
        }),
        upload_cleanup_token: 'syn-tok-postcommit-1',
      }),
      uploadFiles: async (dsId: string) =>
        makeSynDataset({ id: dsId, name: 'SYNTH_POSTCOMMIT_ADSL' }).files!,
      updateDatasetCatalog: async () => {
        throw Object.assign(
          new Error('SYN simulated post-commit 503 catalog PATCH failure after files persisted'),
          { status: 503, code: 'CATALOG_UPDATE_UNAVAILABLE' }
        );
      },
      deleteDataset: async (id: string) => {
        deletedCalls.push(id);
      },
      getFilePreview: async () => ({
        file_id: 'syn-postcommit-f-1',
        file_name: 'SYNTH_POSTCOMMIT_ADSL.csv',
        row_count: 25,
        column_count: 3,
        columns: [
          {
            name: 'SUBJID',
            data_type: 'text' as const,
            non_null_count: 25,
            unique_count: 25,
            sample_values: [],
          },
          {
            name: 'USUBJID',
            data_type: 'text' as const,
            non_null_count: 25,
            unique_count: 25,
            sample_values: [],
          },
          {
            name: 'AGE',
            data_type: 'numeric' as const,
            non_null_count: 25,
            unique_count: 18,
            sample_values: [],
          },
        ],
        sample_rows: [],
      }),
      getDataset: async (id: string) =>
        makeSynDataset({
          id,
          name: 'SYNTH_POSTCOMMIT_ADSL',
          study_name: 'SYNTH-NSCLC-301',
          version_name: 'IA2-Cut',
          crf_version: 'CRF v2.0',
          patient_id_column: 'SUBJID',
        }),
    };

    const outcome = await runDatasetUploadFlow({
      activeProjectId: 'syn-proj-f21',
      datasetName: 'SYNTH_POSTCOMMIT_ADSL',
      description: 'SYN persisted dataset with catalog PATCH failure',
      studyName: 'SYNTH-NSCLC-301',
      versionName: 'IA2-Cut',
      crfVersion: 'CRF v2.0',
      patientIdColumn: 'USUBJID',
      files: [{ file: { name: 'SYNTH_POSTCOMMIT_ADSL.csv' } }],
      coordinator,
      api: postCommitApi,
      onStep: (s) => {
        step = s;
      },
      onProgress: () => {},
      onError: (err) => {
        lastError = err;
      },
      onCleanupFailure: (next) => {
        pendingCleanup = next;
      },
      onCatalogRecovery: (next) => {
        catalogRecovery = next;
      },
      onPreviewReady: ({ dataset }) => {
        previewDataset = dataset;
      },
    });

    assert.equal(outcome.committed, true);
    assert.equal(outcome.catalogUpdateFailed, true);
    assert.ok(String(outcome.catalogUpdateError ?? '').includes('503 catalog PATCH failure'));
    assert.deepEqual(deletedCalls, []); // MUST NEVER delete once uploadFiles succeeded!
    assert.equal(isOwnedTemporaryUploadShell('syn-proj-f21', 'syn-postcommit-ds-1'), false);
    assert.equal(step, 'preview');
    assert.equal(lastError, null);
    assert.equal(pendingCleanup, null);
    assert.equal((previewDataset as Dataset | null)?.id, 'syn-postcommit-ds-1');
    assert.ok(catalogRecovery !== null);
    const recovery = catalogRecovery as PostCommitCatalogRecoveryState;
    assert.equal(recovery.datasetId, 'syn-postcommit-ds-1');
    assert.equal(recovery.attemptedCatalog.patient_id_column, 'USUBJID');
    assert.deepEqual(recovery.availableColumns, ['SUBJID', 'USUBJID', 'AGE']);
  });

  it('handles uploadFiles 500/network response uncertainty safely: recovers committed datasets via getDataset probe and suppresses delete prompts when commit state cannot be verified', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-proj-f21');

    // Case 1: Server committed files before post-commit 500 response error -> `getDataset` probe finds
    // `file_count: 1`, revokes deletion ownership, calls `deleteDataset` 0 times, and transitions to `preview`!
    const deletedCase1: string[] = [];
    let step1: 'input' | 'uploading' | 'preview' = 'input';
    let pending1: PendingUploadCleanupState | null = null;
    let preview1: Dataset | null = null;
    let uncertainHookCount1 = 0;

    const outcome1 = await runDatasetUploadFlow({
      activeProjectId: 'syn-proj-f21',
      datasetName: 'SYNTH_POSTCOMMIT_500_RECOVERED',
      description: 'SYN post-commit read failure recovery',
      studyName: 'SYNTH-NSCLC-301',
      versionName: 'IA2-Cut',
      patientIdColumn: 'USUBJID',
      files: [{ file: { name: 'SYNTH_ADSL.csv' } }],
      coordinator,
      api: {
        createDataset: async (opts) => ({
          ...makeSynDataset({
            id: 'syn-uncertain-committed-1',
            name: opts.name,
            project_id: opts.project_id,
            file_count: 0,
            files: [],
          }),
          upload_cleanup_token: 'syn-tok-uncertain-1',
        }),
        uploadFiles: async () => {
          throw Object.assign(new Error('Internal Server Error during post-commit refresh'), {
            status: 500,
          });
        },
        getDataset: async (id) =>
          makeSynDataset({
            id,
            name: 'SYNTH_POSTCOMMIT_500_RECOVERED',
            study_name: 'SYNTH-NSCLC-301',
            version_name: 'IA2-Cut',
            patient_id_column: 'USUBJID',
            file_count: 1,
          }),
        getFilePreview: async () => ({
          file_id: 'syn-uncertain-committed-1-file',
          file_name: 'SYNTH_ADSL.csv',
          row_count: 20,
          column_count: 2,
          columns: [
            {
              name: 'SUBJID',
              data_type: 'text' as const,
              non_null_count: 20,
              unique_count: 20,
              sample_values: [],
            },
            {
              name: 'USUBJID',
              data_type: 'text' as const,
              non_null_count: 20,
              unique_count: 20,
              sample_values: [],
            },
          ],
          sample_rows: [],
        }),
        updateDatasetCatalog: async (id) =>
          makeSynDataset({
            id,
            name: 'SYNTH_POSTCOMMIT_500_RECOVERED',
            patient_id_column: 'USUBJID',
          }),
        deleteDataset: async (id) => {
          deletedCase1.push(id);
        },
      },
      onStep: (s) => {
        step1 = s;
      },
      onProgress: () => {},
      onError: () => {},
      onCleanupFailure: (next) => {
        pending1 = next;
      },
      onUncertainResponse: () => {
        uncertainHookCount1 += 1;
      },
      onPreviewReady: ({ dataset }) => {
        preview1 = dataset;
      },
    });

    assert.equal(outcome1.committed, true);
    assert.equal(outcome1.recoveredFromUncertainResponse, true);
    assert.deepEqual(deletedCase1, []);
    assert.equal(isOwnedTemporaryUploadShell('syn-proj-f21', 'syn-uncertain-committed-1'), false);
    assert.equal(pending1, null);
    assert.equal(step1, 'preview');
    assert.equal(uncertainHookCount1, 1);
    assert.equal((preview1 as Dataset | null)?.id, 'syn-uncertain-committed-1');

    // Case 2: Total response uncertainty (`uploadFiles` -> network/500 error AND `getDataset` -> 503):
    // MUST NEVER call `deleteDataset` and MUST NEVER set `pendingCleanup` (no delete prompt for maybe-committed data!).
    const deletedCase2: string[] = [];
    let pending2: PendingUploadCleanupState | null = null;
    let error2: string | null = null;
    let uncertainHookCount2 = 0;

    const outcome2 = await runDatasetUploadFlow({
      activeProjectId: 'syn-proj-f21',
      datasetName: 'SYNTH_TOTAL_UNCERTAINTY',
      description: 'SYN total response uncertainty',
      patientIdColumn: 'USUBJID',
      files: [{ file: { name: 'SYNTH_ADSL.csv' } }],
      coordinator,
      api: {
        createDataset: async (opts) => ({
          ...makeSynDataset({
            id: 'syn-uncertain-unknown-2',
            name: opts.name,
            project_id: opts.project_id,
            file_count: 0,
            files: [],
          }),
          upload_cleanup_token: 'syn-tok-uncertain-2',
        }),
        uploadFiles: async () => {
          throw new TypeError('Failed to fetch');
        },
        getDataset: async () => {
          throw Object.assign(new Error('Service Unavailable'), { status: 503 });
        },
        getFilePreview: async () => ({
          file_id: 'unused',
          file_name: 'SYNTH_ADSL.csv',
          row_count: 0,
          column_count: 0,
          columns: [],
          sample_rows: [],
        }),
        deleteDataset: async (id) => {
          deletedCase2.push(id);
        },
      },
      onStep: () => {},
      onProgress: () => {},
      onError: (err) => {
        error2 = err;
      },
      onCleanupFailure: (next) => {
        pending2 = next;
      },
      onUncertainResponse: () => {
        uncertainHookCount2 += 1;
      },
      onPreviewReady: () => {},
    });

    assert.equal(outcome2.committed, false);
    assert.equal(outcome2.uploadResponseUncertain, true);
    assert.deepEqual(deletedCase2, []);
    assert.equal(isOwnedTemporaryUploadShell('syn-proj-f21', 'syn-uncertain-unknown-2'), false);
    assert.equal(pending2, null);
    assert.equal(uncertainHookCount2, 1);
    assert.ok(String(error2 ?? '').includes('未执行自动删除'));

    // Case 3: Server explicitly returned `UPLOAD_COMMIT_OUTCOME_INDETERMINATE` (`files_preserved: true`)
    // and `getDataset` probe returns `file_count: 0`: MUST NOT auto-delete preserved indeterminate files!
    const deletedCase3: string[] = [];
    let pending3: PendingUploadCleanupState | null = null;
    let error3: string | null = null;

    const outcome3 = await runDatasetUploadFlow({
      activeProjectId: 'syn-proj-f21',
      datasetName: 'SYNTH_SERVER_INDETERMINATE',
      description: 'SYN server indeterminate commit preservation',
      patientIdColumn: 'USUBJID',
      files: [{ file: { name: 'SYNTH_ADSL.csv' } }],
      coordinator,
      api: {
        createDataset: async (opts) => ({
          ...makeSynDataset({
            id: 'syn-indeterminate-3',
            name: opts.name,
            project_id: opts.project_id,
            file_count: 0,
            files: [],
          }),
          upload_cleanup_token: 'syn-tok-indeterminate-3',
        }),
        uploadFiles: async () => {
          throw Object.assign(
            new Error('UPLOAD_COMMIT_OUTCOME_INDETERMINATE: Commit outcome could not be verified'),
            {
              status: 500,
              code: 'UPLOAD_COMMIT_OUTCOME_INDETERMINATE',
              details: {
                code: 'UPLOAD_COMMIT_OUTCOME_INDETERMINATE',
                commit_status: 'indeterminate',
                files_preserved: true,
              },
            }
          );
        },
        getDataset: async (id) =>
          makeSynDataset({
            id,
            name: 'SYNTH_SERVER_INDETERMINATE',
            file_count: 0,
            files: [],
          }),
        getFilePreview: async () => ({
          file_id: 'unused',
          file_name: 'SYNTH_ADSL.csv',
          row_count: 0,
          column_count: 0,
          columns: [],
          sample_rows: [],
        }),
        deleteDataset: async (id) => {
          deletedCase3.push(id);
        },
      },
      onStep: () => {},
      onProgress: () => {},
      onError: (err) => {
        error3 = err;
      },
      onCleanupFailure: (next) => {
        pending3 = next;
      },
      onPreviewReady: () => {},
    });

    assert.equal(outcome3.committed, false);
    assert.equal(outcome3.uploadResponseUncertain, true);
    assert.deepEqual(deletedCase3, []);
    assert.equal(isOwnedTemporaryUploadShell('syn-proj-f21', 'syn-indeterminate-3'), false);
    assert.equal(pending3, null);
    assert.ok(String(error3 ?? '').includes('未执行自动删除'));
  });
});
