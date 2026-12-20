import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type { Dataset, DatasetFile, ProjectTree } from '../../types';
import {
  INVENTORY_CATEGORY_ORDER,
  LockInventoryRequestGuard,
  classifyDatasetInventoryDisposition,
  compareLockInventory,
  extractLockInventoryRecords,
  extractLockVersionInventory,
  filterInventoryRows,
  listCategorizedLockVersions,
  listCategorizedStudies,
  resolveInventoryFileName,
} from '../lockInventoryCompare';

const PROJECT_A = 'syn-project-a';
const PROJECT_B = 'syn-project-b';

function file(overrides: Partial<DatasetFile> & { id: string; original_name: string }): DatasetFile {
  return {
    id: overrides.id,
    file_name: overrides.file_name ?? overrides.original_name,
    original_name: overrides.original_name,
    file_type: overrides.file_type ?? 'csv',
    file_size: overrides.file_size ?? 128,
    row_count: overrides.row_count ?? 10,
    column_count: overrides.column_count ?? 4,
    parse_status: 'parsed',
    parse_error: null,
    created_at: overrides.created_at ?? '2026-12-01T00:00:00Z',
  };
}

function dataset(overrides: Partial<Dataset> & { id: string; name: string }): Dataset {
  return {
    id: overrides.id,
    name: overrides.name,
    description: overrides.description ?? 'SYN inventory dataset',
    type: overrides.type ?? 'RAW',
    file_count: overrides.file_count ?? (overrides.files ? overrides.files.length : 1),
    total_size: overrides.total_size ?? 128,
    row_count: overrides.row_count ?? 10,
    column_count: overrides.column_count ?? 4,
    files: overrides.files ?? [file({ id: `${overrides.id}-file`, original_name: `${overrides.name}.csv` })],
    parent_dataset_id: null,
    crf_version: overrides.crf_version ?? 'CRF-SYN-1',
    source_dataset_id: null,
    script_id: null,
    patient_id_column: 'SUBJID',
    is_stale: false,
    stale_reason: null,
    is_manual: false,
    project_id: overrides.project_id === undefined ? PROJECT_A : overrides.project_id,
    study_name: overrides.study_name === undefined ? 'SYN-A' : overrides.study_name,
    version_name: overrides.version_name === undefined ? 'IA1' : overrides.version_name,
    created_at: overrides.created_at ?? '2026-12-01T00:00:00Z',
    updated_at: overrides.updated_at ?? '2026-12-01T00:00:00Z',
  };
}

function names(category: string, rows: { category: string; fileName: string }[]): string[] {
  return rows.filter((row) => row.category === category).map((row) => row.fileName);
}

