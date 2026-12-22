import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type { CellChangeItem, Dataset, LineageGraphEdge } from '../../types';
import {
  canCompareDatasetVersions,
  collectVersionFamily,
  extractStructuredDiffError,
  filterDiffCellChanges,
  formatDiffCellValue,
  resolveDefaultVersionComparisonPair,
  ScopedDatasetRequestGuard,
} from '../versionDiffStale';
import { ProjectEpochCoordinator } from '../workspaceState';

function makeDataset(overrides: Partial<Dataset> & { id: string; name: string }): Dataset {
  return {
    id: overrides.id,
    name: overrides.name,
    description: overrides.description ?? null,
    type: overrides.type ?? 'RAW',
    file_count: overrides.file_count ?? 1,
    total_size: overrides.total_size ?? 1024,
    row_count: overrides.row_count ?? 80,
    column_count: overrides.column_count ?? 7,
    parent_dataset_id: overrides.parent_dataset_id ?? null,
    crf_version: overrides.crf_version ?? null,
    source_dataset_id: overrides.source_dataset_id ?? null,
    script_id: overrides.script_id ?? null,
    patient_id_column: overrides.patient_id_column ?? 'SUBJID',
    is_stale: overrides.is_stale ?? false,
    stale_reason: overrides.stale_reason ?? null,
    is_manual: overrides.is_manual ?? false,
    project_id: overrides.project_id ?? 'syn-proj-1',
    study_name: overrides.study_name ?? 'SYN-STUDY',
    version_name: overrides.version_name ?? null,
    created_at: overrides.created_at ?? '2026-12-14T00:00:00Z',
    updated_at: overrides.updated_at ?? '2026-12-14T00:00:00Z',
  };
}

