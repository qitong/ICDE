// @vitest-environment jsdom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { DatasetMetaPanel } from '../src/components/lineage/DatasetMetaPanel';
import { LineageGraph } from '../src/components/lineage/LineageGraph';
import { CompareVersionsModal } from '../src/components/modals/CompareVersionsModal';
import { FileTree } from '../src/components/sidebar/FileTree';
import { AppProvider } from '../src/contexts/AppContext';
import { api, ApiError } from '../src/services/api';
import type {
  Dataset,
  DatasetDiffResponse,
  DatasetMetadata,
  LineageGraphEdge,
} from '../src/types';
import { ProjectEpochCoordinator } from '../src/utils/workspaceState';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

function buildDataset(overrides: Partial<Dataset> & { id: string; name: string }): Dataset {
  return {
    id: overrides.id,
    name: overrides.name,
    description: overrides.description ?? null,
    type: overrides.type ?? 'RAW',
    file_count: overrides.file_count ?? 1,
    total_size: overrides.total_size ?? 2048,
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
    project_id: overrides.project_id ?? 'syn-f05-proj',
    study_name: overrides.study_name ?? 'SYN-F05',
    version_name: overrides.version_name ?? null,
    created_at: overrides.created_at ?? '2026-12-14T00:00:00Z',
    updated_at: overrides.updated_at ?? '2026-12-14T00:00:00Z',
  };
}

function buildCompositeDiff(overrides: Partial<DatasetDiffResponse> = {}): DatasetDiffResponse {
  return {
    project_id: 'syn-f05-proj',
    old_dataset_id: 'syn-comp-v1',
    old_dataset_name: 'SYN_COMP_V1',
    old_version_name: 'SYN-V1',
    new_dataset_id: 'syn-comp-v2',
    new_dataset_name: 'SYN_COMP_V2',
    new_version_name: 'SYN-V2',
    key_column: 'SUBJID + VISIT',
    key_column_label: null,
    key_columns: ['SUBJID', 'VISIT'],
    old_row_count: 3,
    new_row_count: 3,
    old_column_count: 3,
    new_column_count: 3,
    added_subjects: 1,
    removed_subjects: 1,
    modified_subjects: 1,
    unchanged_subjects: 1,
    added_columns: [],
    removed_columns: [],
    common_columns: ['SUBJID', 'VISIT', 'VALUE'],
    column_labels: {},
    per_column_change_counts: { VALUE: 1 },
    added_subject_ids: ['["SYN-003","01"]'],
    removed_subject_ids: ['["SYN-002","01"]'],
    modified_subject_ids: ['["SYN-001","02"]'],
    subject_ids_truncated: false,
    cell_changes: [{
      subject_id: '["SYN-001","02"]', column: 'VALUE', column_label: null,
      old_value: 'SYN-old', new_value: 'SYN-new',
    }],
    total_cell_changes: 1,
    filtered_cell_changes: 1,
    returned_cell_changes: 1,
    truncated: false,
    offset: 0,
    limit: 200,
    elapsed_ms: 2,
    ...overrides,
  };
}

async function setTextInput(input: HTMLInputElement, value: string): Promise<void> {
  await act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set?.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
  });
}

