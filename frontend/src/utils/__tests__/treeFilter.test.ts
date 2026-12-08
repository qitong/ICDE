import assert from 'node:assert/strict';
import { performance } from 'node:perf_hooks';
import { describe, it } from 'node:test';

import type { Dataset, DatasetFile, Script } from '../../types';
import {
  filterProjectAssetTree,
  filterTreeNodes,
  type FilterableTreeNode,
} from '../treeFilter';
import { appReducer, createInitialAppState } from '../workspaceState';

function makeSynFile(id: string, originalName: string): DatasetFile {
  return {
    id,
    file_name: `${id}.csv`,
    original_name: originalName,
    file_type: 'csv',
    file_size: 2048,
    row_count: 30,
    column_count: 8,
    parse_status: 'parsed',
    parse_error: null,
    created_at: '2026-12-08T00:00:00Z',
  };
}

function makeSynDataset(overrides: Partial<Dataset> & { id: string; name: string }): Dataset {
  return {
    id: overrides.id,
    name: overrides.name,
    description: overrides.description ?? null,
    type: overrides.type ?? 'RAW',
    file_count: overrides.files?.length ?? 1,
    total_size: 2048,
    row_count: 30,
    column_count: 8,
    files: overrides.files ?? [makeSynFile(`${overrides.id}-f1`, `${overrides.name}.csv`)],
    parent_dataset_id: overrides.parent_dataset_id ?? null,
    crf_version: overrides.crf_version ?? 'v1.0',
    source_dataset_id: overrides.source_dataset_id ?? null,
    script_id: overrides.script_id ?? null,
    patient_id_column: 'SUBJID',
    is_stale: false,
    stale_reason: null,
    is_manual: false,
    project_id: overrides.project_id === undefined ? 'syn-proj-nsclc' : overrides.project_id,
    study_name: 'SYN-NSCLC-01',
    version_name: overrides.version_name ?? 'v1.0',
    created_at: overrides.created_at ?? '2026-12-08T00:00:00Z',
    updated_at: overrides.updated_at ?? '2026-12-08T00:00:00Z',
  };
}

function makeSynScript(overrides: Partial<Script> & { id: string; name: string }): Script {
  return {
    id: overrides.id,
    project_id: overrides.project_id === undefined ? 'syn-proj-nsclc' : overrides.project_id,
    name: overrides.name,
    display_name: overrides.display_name ?? overrides.name,
    description: 'Synthetic filter script',
    code: 'def transform(df): return df',
    keywords: ['SYN'],
    language: overrides.language ?? 'python',
    input_requirements: null,
    output_description: null,
    parameters_schema: null,
    returns_schema: null,
    functions: null,
    use_cases: null,
    example_calls: null,
    created_by: 'user',
    created_from_prompt: null,
    usage_count: 0,
    last_used_at: null,
    version: 1,
    parent_script_id: null,
    created_at: '2026-12-08T00:00:00Z',
    updated_at: '2026-12-08T00:00:00Z',
  };
}