describe('PIS-F05 (ICDE#5): Version Family Resolution, Cell Diff Formatting & Epoch Guards', () => {
  it('resolves topological version chains strictly within project_id and picks sensible default pairs', () => {
    const v1 = makeDataset({
      id: 'ds-v1',
      name: 'SYNTH_ADSL_V1',
      version_name: 'v1.0',
      created_at: '2026-12-01T00:00:00Z',
    });
    const v2 = makeDataset({
      id: 'ds-v2',
      name: 'SYNTH_ADSL_V2',
      version_name: 'v2.0',
      parent_dataset_id: 'ds-v1',
      created_at: '2026-12-05T00:00:00Z',
    });
    const v3 = makeDataset({
      id: 'ds-v3',
      name: 'SYNTH_ADSL_V3',
      version_name: 'v3.0',
      parent_dataset_id: 'ds-v2',
      created_at: '2026-12-10T00:00:00Z',
    });
    const crossProj = makeDataset({
      id: 'ds-cross',
      name: 'SYNTH_OTHER_PROJ',
      parent_dataset_id: 'ds-v1',
      project_id: 'syn-proj-other',
    });
    const standalone = makeDataset({
      id: 'ds-standalone',
      name: 'SYNTH_LAB_V1',
    });

    const all = [v3, v1, v2, crossProj, standalone];
    const family = collectVersionFamily(v2, all);
    assert.deepEqual(
      family.map((d) => d.id),
      ['ds-v1', 'ds-v2', 'ds-v3']
    );

    // Focusing V2 compares parent V1 -> V2
    const pairFromV2 = resolveDefaultVersionComparisonPair(v2, all);
    assert.ok(pairFromV2);
    assert.equal(pairFromV2.baseDatasetId, 'ds-v1');
    assert.equal(pairFromV2.targetDatasetId, 'ds-v2');

    // Focusing root V1 compares V1 -> latest V3
    const pairFromV1 = resolveDefaultVersionComparisonPair(v1, all);
    assert.ok(pairFromV1);
    assert.equal(pairFromV1.baseDatasetId, 'ds-v1');
    assert.equal(pairFromV1.targetDatasetId, 'ds-v3');

    // Standalone dataset without version history returns false
    assert.equal(canCompareDatasetVersions(standalone, all), false);

    // Edge-only version_of link also enables comparison
    const edges: LineageGraphEdge[] = [
      {
        id: 'edge:ds-standalone:ds-v1:version_of',
        source_id: 'ds-standalone',
        target_id: 'ds-v1',
        relationship: 'version_of',
      },
    ];
    assert.equal(canCompareDatasetVersions(standalone, all, edges), true);
  });

  it('formats null/NaN, ±Infinity, and empty strings distinctly and filters cell changes by SUBJID, variable, and #17 Chinese label', () => {
    assert.deepEqual(formatDiffCellValue(null), { text: 'null (NaN)', isNull: true });
    assert.deepEqual(formatDiffCellValue(undefined), { text: 'null (NaN)', isNull: true });
    assert.deepEqual(formatDiffCellValue(Number.NaN), { text: 'null (NaN)', isNull: true });
    assert.deepEqual(formatDiffCellValue('+Infinity'), { text: '+Infinity', isNull: false });
    assert.deepEqual(formatDiffCellValue('-Infinity'), { text: '-Infinity', isNull: false });
    assert.deepEqual(formatDiffCellValue(Number.POSITIVE_INFINITY), {
      text: '+Infinity',
      isNull: false,
    });
    assert.deepEqual(formatDiffCellValue(Number.NEGATIVE_INFINITY), {
      text: '-Infinity',
      isNull: false,
    });
    assert.deepEqual(formatDiffCellValue(''), { text: '"" (empty)', isNull: false });
    assert.deepEqual(formatDiffCellValue(62), { text: '62', isNull: false });

    const changes: CellChangeItem[] = [
      {
        subject_id: 'SYN-SUBJ-0006',
        column: 'AGE',
        column_label: '基线年龄',
        old_value: 51,
        new_value: 53,
      },
      {
        subject_id: 'SYN-SUBJ-0014',
        column: 'ARM',
        column_label: '随机治疗组',
        old_value: 'SYN-ARM-CTRL',
        new_value: 'SYN-ARM-EXP',
      },
      {
        subject_id: 'SYN-SUBJ-0022',
        column: 'BMIBL',
        column_label: null,
        old_value: null,
        new_value: 24.1,
      },
    ];

    assert.equal(filterDiffCellChanges(changes, '基线年龄', '').length, 1);
    assert.equal(filterDiffCellChanges(changes, '0014', '').length, 1);
    assert.equal(filterDiffCellChanges(changes, 'null', '').length, 1);
    assert.equal(filterDiffCellChanges(changes, '', 'ARM').length, 1);
    assert.equal(filterDiffCellChanges(changes, '0006', 'ARM').length, 0);
  });

  it('extracts structured HTTP 422 defensive error fields cleanly', () => {
    const diag = extractStructuredDiffError({
      status: 422,
      code: 'DUPLICATE_PRIMARY_KEY_VALUES',
      message: 'DUPLICATE_PRIMARY_KEY_VALUES: Primary key SUBJID is not unique',
      details: {
        key_column: 'SUBJID',
        duplicate_key_count: 3,
        max_occurrences: 4,
        candidate_extra_columns: ['VISIT', 'AESEQ'],
      },
    });
    assert.equal(diag.status, 422);
    assert.equal(diag.code, 'DUPLICATE_PRIMARY_KEY_VALUES');
    assert.equal(diag.duplicateKeyCount, 3);
    assert.equal(diag.maxOccurrences, 4);
    assert.deepEqual(diag.candidateExtraColumns, ['VISIT', 'AESEQ']);
    assert.equal(diag.isUpstreamStale, false);

    const missingComposite = extractStructuredDiffError({
      status: 422,
      code: 'MISSING_PRIMARY_KEY_COLUMN',
      message: 'SYN composite key columns missing',
      details: {
        missing_old_columns: ['VISIT'],
        missing_new_columns: ['AESEQ'],
        available_shared_columns: ['SUBJID', 'VALUE'],
      },
    });
    assert.deepEqual(missingComposite.missingOldColumns, ['VISIT']);
    assert.deepEqual(missingComposite.missingNewColumns, ['AESEQ']);
    assert.deepEqual(missingComposite.availableSharedColumns, ['SUBJID', 'VALUE']);

    const staleDiag = extractStructuredDiffError({
      status: 422,
      code: 'UPSTREAM_DATASET_STALE',
      message: 'Immediate upstream SYNTH_FAS is stale',
      details: {
        upstream_dataset_id: 'ds-fas',
        upstream_dataset_name: 'SYNTH_FAS',
      },
    });
    assert.equal(staleDiag.isUpstreamStale, true);
    assert.equal(staleDiag.upstreamDatasetName, 'SYNTH_FAS');
  });

  it('aborts and drops stale diff / re-derive responses when switching projects mid-flight', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-proj-a');
    const guard = new ScopedDatasetRequestGuard('reDeriveDataset');

    let capturedSignal: AbortSignal | undefined;
    let resolveSlow!: (value: string) => void;
    const committed: string[] = [];

    const runPromise = guard.run({
      coordinator,
      projectId: 'syn-proj-a',
      datasetId: 'ds-fas-a',
      task: (signal) => {
        capturedSignal = signal;
        return new Promise<string>((resolve) => {
          resolveSlow = resolve;
        });
      },
      onSuccess: (val) => committed.push(val),
    });

    // Switch active project before request settles
    coordinator.advanceEpoch('syn-proj-b');
    assert.equal(capturedSignal?.aborted, true);

    resolveSlow('STALE_PROJ_A_RESULT');
    const result = await runPromise;
    assert.equal(result, null);
    assert.deepEqual(committed, []);
  });
});