describe('PIS-F05 (ICDE#5) 100% SYN-* Compare Versions Modal, Yellow Stale Badges & One-Click Re-derive UI', () => {
  let container: HTMLDivElement;
  let root: Root | null = null;

  beforeEach(() => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    vi.restoreAllMocks();
    if (root) {
      await act(async () => {
        root!.unmount();
      });
      root = null;
    }
    container.remove();
  });

  it('renders yellow Stale badges in LineageGraph and DatasetMetaPanel, triggers One-Click Re-derive, and supports Cascade Re-derive on UPSTREAM_DATASET_STALE', async () => {
    const adslV1 = buildDataset({ id: 'syn-v1', name: 'SYNTH_ADSL_V1', version_name: 'v1.0' });
    const adslV2 = buildDataset({
      id: 'syn-v2',
      name: 'SYNTH_ADSL_V2',
      version_name: 'v2.0',
      parent_dataset_id: 'syn-v1',
    });
    const staleSubgrp = buildDataset({
      id: 'syn-subgrp',
      name: 'SYNTH_SUBGROUP',
      type: 'DERIVED',
      source_dataset_id: 'syn-fas',
      script_id: 'syn-script-subgrp',
      is_stale: true,
      stale_reason:
        "Upstream ancestor 'SYNTH_ADSL_V1 (v1.0)' has a newer lock version 'SYNTH_ADSL_V2 (v2.0)' via 'SYNTH_FAS' (hop 2).",
      row_count: 42,
    });

    const edges: LineageGraphEdge[] = [
      {
        id: 'e1',
        source_id: 'syn-v1',
        target_id: 'syn-v2',
        relationship: 'version_of',
      },
      {
        id: 'e2',
        source_id: 'syn-v1',
        target_id: 'syn-subgrp',
        relationship: 'derived_from',
        script_id: 'syn-script-subgrp',
        script_name: 'synth_build_subgroup.py',
      },
    ];

    const lineageData: DatasetMetadata = {
      dataset: { id: 'syn-subgrp', name: 'SYNTH_SUBGROUP', type: 'DERIVED' },
      ancestors: [],
      descendants: [],
      nodes: [
        { id: 'syn-v1', name: 'SYNTH_ADSL_V1', type: 'RAW', is_focused: false, is_stale: false },
        { id: 'syn-v2', name: 'SYNTH_ADSL_V2', type: 'RAW', is_focused: false, is_stale: false },
        {
          id: 'syn-subgrp',
          name: 'SYNTH_SUBGROUP',
          type: 'DERIVED',
          is_focused: true,
          is_stale: true,
          stale_reason: staleSubgrp.stale_reason,
        },
      ],
      edges,
    };

    const onReDerive = vi.fn();

    await act(async () => {
      root!.render(
        <div>
          <LineageGraph
            lineageData={lineageData}
            focusDatasetId="syn-subgrp"
            datasets={[adslV1, adslV2, staleSubgrp]}
            onNodeClick={() => {}}
          />
          <DatasetMetaPanel
            dataset={staleSubgrp}
            datasets={[adslV1, adslV2, staleSubgrp]}
            lineageNodes={lineageData.nodes}
            lineageEdges={edges}
            onReDerive={onReDerive}
            reDeriveError={{
              status: 422,
              code: 'UPSTREAM_DATASET_STALE',
              message: "Immediate upstream dataset 'SYNTH_FAS' is still stale.",
              keyColumn: null,
              duplicateKeyCount: null,
              maxOccurrences: null,
              oldNullOrBlankCount: null,
              newNullOrBlankCount: null,
              candidateExtraColumns: [],
              availableSharedColumns: [],
              missingOldColumns: [],
              missingNewColumns: [],
              upstreamDatasetId: 'syn-fas',
              upstreamDatasetName: 'SYNTH_FAS',
              isUpstreamStale: true,
            }}
          />
        </div>
      );
    });

    // Lineage DAG renders yellow STALE badge + stale_reason in node <title>
    const dagStaleBadge = container.querySelector('[data-testid="lineage-stale-badge-syn-subgrp"]');
    expect(dagStaleBadge).not.toBeNull();
    expect(dagStaleBadge?.textContent).toContain('STALE');
    expect(container.innerHTML).toContain('hop 2');

    // DatasetMetaPanel renders yellow Stale badge, stale alert card, and Re-derive button
    expect(container.querySelector('[data-testid="meta-stale-badge"]')?.textContent).toContain(
      'Stale'
    );
    expect(container.querySelector('[data-testid="meta-stale-alert"]')?.textContent).toContain(
      'SYNTH_ADSL_V2'
    );

    const rederiveBtn = container.querySelector(
      '[data-testid="rederive-dataset-btn"]'
    ) as HTMLButtonElement;
    expect(rederiveBtn).not.toBeNull();
    await act(async () => {
      rederiveBtn.click();
    });
    expect(onReDerive).toHaveBeenCalledWith({ cascadeUpstream: false });

    // Clicking Cascade Re-derive inside UPSTREAM_DATASET_STALE diagnostic calls cascadeUpstream: true
    const cascadeBtn = container.querySelector(
      '[data-testid="cascade-rederive-btn"]'
    ) as HTMLButtonElement;
    expect(cascadeBtn).not.toBeNull();
    await act(async () => {
      cascadeBtn.click();
    });
    expect(onReDerive).toHaveBeenCalledWith({ cascadeUpstream: true });
  });

  it('renders CompareVersionsModal KPI counts, #17 labeled schema/cell diffs, and structured HTTP 422 PK error diagnostics', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-f05-proj');
    const adslV1 = buildDataset({ id: 'syn-v1', name: 'SYNTH_ADSL_V1', version_name: 'v1.0' });
    const adslV2 = buildDataset({
      id: 'syn-v2',
      name: 'SYNTH_ADSL_V2',
      version_name: 'v2.0',
      parent_dataset_id: 'syn-v1',
    });

    const mockDiffResponse: DatasetDiffResponse = {
      project_id: 'syn-f05-proj',
      old_dataset_id: 'syn-v1',
      old_dataset_name: 'SYNTH_ADSL_V1',
      old_version_name: 'v1.0',
      new_dataset_id: 'syn-v2',
      new_dataset_name: 'SYNTH_ADSL_V2',
      new_version_name: 'v2.0',
      key_column: 'SUBJID',
      key_column_label: '受试者唯一编号',
      old_row_count: 80,
      new_row_count: 125,
      old_column_count: 7,
      new_column_count: 8,
      added_subjects: 50,
      removed_subjects: 5,
      modified_subjects: 12,
      unchanged_subjects: 63,
      added_columns: ['BIOMARKER'],
      removed_columns: [],
      common_columns: ['SUBJID', 'AGE', 'ARM'],
      column_labels: {
        SUBJID: '受试者唯一编号',
        AGE: '基线年龄',
        BIOMARKER: '生物标志物表达',
      },
      per_column_change_counts: { AGE: 8, ARM: 4 },
      added_subject_ids: ['SYN-SUBJ-0081'],
      removed_subject_ids: ['SYN-SUBJ-0001'],
      modified_subject_ids: ['SYN-SUBJ-0006'],
      subject_ids_truncated: false,
      cell_changes: [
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
          column_label: null,
          old_value: null,
          new_value: 'SYN-ARM-EXP',
        },
      ],
      total_cell_changes: 12,
      filtered_cell_changes: 12,
      returned_cell_changes: 2,
      truncated: false,
      offset: 0,
      limit: 200,
      elapsed_ms: 4.2,
    };

    const diffSpy = vi
      .spyOn(api, 'getDatasetVersionDiff')
      .mockResolvedValueOnce(mockDiffResponse)
      .mockRejectedValueOnce(
        new ApiError(
          422,
          'COMPOSITE_PRIMARY_KEY_UNSUPPORTED: PIS-F05 v1 supports single-column unique primary keys only.',
          {
            code: 'COMPOSITE_PRIMARY_KEY_UNSUPPORTED',
            details: {
              code: 'COMPOSITE_PRIMARY_KEY_UNSUPPORTED',
              requested_key_expression: 'SUBJID,AESEQ',
            },
          }
        )
      );

    await act(async () => {
      root!.render(
        <CompareVersionsModal
          isOpen={true}
          onClose={() => {}}
          focusDataset={adslV2}
          projectDatasets={[adslV1, adslV2]}
          projectId="syn-f05-proj"
          coordinator={coordinator}
        />
      );
    });

    expect(diffSpy).toHaveBeenCalledTimes(1);
    expect(container.querySelector('[data-testid="diff-kpi-added"]')?.textContent).toContain('+50');
    expect(container.querySelector('[data-testid="diff-kpi-removed"]')?.textContent).toContain(
      '-5'
    );
    expect(container.querySelector('[data-testid="diff-kpi-modified"]')?.textContent).toContain(
      '~12'
    );
    expect(
      container.querySelector('[data-testid="added-col-BIOMARKER"]')?.textContent
    ).toContain('BIOMARKER (生物标志物表达)');

    const cellTableText =
      container.querySelector('[data-testid="diff-cell-table"]')?.textContent ?? '';
    expect(cellTableText).toContain('SYN-SUBJ-0006');
    expect(cellTableText).toContain('AGE');
    expect(cellTableText).toContain('基线年龄');
    expect(cellTableText).toContain('null (NaN)');
    expect(cellTableText).toContain('SYN-ARM-EXP');

    // Enter composite key SUBJID,AESEQ and click Compare -> displays structured HTTP 422 diagnostic inline
    const pkInput = container.querySelector('#diff-pk-input') as HTMLInputElement;
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(
        window.HTMLInputElement.prototype,
        'value'
      )?.set;
      setter?.call(pkInput, 'SUBJID,AESEQ');
      pkInput.dispatchEvent(new Event('input', { bubbles: true }));
      pkInput.dispatchEvent(new Event('change', { bubbles: true }));
    });

    const compareBtn = Array.from(container.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('Compare')
    ) as HTMLButtonElement;
    await act(async () => {
      compareBtn.click();
    });

    const errorCard = container.querySelector('[data-testid="diff-error-diagnostic"]');
    expect(errorCard).not.toBeNull();
    expect(errorCard?.textContent).toContain('COMPOSITE_PRIMARY_KEY_UNSUPPORTED');
    expect(errorCard?.textContent).toContain('HTTP 422');
  });

  it('SYN-DIFF-COMP-01 sends an ordered explicit two or three column key from the existing modal', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-f05-proj');
    const base = buildDataset({ id: 'syn-comp-v1', name: 'SYN_COMP_V1' });
    const target = buildDataset({ id: 'syn-comp-v2', name: 'SYN_COMP_V2', parent_dataset_id: base.id });
    const diffSpy = vi.spyOn(api, 'getDatasetVersionDiff').mockRejectedValue(
      new ApiError(422, 'SYN-DIFF-COMP requires an explicit key', { code: 'MISSING_PRIMARY_KEY_COLUMN' })
    );
    await act(async () => {
      root!.render(<CompareVersionsModal isOpen={true} onClose={() => {}} focusDataset={target}
        projectDatasets={[base, target]} projectId="syn-f05-proj" coordinator={coordinator} />);
    });
    const mode = container.querySelector('#diff-key-mode') as HTMLSelectElement;
    expect(mode).not.toBeNull();
    await act(async () => {
      mode.value = 'composite';
      mode.dispatchEvent(new Event('change', { bubbles: true }));
    });
    const setInput = async (selector: string, value: string) => {
      const input = container.querySelector(selector) as HTMLInputElement;
      expect(input).not.toBeNull();
      await act(async () => {
        Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set?.call(input, value);
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
      });
    };
    await setInput('#diff-key-part-0', 'SUBJID');
    await setInput('#diff-key-part-1', 'VISIT');
    const compare = container.querySelector('[data-testid="diff-compare-btn"]') as HTMLButtonElement;
    expect(compare.disabled).toBe(false);
    await act(async () => { compare.click(); });
    expect(diffSpy).toHaveBeenLastCalledWith(target.id, 'syn-f05-proj', expect.objectContaining({
      keyColumns: ['SUBJID', 'VISIT'], keyColumn: undefined,
    }), expect.anything());

    await setInput('#diff-key-part-2', 'AESEQ');
    await act(async () => { compare.click(); });
    expect(diffSpy).toHaveBeenLastCalledWith(target.id, 'syn-f05-proj', expect.objectContaining({
      keyColumns: ['SUBJID', 'VISIT', 'AESEQ'], keyColumn: undefined,
    }), expect.anything());
  });

  it('SYN-DIFF-COMP-01 serializes ordered key columns without changing single-column queries', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
      new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } })
    );
    await api.getDatasetVersionDiff('syn-comp-v2', 'syn-f05-proj', {
      baseDatasetId: 'syn-comp-v1', keyColumns: ['SUBJID', 'VISIT', 'AESEQ'],
    });
    const compositeUrl = String(fetchSpy.mock.calls[0][0]);
    const compositeParams = new URL(compositeUrl, 'http://localhost').searchParams;
    expect(compositeParams.getAll('key_columns')).toEqual(['SUBJID', 'VISIT', 'AESEQ']);
    expect(compositeParams.has('key_column')).toBe(false);

    await api.getDatasetVersionDiff('syn-comp-v2', 'syn-f05-proj', { keyColumn: 'SUBJID' });
    const singleParams = new URL(String(fetchSpy.mock.calls[1][0]), 'http://localhost').searchParams;
    expect(singleParams.get('key_column')).toBe('SUBJID');
    expect(singleParams.has('key_columns')).toBe(false);
  });

  it('SYN-DIFF-COMP-01 renders a successful composite result and clears it on unconfirmed key edits', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-f05-proj');
    const base = buildDataset({ id: 'syn-comp-v1', name: 'SYN_COMP_V1' });
    const target = buildDataset({ id: 'syn-comp-v2', name: 'SYN_COMP_V2', parent_dataset_id: base.id });
    let resolveLate!: (response: DatasetDiffResponse) => void;
    let lateSignal: AbortSignal | undefined;
    const diffSpy = vi.spyOn(api, 'getDatasetVersionDiff')
      .mockRejectedValueOnce(new ApiError(422, 'SYN key required', { code: 'DUPLICATE_PRIMARY_KEY_VALUES' }))
      .mockResolvedValueOnce(buildCompositeDiff())
      .mockImplementationOnce((_id, _project, _options, signal) => {
        lateSignal = signal;
        return new Promise((resolve) => { resolveLate = resolve; });
      });
    await act(async () => {
      root!.render(<CompareVersionsModal isOpen={true} onClose={() => {}} focusDataset={target}
        projectDatasets={[base, target]} projectId="syn-f05-proj" coordinator={coordinator} />);
    });
    const mode = container.querySelector('#diff-key-mode') as HTMLSelectElement;
    await act(async () => {
      mode.value = 'composite';
      mode.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await setTextInput(container.querySelector('#diff-key-part-0') as HTMLInputElement, 'SUBJID');
    await setTextInput(container.querySelector('#diff-key-part-1') as HTMLInputElement, 'VISIT');
    const compare = container.querySelector('[data-testid="diff-compare-btn"]') as HTMLButtonElement;
    await act(async () => { compare.click(); });

    expect(container.querySelector('[data-testid="diff-kpi-added"]')?.textContent).toContain('Added Rows');
    expect(container.querySelector('[data-testid="diff-kpi-added"]')?.textContent).toContain('+1');
    expect(container.querySelector('[data-testid="diff-kpi-removed"]')?.textContent).toContain('-1');
    expect(container.querySelector('[data-testid="diff-kpi-modified"]')?.textContent).toContain('~1');
    expect(container.querySelector('[data-testid="diff-kpi-unchanged"]')?.textContent).toContain('Unchanged Rows');
    expect(container.querySelector('[data-testid="diff-cell-table"]')?.textContent).toContain('["SYN-001","02"]');
    expect(container.querySelector('[data-testid="diff-cell-table"]')?.textContent).toContain('SYN-old');
    expect(container.querySelector('input[aria-label="Search changed cells"]')?.getAttribute('placeholder'))
      .toContain('composite key');
    const showKeys = Array.from(container.querySelectorAll('button')).find((button) =>
      button.textContent?.includes('Show Added/Removed Composite Keys')) as HTMLButtonElement;
    await act(async () => { showKeys.click(); });
    expect(container.textContent).toContain('["SYN-003","01"]');
    expect(container.textContent).toContain('["SYN-002","01"]');

    await setTextInput(container.querySelector('input[aria-label="Search changed cells"]') as HTMLInputElement, 'SYN-old');
    const columnFilter = container.querySelector('select[aria-label="Filter by modified column"]') as HTMLSelectElement;
    await act(async () => {
      columnFilter.value = 'VALUE';
      columnFilter.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await setTextInput(container.querySelector('#diff-key-part-2') as HTMLInputElement, 'AESEQ');
    expect(container.querySelector('[data-testid="diff-cell-table"]')).toBeNull();
    expect(container.querySelector('[data-testid="diff-kpi-added"]')).toBeNull();
    expect(container.querySelector('[data-testid="diff-error-diagnostic"]')).toBeNull();
    expect(diffSpy).toHaveBeenCalledTimes(2);

    await act(async () => { compare.click(); });
    expect(diffSpy.mock.calls[2][2]).toMatchObject({
      keyColumns: ['SUBJID', 'VISIT', 'AESEQ'], offset: 0,
    });
    expect(diffSpy.mock.calls[2][2]?.search).toBeUndefined();
    expect(diffSpy.mock.calls[2][2]?.column).toBeUndefined();
    expect(lateSignal?.aborted).toBe(false);
    await act(async () => {
      mode.value = 'single';
      mode.dispatchEvent(new Event('change', { bubbles: true }));
    });
    expect(lateSignal?.aborted).toBe(true);
    await act(async () => {
      resolveLate(buildCompositeDiff({ key_columns: ['SUBJID', 'VISIT', 'AESEQ'] }));
      await Promise.resolve();
    });
    expect(container.querySelector('[data-testid="diff-cell-table"]')).toBeNull();
    expect(diffSpy).toHaveBeenCalledTimes(3);
  });

  it('SYN-DIFF-COMP-02 shows missing composite columns separately for base and target', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-f05-proj');
    const base = buildDataset({ id: 'syn-comp-v1', name: 'SYN_COMP_V1' });
    const target = buildDataset({ id: 'syn-comp-v2', name: 'SYN_COMP_V2', parent_dataset_id: base.id });
    const missingError = new ApiError(422, 'SYN missing composite key columns', {
      code: 'MISSING_PRIMARY_KEY_COLUMN', details: {
        missing_old_columns: ['VISIT'], missing_new_columns: ['AESEQ'],
        available_shared_columns: ['SUBJID', 'VALUE'],
      },
    });
    vi.spyOn(api, 'getDatasetVersionDiff')
      .mockRejectedValueOnce(new ApiError(422, 'SYN key required', { code: 'DUPLICATE_PRIMARY_KEY_VALUES' }))
      .mockRejectedValueOnce(missingError);
    await act(async () => {
      root!.render(<CompareVersionsModal isOpen={true} onClose={() => {}} focusDataset={target}
        projectDatasets={[base, target]} projectId="syn-f05-proj" coordinator={coordinator} />);
    });
    const mode = container.querySelector('#diff-key-mode') as HTMLSelectElement;
    await act(async () => {
      mode.value = 'composite';
      mode.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await setTextInput(container.querySelector('#diff-key-part-0') as HTMLInputElement, 'SUBJID');
    await setTextInput(container.querySelector('#diff-key-part-1') as HTMLInputElement, 'VISIT');
    await act(async () => {
      (container.querySelector('[data-testid="diff-compare-btn"]') as HTMLButtonElement).click();
    });
    const card = container.querySelector('[data-testid="diff-error-diagnostic"]');
    expect(card?.textContent).toContain('Base missing columns: VISIT');
    expect(card?.textContent).toContain('Target missing columns: AESEQ');
    expect(card?.textContent).toContain('Shared columns: SUBJID, VALUE');
  });

  it('SYN-DIFF-COMP-01 resets composite pagination before the next explicit comparison', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-f05-proj');
    const base = buildDataset({ id: 'syn-comp-v1', name: 'SYN_COMP_V1' });
    const target = buildDataset({ id: 'syn-comp-v2', name: 'SYN_COMP_V2', parent_dataset_id: base.id });
    const page1 = buildCompositeDiff({
      total_cell_changes: 201, filtered_cell_changes: 201,
      returned_cell_changes: 1, truncated: true,
    });
    const page2 = buildCompositeDiff({
      total_cell_changes: 201, filtered_cell_changes: 201,
      returned_cell_changes: 1, truncated: false, offset: 200,
      cell_changes: [{ subject_id: '["SYN-099","03"]', column: 'VALUE',
        column_label: null, old_value: 'SYN-page2-old', new_value: 'SYN-page2-new' }],
    });
    const diffSpy = vi.spyOn(api, 'getDatasetVersionDiff')
      .mockRejectedValueOnce(new ApiError(422, 'SYN key required', { code: 'DUPLICATE_PRIMARY_KEY_VALUES' }))
      .mockResolvedValueOnce(page1)
      .mockResolvedValueOnce(page2)
      .mockResolvedValueOnce(buildCompositeDiff({ key_columns: ['SUBJID', 'VISIT', 'AESEQ'] }));
    await act(async () => {
      root!.render(<CompareVersionsModal isOpen={true} onClose={() => {}} focusDataset={target}
        projectDatasets={[base, target]} projectId="syn-f05-proj" coordinator={coordinator} />);
    });
    const mode = container.querySelector('#diff-key-mode') as HTMLSelectElement;
    await act(async () => {
      mode.value = 'composite';
      mode.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await setTextInput(container.querySelector('#diff-key-part-0') as HTMLInputElement, 'SUBJID');
    await setTextInput(container.querySelector('#diff-key-part-1') as HTMLInputElement, 'VISIT');
    const compare = container.querySelector('[data-testid="diff-compare-btn"]') as HTMLButtonElement;
    await act(async () => { compare.click(); });
    const next = Array.from(container.querySelectorAll('button')).find((button) => button.textContent?.includes('Next')) as HTMLButtonElement;
    await act(async () => { next.click(); });
    expect(diffSpy.mock.calls[2][2]?.offset).toBe(200);
    expect(container.querySelector('[data-testid="diff-cell-table"]')?.textContent).toContain('SYN-page2-old');

    await setTextInput(container.querySelector('#diff-key-part-2') as HTMLInputElement, 'AESEQ');
    expect(container.querySelector('[data-testid="diff-pagination-footer"]')).toBeNull();
    expect(container.querySelector('[data-testid="diff-cell-table"]')).toBeNull();
    expect(container.querySelector('[data-testid="diff-awaiting-compare"]')?.textContent).toContain('Click Compare');
    expect(diffSpy).toHaveBeenCalledTimes(3);
    await act(async () => { compare.click(); });
    expect(diffSpy.mock.calls[3][2]).toMatchObject({
      keyColumns: ['SUBJID', 'VISIT', 'AESEQ'], offset: 0,
    });
    expect(container.querySelector('[data-testid="diff-cell-table"]')?.textContent).toContain('SYN-old');
  });

  it('renders yellow Stale badge in sidebar FileTree for stale multi-hop DERIVED datasets', async () => {
    const adslV1 = buildDataset({ id: 'syn-v1', name: 'SYNTH_ADSL_V1', version_name: 'v1.0' });
    const adslV2 = buildDataset({
      id: 'syn-v2',
      name: 'SYNTH_ADSL_V2',
      version_name: 'v2.0',
      parent_dataset_id: 'syn-v1',
    });
    const staleFas = buildDataset({
      id: 'syn-fas',
      name: 'SYNTH_FAS',
      type: 'DERIVED',
      source_dataset_id: 'syn-v1',
      script_id: 'syn-sc-1',
      is_stale: true,
      stale_reason: "Upstream source 'SYNTH_ADSL_V1' has a newer lock version 'SYNTH_ADSL_V2' (hop 1).",
    });
    const staleSubgrp = buildDataset({
      id: 'syn-subgrp',
      name: 'SYNTH_SUBGROUP',
      type: 'DERIVED',
      source_dataset_id: 'syn-fas',
      script_id: 'syn-sc-2',
      is_stale: true,
      stale_reason: "Upstream ancestor 'SYNTH_ADSL_V1' has a newer lock version 'SYNTH_ADSL_V2' via 'SYNTH_FAS' (hop 2).",
    });

    vi.spyOn(api, 'listProjects').mockResolvedValue([
      {
        id: 'syn-f05-proj',
        name: 'SYN-F05-PROJECT',
        description: '[SYNTHETIC TEST]',
        created_at: '2026-12-14T00:00:00Z',
        updated_at: '2026-12-14T00:00:00Z',
      },
    ]);
    vi.spyOn(api, 'listDatasets').mockResolvedValue([adslV1, adslV2, staleFas, staleSubgrp]);
    vi.spyOn(api, 'listScripts').mockResolvedValue([]);
    vi.spyOn(api, 'getProjectTree').mockResolvedValue({
      project_id: 'syn-f05-proj',
      project_name: 'SYN-F05-PROJECT',
      studies: [],
    });
    vi.spyOn(api, 'listConversations').mockResolvedValue([]);
    vi.spyOn(api, 'listUnassignedAssets').mockResolvedValue({
      dataset_count: 0,
      script_count: 0,
      datasets: [],
      scripts: [],
    });

    await act(async () => {
      root!.render(
        <AppProvider>
          <FileTree />
        </AppProvider>
      );
    });
    // Allow bootstrap switchProject microtasks to flush
    await act(async () => {
      await Promise.resolve();
    });

    const subgrpTreeBadge = container.querySelector(
      '[data-testid="tree-stale-badge-syn-subgrp"]'
    );
    expect(subgrpTreeBadge).not.toBeNull();
    expect(subgrpTreeBadge?.textContent).toContain('Stale');
    expect(subgrpTreeBadge?.getAttribute('title')).toContain('hop 2');
  });

  it('renders ±Infinity distinctly from null (NaN) and triggers server-side search/column queries on truncated diffs', async () => {
    vi.useFakeTimers();
    try {
      const coordinator = new ProjectEpochCoordinator('syn-f05-proj');
      const adslV1 = buildDataset({ id: 'syn-v1', name: 'SYNTH_ADSL_V1', version_name: 'v1.0' });
      const adslV2 = buildDataset({
        id: 'syn-v2',
        name: 'SYNTH_ADSL_V2',
        version_name: 'v2.0',
        parent_dataset_id: 'syn-v1',
      });

      const truncatedPage1: DatasetDiffResponse = {
        project_id: 'syn-f05-proj',
        old_dataset_id: 'syn-v1',
        old_dataset_name: 'SYNTH_ADSL_V1',
        old_version_name: 'v1.0',
        new_dataset_id: 'syn-v2',
        new_dataset_name: 'SYNTH_ADSL_V2',
        new_version_name: 'v2.0',
        key_column: 'SUBJID',
        key_column_label: null,
        old_row_count: 500,
        new_row_count: 500,
        old_column_count: 4,
        new_column_count: 4,
        added_subjects: 0,
        removed_subjects: 0,
        modified_subjects: 350,
        unchanged_subjects: 150,
        added_columns: [],
        removed_columns: [],
        common_columns: ['SUBJID', 'RATIO', 'ARM'],
        column_labels: {},
        per_column_change_counts: { RATIO: 300, ARM: 50 },
        added_subject_ids: [],
        removed_subject_ids: [],
        modified_subject_ids: ['SYN-SUBJ-0001'],
        subject_ids_truncated: false,
        cell_changes: [
          {
            subject_id: 'SYN-SUBJ-0001',
            column: 'RATIO',
            column_label: null,
            old_value: '+Infinity',
            new_value: '-Infinity',
          },
        ],
        total_cell_changes: 350,
        filtered_cell_changes: 350,
        returned_cell_changes: 1,
        truncated: true,
        offset: 0,
        limit: 200,
        elapsed_ms: 5.1,
      };

      const serverFilteredResult: DatasetDiffResponse = {
        ...truncatedPage1,
        cell_changes: [
          {
            subject_id: 'SYN-SUBJ-0499',
            column: 'ARM',
            column_label: null,
            old_value: 'SYN-ARM-CTRL',
            new_value: 'SYN-ARM-BEYOND-PAGE1',
          },
        ],
        filtered_cell_changes: 1,
        returned_cell_changes: 1,
        truncated: false,
      };

      const diffSpy = vi
        .spyOn(api, 'getDatasetVersionDiff')
        .mockResolvedValueOnce(truncatedPage1)
        .mockResolvedValueOnce(serverFilteredResult);

      await act(async () => {
        root!.render(
          <CompareVersionsModal
            isOpen={true}
            onClose={() => {}}
            focusDataset={adslV2}
            projectDatasets={[adslV1, adslV2]}
            projectId="syn-f05-proj"
            coordinator={coordinator}
          />
        );
      });

      // P2-2: "+Infinity" and "-Infinity" render distinctly and NEVER as "null (NaN)"
      const initialTableText =
        container.querySelector('[data-testid="diff-cell-table"]')?.textContent ?? '';
      expect(initialTableText).toContain('+Infinity');
      expect(initialTableText).toContain('-Infinity');
      expect(initialTableText).not.toContain('null (NaN)');

      // P2-3: Typing a search query when truncated=true queries the server and finds beyond-page-1 match
      const searchInput = container.querySelector(
        'input[aria-label="Search changed cells"]'
      ) as HTMLInputElement;
      await act(async () => {
        const setter = Object.getOwnPropertyDescriptor(
          window.HTMLInputElement.prototype,
          'value'
        )?.set;
        setter?.call(searchInput, 'SYN-SUBJ-0499');
        searchInput.dispatchEvent(new Event('input', { bubbles: true }));
        searchInput.dispatchEvent(new Event('change', { bubbles: true }));
      });

      await act(async () => {
        vi.advanceTimersByTime(220);
        await Promise.resolve();
      });

      expect(diffSpy).toHaveBeenCalledTimes(2);
      expect(diffSpy.mock.calls[1][2]).toMatchObject({
        baseDatasetId: 'syn-v1',
        offset: 0,
        search: 'SYN-SUBJ-0499',
      });

      const updatedTableText =
        container.querySelector('[data-testid="diff-cell-table"]')?.textContent ?? '';
      expect(updatedTableText).toContain('SYN-SUBJ-0499');
      expect(updatedTableText).toContain('SYN-ARM-BEYOND-PAGE1');

      const footerText =
        container.querySelector('[data-testid="diff-pagination-footer"]')?.textContent ?? '';
      expect(footerText).toContain('1 matching');
      expect(footerText).toContain('350 total');
    } finally {
      vi.useRealTimers();
    }
  });

  it('R2-F3: immediately invalidates and aborts in-flight search request on input or column change before 180ms debounce fires', async () => {
    vi.useFakeTimers();
    try {
      const coordinator = new ProjectEpochCoordinator('syn-f05-proj');
      const adslV1 = buildDataset({ id: 'syn-v1', name: 'SYNTH_ADSL_V1', version_name: 'v1.0' });
      const adslV2 = buildDataset({
        id: 'syn-v2',
        name: 'SYNTH_ADSL_V2',
        version_name: 'v2.0',
        parent_dataset_id: 'syn-v1',
      });

      const truncatedInitial: DatasetDiffResponse = {
        project_id: 'syn-f05-proj',
        old_dataset_id: 'syn-v1',
        old_dataset_name: 'SYNTH_ADSL_V1',
        old_version_name: 'v1.0',
        new_dataset_id: 'syn-v2',
        new_dataset_name: 'SYNTH_ADSL_V2',
        new_version_name: 'v2.0',
        key_column: 'SUBJID',
        key_column_label: null,
        old_row_count: 500,
        new_row_count: 500,
        old_column_count: 4,
        new_column_count: 4,
        added_subjects: 0,
        removed_subjects: 0,
        modified_subjects: 350,
        unchanged_subjects: 150,
        added_columns: [],
        removed_columns: [],
        common_columns: ['SUBJID', 'RATIO', 'ARM'],
        column_labels: {},
        per_column_change_counts: { RATIO: 300, ARM: 50 },
        added_subject_ids: [],
        removed_subject_ids: [],
        modified_subject_ids: ['SYN-SUBJ-0001'],
        subject_ids_truncated: false,
        cell_changes: [
          {
            subject_id: 'SYN-SUBJ-0001',
            column: 'RATIO',
            column_label: null,
            old_value: 1.0,
            new_value: 2.0,
          },
        ],
        total_cell_changes: 350,
        filtered_cell_changes: 350,
        returned_cell_changes: 1,
        truncated: true,
        offset: 0,
        limit: 200,
        elapsed_ms: 4.0,
      };

      const stalePayloadA: DatasetDiffResponse = {
        ...truncatedInitial,
        cell_changes: [
          {
            subject_id: 'SYN-STALE-SUBJ-A',
            column: 'ARM',
            column_label: null,
            old_value: 'SYN-CTRL',
            new_value: 'SYN-STALE-PAYLOAD-A',
          },
        ],
        filtered_cell_changes: 77,
        returned_cell_changes: 1,
        truncated: false,
      };

      const freshPayloadB: DatasetDiffResponse = {
        ...truncatedInitial,
        cell_changes: [
          {
            subject_id: 'SYN-FRESH-SUBJ-B',
            column: 'ARM',
            column_label: null,
            old_value: 'SYN-CTRL',
            new_value: 'SYN-FRESH-PAYLOAD-B',
          },
        ],
        filtered_cell_changes: 2,
        returned_cell_changes: 1,
        truncated: false,
      };

      const stalePayloadC: DatasetDiffResponse = {
        ...truncatedInitial,
        cell_changes: [
          {
            subject_id: 'SYN-STALE-SUBJ-C',
            column: 'RATIO',
            column_label: null,
            old_value: 10,
            new_value: 99,
          },
        ],
        filtered_cell_changes: 44,
        returned_cell_changes: 1,
        truncated: false,
      };

      const columnPayloadD: DatasetDiffResponse = {
        ...truncatedInitial,
        cell_changes: [
          {
            subject_id: 'SYN-FRESH-COL-ARM',
            column: 'ARM',
            column_label: null,
            old_value: 'SYN-CTRL',
            new_value: 'SYN-EXP-ARM',
          },
        ],
        filtered_cell_changes: 50,
        returned_cell_changes: 1,
        truncated: false,
      };

      const makeDeferred = <T,>() => {
        let resolve!: (val: T) => void;
        const promise = new Promise<T>((res) => {
          resolve = res;
        });
        return { promise, resolve };
      };

      const deferredA = makeDeferred<DatasetDiffResponse>();
      const deferredB = makeDeferred<DatasetDiffResponse>();
      const deferredC = makeDeferred<DatasetDiffResponse>();
      let capturedSignalA: AbortSignal | undefined;
      let capturedSignalC: AbortSignal | undefined;

      const diffSpy = vi
        .spyOn(api, 'getDatasetVersionDiff')
        .mockImplementationOnce(async () => truncatedInitial)
        .mockImplementationOnce((_targetId, _projId, _opts, signal) => {
          capturedSignalA = signal;
          return deferredA.promise;
        })
        .mockImplementationOnce(() => deferredB.promise)
        .mockImplementationOnce((_targetId, _projId, _opts, signal) => {
          capturedSignalC = signal;
          return deferredC.promise;
        })
        .mockImplementationOnce(async () => columnPayloadD);

      await act(async () => {
        root!.render(
          <CompareVersionsModal
            isOpen={true}
            onClose={() => {}}
            focusDataset={adslV2}
            projectDatasets={[adslV1, adslV2]}
            projectId="syn-f05-proj"
            coordinator={coordinator}
          />
        );
      });

      expect(diffSpy).toHaveBeenCalledTimes(1);

      const setInputValue = (input: HTMLInputElement, val: string) => {
        const setter = Object.getOwnPropertyDescriptor(
          window.HTMLInputElement.prototype,
          'value'
        )?.set;
        setter?.call(input, val);
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
      };

      // 1. Start search A and fire its 180ms debounce so Request A is in flight
      const searchInput = container.querySelector(
        'input[aria-label="Search changed cells"]'
      ) as HTMLInputElement;
      expect(searchInput).not.toBeNull();

      await act(async () => {
        setInputValue(searchInput, 'SYN-QUERY-A');
      });
      await act(async () => {
        vi.advanceTimersByTime(185);
      });

      expect(diffSpy).toHaveBeenCalledTimes(2);
      expect(diffSpy.mock.calls[1][2]).toMatchObject({ search: 'SYN-QUERY-A' });
      expect(capturedSignalA?.aborted).toBe(false);

      // 2. Type search B BEFORE Request A resolves -> immediately invalidates & aborts Request A
      const searchInputWhileInFlight = container.querySelector(
        'input[aria-label="Search changed cells"]'
      ) as HTMLInputElement;
      expect(searchInputWhileInFlight).not.toBeNull();

      await act(async () => {
        setInputValue(searchInputWhileInFlight, 'SYN-QUERY-B');
      });

      expect(capturedSignalA?.aborted).toBe(true);
      expect(container.querySelector('[data-testid="diff-filter-pending"]')).not.toBeNull();

      // 3. Resolve Request A INSIDE the 180ms debounce window (at +60ms, before B even dispatches!)
      await act(async () => {
        vi.advanceTimersByTime(60);
        deferredA.resolve(stalePayloadA);
        await Promise.resolve();
      });

      // Request B has not fired yet (only 60ms of 180ms elapsed), and stalePayloadA MUST NEVER render!
      expect(diffSpy).toHaveBeenCalledTimes(2);
      expect(container.textContent).not.toContain('SYN-STALE-SUBJ-A');
      expect(container.textContent).not.toContain('SYN-STALE-PAYLOAD-A');
      expect(container.textContent).not.toContain('77 matching');
      expect(container.querySelector('[data-testid="diff-filter-pending"]')).not.toBeNull();

      // 4. Advance past remaining 130ms debounce window -> Request B fires, then resolves
      await act(async () => {
        vi.advanceTimersByTime(130);
      });
      expect(diffSpy).toHaveBeenCalledTimes(3);
      expect(diffSpy.mock.calls[2][2]).toMatchObject({ search: 'SYN-QUERY-B' });
      expect(container.textContent).not.toContain('SYN-STALE-PAYLOAD-A');

      await act(async () => {
        deferredB.resolve(freshPayloadB);
        await Promise.resolve();
      });

      expect(container.querySelector('[data-testid="diff-filter-pending"]')).toBeNull();
      expect(container.textContent).not.toContain('SYN-STALE-SUBJ-A');
      expect(container.textContent).not.toContain('SYN-STALE-PAYLOAD-A');
      expect(container.textContent).toContain('SYN-FRESH-SUBJ-B');
      expect(container.textContent).toContain('SYN-FRESH-PAYLOAD-B');
      expect(
        container.querySelector('[data-testid="diff-pagination-footer"]')?.textContent ?? ''
      ).toContain('2 matching');

      // 5. Start search C, then change selectedColumn before C resolves -> C immediately aborted & ignored
      await act(async () => {
        setInputValue(searchInputWhileInFlight, 'SYN-QUERY-C');
      });
      await act(async () => {
        vi.advanceTimersByTime(185);
      });
      expect(diffSpy).toHaveBeenCalledTimes(4);
      expect(capturedSignalC?.aborted).toBe(false);

      const colSelect = container.querySelector(
        'select[aria-label="Filter by modified column"]'
      ) as HTMLSelectElement;
      await act(async () => {
        colSelect.value = 'ARM';
        colSelect.dispatchEvent(new Event('change', { bubbles: true }));
      });

      expect(capturedSignalC?.aborted).toBe(true);
      await act(async () => {
        deferredC.resolve(stalePayloadC);
        await Promise.resolve();
      });

      expect(container.textContent).not.toContain('SYN-STALE-SUBJ-C');
      expect(container.textContent).toContain('SYN-FRESH-COL-ARM');
    } finally {
      vi.useRealTimers();
    }
  });
});