describe('treeFilter (F03-3): Real-time sidebar keyword pruning, ancestor expansion & < 16ms benchmark', () => {
  it('matches case-insensitively across dataset names, original filenames, historical versions, derived datasets, and scripts', () => {
    const adslV1 = makeSynDataset({
      id: 'syn-ds-v1',
      name: 'SYN_ADSL_LUNG_V1',
      version_name: 'v1.0-interim',
      files: [makeSynFile('f-v1', 'SYN_ADSL_INTERIM_SNAPSHOT.csv')],
      created_at: '2026-12-01T00:00:00Z',
    });
    const adslV2 = makeSynDataset({
      id: 'syn-ds-v2',
      name: 'SYN_ADSL_LUNG',
      version_name: 'v2.0-lock',
      parent_dataset_id: 'syn-ds-v1',
      files: [makeSynFile('f-v2', 'SYN_ADSL_LUNG.csv')],
      created_at: '2026-12-08T00:00:00Z',
    });
    const derivedFas = makeSynDataset({
      id: 'syn-ds-fas',
      name: 'SYN_ADSL_LUNG_FAS_COHORT',
      type: 'DERIVED',
      source_dataset_id: 'syn-ds-v2',
      files: [makeSynFile('f-fas', 'SYN_LUNG_FAS_DEEP.csv')],
    });
    const unrelatedAe = makeSynDataset({
      id: 'syn-ds-ae',
      name: 'SYN_ADAE_TOXICITY',
      files: [makeSynFile('f-ae', 'SYN_ADAE.csv')],
    });

    const scripts: Script[] = [
      makeSynScript({ id: 'sc-1', name: 'syn_lung_fas', display_name: 'NSCLC FAS Filter' }),
      makeSynScript({ id: 'sc-2', name: 'syn_ae_grade3', display_name: 'Grade 3 AE Filter' }),
    ];

    const baseExpanded = new Set<string>(['folder-datasets']);

    // 1. Deep derived filename match auto-expands ancestor chain and prunes unrelated SYN_ADAE_TOXICITY & scripts
    const deepRes = filterProjectAssetTree(
      [adslV1, adslV2, derivedFas, unrelatedAe],
      scripts,
      'fas_deep.csv',
      baseExpanded
    );
    assert.equal(deepRes.isSearching, true);
    assert.equal(deepRes.sourceEntries.length, 1);
    assert.equal(deepRes.sourceEntries[0].dataset.id, 'syn-ds-v2');
    assert.equal(deepRes.sourceEntries[0].derivedDatasets.length, 1);
    assert.equal(deepRes.sourceEntries[0].derivedDatasets[0].dataset.id, 'syn-ds-fas');
    assert.equal(deepRes.visibleScripts.length, 0);
    assert.ok(deepRes.effectiveExpandedFolders.has('folder-datasets'));
    assert.ok(deepRes.effectiveExpandedFolders.has('source-dataset-syn-ds-v2'));
    assert.ok(deepRes.effectiveExpandedFolders.has('derived-folder-syn-ds-v2'));
    assert.ok(deepRes.effectiveExpandedFolders.has('derived-dataset-syn-ds-fas'));

    // 2. Historical version label match auto-expands history folder
    const histRes = filterProjectAssetTree(
      [adslV1, adslV2, derivedFas, unrelatedAe],
      scripts,
      'V1.0-INTERIM',
      baseExpanded
    );
    assert.equal(histRes.sourceEntries.length, 1);
    assert.equal(histRes.sourceEntries[0].historicalVersions.length, 1);
    assert.equal(histRes.sourceEntries[0].historicalVersions[0].dataset.id, 'syn-ds-v1');
    assert.ok(histRes.effectiveExpandedFolders.has('history-folder-syn-ds-v2'));

    // 3. Script filename match (`syn_lung_fas.py`) prunes datasets and expands scripts folder
    const scriptRes = filterProjectAssetTree(
      [adslV1, adslV2, derivedFas, unrelatedAe],
      scripts,
      'SYN_LUNG_FAS.PY',
      baseExpanded
    );
    assert.equal(scriptRes.sourceEntries.length, 0);
    assert.equal(scriptRes.visibleScripts.length, 1);
    assert.equal(scriptRes.visibleScripts[0].id, 'sc-1');
    assert.ok(scriptRes.effectiveExpandedFolders.has('folder-scripts'));
    assert.ok(!scriptRes.effectiveExpandedFolders.has('folder-datasets'));
  });

  it('restores exact pre-search expanded folder state when search query is cleared', () => {
    let state = createInitialAppState();
    // User customizes expanded folders prior to searching
    state = appReducer(state, {
      type: 'SET_EXPANDED_FOLDERS',
      payload: new Set(['folder-datasets', 'source-dataset-syn-custom-1']),
    });

    // Entering a query snapshots preSearchExpandedFolders
    state = appReducer(state, { type: 'SET_SIDEBAR_SEARCH_QUERY', payload: 'syn_lung' });
    assert.equal(state.sidebarSearchQuery, 'syn_lung');
    assert.deepEqual(
      Array.from(state.preSearchExpandedFolders ?? []).sort(),
      ['folder-datasets', 'source-dataset-syn-custom-1']
    );

    // Updating query mid-search preserves original pre-search snapshot
    state = appReducer(state, { type: 'SET_SIDEBAR_SEARCH_QUERY', payload: 'syn_lung_fas' });
    assert.deepEqual(
      Array.from(state.preSearchExpandedFolders ?? []).sort(),
      ['folder-datasets', 'source-dataset-syn-custom-1']
    );

    // Clearing search restores exact pre-search expanded folder state
    state = appReducer(state, { type: 'SET_SIDEBAR_SEARCH_QUERY', payload: '' });
    assert.equal(state.sidebarSearchQuery, '');
    assert.equal(state.preSearchExpandedFolders, null);
    assert.deepEqual(
      Array.from(state.expandedFolders).sort(),
      ['folder-datasets', 'source-dataset-syn-custom-1']
    );
  });

  it('filters a 1,000-node synthetic clinical asset tree in < 16ms per filter pass', () => {
    // Construct a 1,000-node synthetic asset tree:
    // 150 current RAW datasets (150) + 150 RAW files (150) +
    // 150 historical versions (150) + 150 version files (150) +
    // 150 derived datasets (150) + 150 derived files (150) +
    // 100 scripts (100) = 1,000 total asset/file nodes!
    const synDatasets: Dataset[] = [];
    const synScripts: Script[] = [];

    for (let i = 0; i < 150; i++) {
      const v1Id = `syn-bench-v1-${i}`;
      const v2Id = `syn-bench-v2-${i}`;
      const derId = `syn-bench-der-${i}`;

      synDatasets.push(
        makeSynDataset({
          id: v1Id,
          name: `SYN_STUDY_${i}_ADSL_V1`,
          version_name: 'v1.0',
          files: [makeSynFile(`f-v1-${i}`, `SYN_STUDY_${i}_V1.csv`)],
        }),
        makeSynDataset({
          id: v2Id,
          name: `SYN_STUDY_${i}_ADSL`,
          version_name: 'v2.0',
          parent_dataset_id: v1Id,
          files: [makeSynFile(`f-v2-${i}`, `SYN_STUDY_${i}_V2.csv`)],
        }),
        makeSynDataset({
          id: derId,
          name: i === 142 ? 'SYN_TARGET_BIOMARKER_SUBGROUP_142' : `SYN_STUDY_${i}_DERIVED_FAS`,
          type: 'DERIVED',
          source_dataset_id: v2Id,
          files: [makeSynFile(`f-der-${i}`, `SYN_STUDY_${i}_FAS.csv`)],
        })
      );
    }

    for (let s = 0; s < 100; s++) {
      synScripts.push(
        makeSynScript({
          id: `syn-bench-sc-${s}`,
          name: s === 88 ? 'syn_target_biomarker_filter_88' : `syn_transform_script_${s}`,
        })
      );
    }

    const totalAssetAndFileNodes =
      synDatasets.length +
      synDatasets.reduce((acc, ds) => acc + (ds.files?.length ?? 0), 0) +
      synScripts.length;
    assert.equal(totalAssetAndFileNodes, 1000);

    // Also build a 1,000-node generic FilterableTreeNode hierarchy to benchmark generic filterTreeNodes
    const genericTree: FilterableTreeNode[] = [
      {
        id: 'cat-ds',
        label: 'datasets',
        kind: 'category',
        folderId: 'folder-datasets',
        children: Array.from({ length: 180 }, (_, idx) => ({
          id: `g-ds-${idx}`,
          label: `SYN_GENERIC_DS_${idx}`,
          kind: 'source_dataset',
          folderId: `source-${idx}`,
          children: [
            { id: `g-f1-${idx}`, label: `SYN_RAW_${idx}.csv`, kind: 'file' },
            {
              id: `g-der-folder-${idx}`,
              label: 'derived',
              kind: 'derived_folder',
              folderId: `der-folder-${idx}`,
              children: [
                {
                  id: `g-der-${idx}`,
                  label: idx === 177 ? 'SYN_NEEDLE_COHORT_177' : `SYN_DER_${idx}`,
                  kind: 'derived_dataset',
                  folderId: `der-${idx}`,
                  children: [{ id: `g-df-${idx}`, label: `SYN_DER_${idx}.csv`, kind: 'file' }],
                },
              ],
            },
          ],
        })),
      },
      {
        id: 'cat-sc',
        label: 'scripts',
        kind: 'category',
        folderId: 'folder-scripts',
        children: Array.from({ length: 98 }, (_, idx) => ({
          id: `g-sc-${idx}`,
          label: `syn_generic_script_${idx}.py`,
          kind: 'script',
        })),
      },
    ];

    const baseExpanded = new Set<string>(['folder-datasets', 'folder-scripts']);

    // Warm-up JIT once
    filterProjectAssetTree(synDatasets, synScripts, 'biomarker', baseExpanded);
    filterTreeNodes(genericTree, 'needle_cohort_177');

    const iterations = 25;
    const t0 = performance.now();
    let lastProjectRes = filterProjectAssetTree(synDatasets, synScripts, 'biomarker', baseExpanded);
    for (let iter = 1; iter < iterations; iter++) {
      lastProjectRes = filterProjectAssetTree(synDatasets, synScripts, 'biomarker', baseExpanded);
    }
    const avgProjectFilterMs = (performance.now() - t0) / iterations;

    const t1 = performance.now();
    let lastGenericRes = filterTreeNodes(genericTree, 'needle_cohort_177');
    for (let iter = 1; iter < iterations; iter++) {
      lastGenericRes = filterTreeNodes(genericTree, 'needle_cohort_177');
    }
    const avgGenericFilterMs = (performance.now() - t1) / iterations;

    console.log(
      `[SYN-BENCHMARK] 1,000-node filterProjectAssetTree avg=${avgProjectFilterMs.toFixed(
        3
      )}ms | generic filterTreeNodes avg=${avgGenericFilterMs.toFixed(3)}ms (budget < 16ms)`
    );

    assert.equal(lastProjectRes.sourceEntries.length, 1);
    assert.equal(lastProjectRes.visibleScripts.length, 1);
    assert.equal(lastGenericRes.matchCount, 1);
    assert.ok(
      avgProjectFilterMs < 16,
      `Expected 1,000-node filterProjectAssetTree < 16ms, got ${avgProjectFilterMs.toFixed(3)}ms`
    );
    assert.ok(
      avgGenericFilterMs < 16,
      `Expected 1,000-node filterTreeNodes < 16ms, got ${avgGenericFilterMs.toFixed(3)}ms`
    );
  });
});