describe('SYN lock-version inventory comparison', () => {
  it('SYN-INVENTORY-01 pairs exact filenames and swaps baseline-only with target-only', () => {
    const datasets = [
      dataset({
        id: 'ia1-adsl',
        name: 'ADSL_IA1',
        version_name: 'IA1',
        files: [file({ id: 'f-adsl-ia1', original_name: 'ADSL.xpt', file_type: 'xpt' })],
      }),
      dataset({
        id: 'ia1-old',
        name: 'OLD_IA1',
        version_name: 'IA1',
        files: [file({ id: 'f-old', original_name: 'OLD.csv', file_type: 'csv' })],
      }),
      dataset({
        id: 'final-adsl',
        name: 'ADSL_FINAL',
        version_name: 'FINAL',
        created_at: '2026-12-02T00:00:00Z',
        files: [file({ id: 'f-adsl-final', original_name: 'ADSL.xpt', file_type: 'xpt' })],
      }),
      dataset({
        id: 'final-new',
        name: 'NEW_FINAL',
        version_name: 'FINAL',
        files: [file({ id: 'f-new', original_name: 'NEW.parquet', file_type: 'parquet' })],
      }),
    ];

    const forward = compareLockInventory({
      datasets,
      projectId: PROJECT_A,
      studyName: 'SYN-A',
      baselineVersion: 'IA1',
      targetVersion: 'FINAL',
    });
    assert.equal(forward.status, 'ok');
    assert.equal(forward.counts.both, 1);
    assert.equal(forward.counts.baseline_only, 1);
    assert.equal(forward.counts.target_only, 1);
    assert.equal(forward.counts.needs_review, 0);
    assert.deepEqual(names('both', forward.rows), ['ADSL.xpt']);
    assert.deepEqual(names('baseline_only', forward.rows), ['OLD.csv']);
    assert.deepEqual(names('target_only', forward.rows), ['NEW.parquet']);
    const both = forward.rows.find((row) => row.fileName === 'ADSL.xpt');
    assert.equal(both?.baselineRecord?.datasetId, 'ia1-adsl');
    assert.equal(both?.targetRecord?.datasetId, 'final-adsl');
    assert.equal(both?.baselineRecord?.fileId, 'f-adsl-ia1');
    assert.equal(both?.targetRecord?.fileId, 'f-adsl-final');

    const swapped = compareLockInventory({
      datasets,
      projectId: PROJECT_A,
      studyName: 'SYN-A',
      baselineVersion: 'FINAL',
      targetVersion: 'IA1',
    });
    assert.deepEqual(names('baseline_only', swapped.rows), ['NEW.parquet']);
    assert.deepEqual(names('target_only', swapped.rows), ['OLD.csv']);
    assert.equal(swapped.rows.find((row) => row.fileName === 'ADSL.xpt')?.baselineRecord?.datasetId, 'final-adsl');
    assert.equal(swapped.rows.find((row) => row.fileName === 'ADSL.xpt')?.targetRecord?.datasetId, 'ia1-adsl');
  });

  it('SYN-INVENTORY-02 keeps duplicate filenames in needs_review and treats case as distinct', () => {
    const datasets = [
      dataset({
        id: 'adae-1',
        name: 'ADAE_ONE',
        created_at: '2026-12-03T00:00:00Z',
        files: [file({ id: 'adae-file-1', original_name: 'ADAE.xpt', file_type: 'xpt' })],
      }),
      dataset({
        id: 'adae-2',
        name: 'ADAE_TWO',
        created_at: '2026-12-04T00:00:00Z',
        files: [file({ id: 'adae-file-2', original_name: 'ADAE.xpt', file_type: 'xpt' })],
      }),
      dataset({
        id: 'adae-final',
        name: 'ADAE_FINAL',
        version_name: 'FINAL',
        files: [file({ id: 'adae-file-final', original_name: 'ADAE.xpt', file_type: 'xpt' })],
      }),
      dataset({
        id: 'advs-base',
        name: 'ADVS_BASE',
        files: [file({ id: 'advs-upper', original_name: 'ADVS.csv', file_type: 'csv' })],
      }),
      dataset({
        id: 'advs-target',
        name: 'ADVS_TARGET',
        version_name: 'FINAL',
        files: [file({ id: 'advs-lower', original_name: 'advs.csv', file_type: 'csv' })],
      }),
    ];

    const comparison = compareLockInventory({
      datasets,
      projectId: PROJECT_A,
      studyName: 'SYN-A',
      baselineVersion: 'IA1',
      targetVersion: 'FINAL',
    });
    const review = comparison.rows.filter((row) => row.category === 'needs_review');
    assert.equal(review.length, 3);
    assert.equal(comparison.counts.both, 0);
    assert.deepEqual(
      review.map((row) => row.reviewRecord?.datasetId),
      ['adae-1', 'adae-2', 'adae-final']
    );
    assert.deepEqual(
      review.map((row) => row.reviewRecord?.side),
      ['baseline', 'baseline', 'target']
    );
    assert.deepEqual(names('baseline_only', comparison.rows), ['ADVS.csv']);
    assert.deepEqual(names('target_only', comparison.rows), ['advs.csv']);

    const blocked = compareLockInventory({
      datasets,
      projectId: PROJECT_A,
      studyName: 'SYN-A',
      baselineVersion: 'IA1',
      targetVersion: 'IA1',
    });
    assert.equal(blocked.status, 'same_version');
    assert.equal(blocked.rows.length, 0);
    assert.match(blocked.message ?? '', /相同/);
  });

  it('SYN-INVENTORY-03 excludes other projects, unassigned rows, and uncategorized studies', () => {
    const datasets = [
      dataset({
        id: 'keep',
        name: 'KEEP',
        files: [file({ id: 'keep-file', original_name: 'ADSL.xpt', file_type: 'xpt' })],
      }),
      dataset({
        id: 'other-project',
        name: 'OTHER',
        project_id: PROJECT_B,
        files: [file({ id: 'other-file', original_name: 'ADSL.xpt', file_type: 'xpt' }), file({ id: 'extra-b', original_name: 'EXTRA.csv' })],
      }),
      dataset({
        id: 'unassigned',
        name: 'UNASSIGNED',
        project_id: null,
        study_name: 'SYN-A',
        version_name: 'IA1',
        files: [file({ id: 'unassigned-file', original_name: 'EXTRA.csv' })],
      }),
      dataset({
        id: 'legacy-study',
        name: 'LEGACY_STUDY',
        study_name: '  ',
        version_name: null,
        files: [file({ id: 'legacy-study-file', original_name: 'ADSL.xpt', file_type: 'xpt' })],
      }),
      dataset({
        id: 'legacy-version',
        name: 'LEGACY_VERSION',
        study_name: 'SYN-A',
        version_name: '   ',
        files: [file({ id: 'legacy-version-file', original_name: 'EXTRA.csv' })],
      }),
      dataset({
        id: 'final-new',
        name: 'NEW',
        version_name: 'FINAL',
        files: [file({ id: 'new-file', original_name: 'NEW.parquet', file_type: 'parquet' })],
      }),
    ];

    const comparison = compareLockInventory({
      datasets,
      projectId: PROJECT_A,
      studyName: ' SYN-A ',
      baselineVersion: 'IA1',
      targetVersion: 'FINAL',
    });
    assert.deepEqual(
      comparison.rows.map((row) => `${row.category}:${row.fileName}`),
      ['baseline_only:ADSL.xpt', 'target_only:NEW.parquet']
    );
    assert.equal(comparison.counts.both, 0);
    assert.deepEqual(names('baseline_only', comparison.rows), ['ADSL.xpt']);
    assert.deepEqual(names('target_only', comparison.rows), ['NEW.parquet']);
    assert.equal(comparison.exclusion.uncategorizedCount, 2);
    assert.equal(comparison.exclusion.otherProjectCount, 1);
    assert.equal(comparison.exclusion.unassignedCount, 1);
    assert.equal(classifyDatasetInventoryDisposition(datasets[2], PROJECT_A), 'unassigned');
    assert.equal(
      extractLockInventoryRecords({
        datasets,
        projectId: PROJECT_A,
        studyName: 'SYN-A',
        versionName: 'IA1',
        side: 'baseline',
      }).some((record) => record.fileName === 'EXTRA.csv'),
      false
    );
  });

  it('emits a dataset-level record for a categorized dataset with zero files and keeps an empty lock version selectable', () => {
    const empty = dataset({
      id: 'shell',
      name: 'SYN_SHELL',
      version_name: 'IA1',
      files: [],
      file_count: 0,
      row_count: null,
      column_count: null,
    });
    const tree: ProjectTree = {
      project_id: PROJECT_A,
      project_name: 'SYN-A-PROJECT',
      studies: [
        {
          name: 'SYN-A',
          versions: [
            { name: 'IA1', datasets: [] },
            { name: 'SCR', datasets: [] },
            { name: 'Default', datasets: [] },
          ],
        },
        {
          name: 'Uncategorized',
          versions: [{ name: 'Default', datasets: [] }],
        },
      ],
    };
    const versions = listCategorizedLockVersions({
      datasets: [empty],
      projectTree: tree,
      projectId: PROJECT_A,
      studyName: 'SYN-A',
    });
    assert.deepEqual(versions, ['IA1', 'SCR']);

    const comparison = compareLockInventory({
      datasets: [empty],
      projectId: PROJECT_A,
      studyName: 'SYN-A',
      baselineVersion: 'IA1',
      targetVersion: 'SCR',
    });
    assert.equal(comparison.baselineEmpty, false);
    assert.equal(comparison.targetEmpty, true);
    assert.equal(comparison.baselineTotal, 1);
    assert.equal(comparison.rows[0]?.fileName, 'SYN_SHELL');
    assert.equal(comparison.rows[0]?.baselineRecord?.fileId, null);
    assert.equal(comparison.rows[0]?.category, 'baseline_only');
  });

  it('falls back to file_name only when original_name is empty and sorts by category, filename, side, and ids', () => {
    assert.equal(
      resolveInventoryFileName({ original_name: '', file_name: 'FROM_STORAGE.csv' }),
      'FROM_STORAGE.csv'
    );
    assert.equal(
      resolveInventoryFileName({ original_name: 'Kept.csv', file_name: 'stored.csv' }),
      'Kept.csv'
    );

    const datasets = [
      dataset({
        id: 'b-target',
        name: 'B',
        version_name: 'FINAL',
        created_at: '2026-12-08T00:00:00Z',
        files: [file({ id: 'file-b', original_name: 'B.csv' })],
      }),
      dataset({
        id: 'a-target',
        name: 'A',
        version_name: 'FINAL',
        created_at: '2026-12-07T00:00:00Z',
        files: [file({ id: 'file-a', original_name: '', file_name: 'A.csv', file_type: 'csv' })],
      }),
      dataset({
        id: 'dup-late',
        name: 'Zed',
        created_at: '2026-12-06T00:00:00Z',
        files: [file({ id: 'dup-2', original_name: 'DUP.csv' })],
      }),
      dataset({
        id: 'dup-early',
        name: 'Amy',
        created_at: '2026-12-05T00:00:00Z',
        files: [file({ id: 'dup-1', original_name: 'DUP.csv' })],
      }),
    ];
    const comparison = compareLockInventory({
      datasets,
      projectId: PROJECT_A,
      studyName: 'SYN-A',
      baselineVersion: 'IA1',
      targetVersion: 'FINAL',
    });
    assert.deepEqual(
      comparison.rows.map((row) => `${row.category}:${row.fileName}:${row.reviewRecord?.datasetId ?? row.targetRecord?.datasetId}`),
      [
        'needs_review:DUP.csv:dup-early',
        'needs_review:DUP.csv:dup-late',
        'target_only:A.csv:a-target',
        'target_only:B.csv:b-target',
      ]
    );
    assert.deepEqual(INVENTORY_CATEGORY_ORDER.slice(0, 2), ['needs_review', 'both']);
    assert.equal(filterInventoryRows(comparison.rows, 'target_only').length, 2);
    assert.equal(filterInventoryRows(comparison.rows, 'all').length, comparison.rows.length);
  });

  it('rejects literal Default lock versions and Uncategorized studies, including surrounding whitespace', () => {
    const datasets = [
      dataset({
        id: 'literal-default',
        name: 'LITERAL_DEFAULT',
        version_name: ' Default ',
        files: [file({ id: 'literal-default-file', original_name: 'LITERAL_DEFAULT.csv' })],
      }),
      dataset({
        id: 'literal-study',
        name: 'LITERAL_STUDY',
        study_name: 'Uncategorized',
        version_name: 'IA1',
        files: [file({ id: 'literal-study-file', original_name: 'LITERAL_STUDY.csv' })],
      }),
      dataset({
        id: 'padded-study',
        name: 'PADDED_STUDY',
        study_name: ' Uncategorized ',
        version_name: ' FINAL ',
        files: [file({ id: 'padded-study-file', original_name: 'PADDED_STUDY.csv' })],
      }),
      dataset({
        id: 'keep-ia1',
        name: 'KEEP_IA1',
        version_name: 'IA1',
        files: [file({ id: 'keep-file', original_name: 'ADSL.xpt', file_type: 'xpt' })],
      }),
    ];
    const tree: ProjectTree = {
      project_id: PROJECT_A,
      project_name: 'SYN-A-PROJECT',
      studies: [
        {
          name: ' Uncategorized ',
          versions: [{ name: ' Default ', datasets: [] }],
        },
        {
          name: 'SYN-A',
          versions: [
            { name: ' Default ', datasets: [] },
            { name: 'IA1', datasets: [] },
          ],
        },
      ],
    };

    assert.equal(classifyDatasetInventoryDisposition(datasets[0], PROJECT_A), 'uncategorized');
    assert.equal(classifyDatasetInventoryDisposition(datasets[1], PROJECT_A), 'uncategorized');
    assert.equal(classifyDatasetInventoryDisposition(datasets[2], PROJECT_A), 'uncategorized');
    assert.deepEqual(listCategorizedStudies({ datasets, projectTree: tree, projectId: PROJECT_A }), ['SYN-A']);
    assert.deepEqual(
      listCategorizedLockVersions({
        datasets,
        projectTree: tree,
        projectId: PROJECT_A,
        studyName: 'SYN-A',
      }),
      ['IA1']
    );
    assert.deepEqual(
      extractLockVersionInventory({
        datasets,
        projectId: PROJECT_A,
        studyName: 'SYN-A',
        versionName: ' Default ',
        side: 'baseline',
      }),
      []
    );
    assert.deepEqual(
      extractLockVersionInventory({
        datasets,
        projectId: PROJECT_A,
        studyName: ' Uncategorized ',
        versionName: 'IA1',
        side: 'baseline',
      }),
      []
    );

    const rejected = compareLockInventory({
      datasets,
      projectId: PROJECT_A,
      studyName: 'SYN-A',
      baselineVersion: 'Default',
      targetVersion: 'IA1',
    });
    assert.equal(rejected.status, 'missing_selection');
    assert.equal(rejected.rows.length, 0);
    assert.equal(rejected.exclusion.uncategorizedCount, 3);

    const rejectedStudy = compareLockInventory({
      datasets,
      projectId: PROJECT_A,
      studyName: ' Uncategorized ',
      baselineVersion: 'IA1',
      targetVersion: 'FINAL',
    });
    assert.equal(rejectedStudy.rows.length, 0);
    assert.equal(
      extractLockInventoryRecords({
        datasets,
        projectId: PROJECT_A,
        studyName: 'SYN-A',
        versionName: 'IA1',
        side: 'baseline',
      }).some((record) => record.fileName === 'LITERAL_DEFAULT.csv'),
      false
    );
  });

  it('drops a stale request when the scoped ticket or abort signal moves on', () => {
    const guard = new LockInventoryRequestGuard();
    const first = guard.begin({
      projectId: PROJECT_A,
      studyName: 'SYN-A',
      baselineVersion: 'IA1',
      targetVersion: 'FINAL',
    });
    const second = guard.begin({
      projectId: PROJECT_A,
      studyName: 'SYN-A',
      baselineVersion: 'IA1',
      targetVersion: 'SCR',
    });
    assert.equal(first.isCurrent(), false);
    assert.equal(first.signal.aborted, true);
    assert.equal(second.isCurrent(), true);
    assert.equal(second.signal.aborted, false);
    guard.invalidate();
    assert.equal(second.isCurrent(), false);
    assert.equal(second.signal.aborted, true);

    let applied = 'none';
    const late = guard.begin({
      projectId: PROJECT_A,
      studyName: 'SYN-A',
      baselineVersion: 'FINAL',
      targetVersion: 'IA1',
    });
    guard.begin({
      projectId: PROJECT_B,
      studyName: 'SYN-A',
      baselineVersion: 'FINAL',
      targetVersion: 'IA1',
    });
    if (late.isCurrent()) applied = 'stale';
    assert.equal(applied, 'none');
  });
});
