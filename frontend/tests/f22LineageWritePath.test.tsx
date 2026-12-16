// @vitest-environment jsdom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { DatasetMetaPanel } from '../src/components/lineage/DatasetMetaPanel';
import { MetadataView } from '../src/components/lineage/LineageView';
import { Canvas } from '../src/components/workspace/Canvas';
import { AppProvider, useApp } from '../src/contexts/AppContext';
import { api, ApiError } from '../src/services/api';
import type {
  Dataset,
  DatasetMetadata,
  LineageGraphEdge,
  LineageGraphNode,
  Project,
  Script,
} from '../src/types';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const SHA_LOCKED_V1 =
  'a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90';

function buildSynDataset(
  overrides: Partial<Dataset> & { id: string; name: string }
): Dataset {
  return {
    id: overrides.id,
    name: overrides.name,
    description: overrides.description ?? null,
    type: overrides.type ?? 'RAW',
    file_count: overrides.file_count ?? 1,
    total_size: overrides.total_size ?? 2048,
    row_count: overrides.row_count ?? 60,
    column_count: overrides.column_count ?? 8,
    parent_dataset_id: overrides.parent_dataset_id ?? null,
    crf_version: overrides.crf_version ?? null,
    source_dataset_id: overrides.source_dataset_id ?? null,
    script_id: overrides.script_id ?? null,
    patient_id_column: overrides.patient_id_column ?? 'SUBJID',
    is_stale: overrides.is_stale ?? false,
    stale_reason: overrides.stale_reason ?? null,
    is_manual: overrides.is_manual ?? false,
    project_id: overrides.project_id ?? 'syn-f22w-proj',
    study_name: overrides.study_name ?? 'SYN-F22W',
    version_name: overrides.version_name ?? null,
    created_at: overrides.created_at ?? '2026-12-15T01:00:00Z',
    updated_at: overrides.updated_at ?? '2026-12-15T01:00:00Z',
  };
}

function buildSynScript(
  overrides: Partial<Script> & { id: string; name: string }
): Script {
  return {
    id: overrides.id,
    project_id: overrides.project_id ?? 'syn-f22w-proj',
    name: overrides.name,
    display_name: overrides.display_name ?? 'Derive Synthetic FAS',
    description: '100% synthetic derivation script',
    code: 'def transform(df):\n    return df[df["RANDFL"] == "Y"].copy()\n',
    keywords: ['SYN', 'FAS'],
    language: 'python',
    input_requirements: null,
    output_description: null,
    parameters_schema: null,
    returns_schema: null,
    functions: null,
    use_cases: null,
    example_calls: null,
    created_by: 'user',
    created_from_prompt: null,
    usage_count: 1,
    last_used_at: null,
    version: 1,
    current_revision_number: 2,
    code_sha256: SHA_LOCKED_V1,
    parent_script_id: null,
    created_at: '2026-12-15T01:00:00Z',
    updated_at: '2026-12-15T01:05:00Z',
  };
}

function WorkspaceHarness({
  project,
  datasets,
  scripts,
  selectedDatasetId,
  metadataData,
  children,
}: {
  project: Project;
  datasets: Dataset[];
  scripts: Script[];
  selectedDatasetId: string;
  metadataData: DatasetMetadata;
  children: React.ReactNode;
}) {
  const { dispatch, projectEpochCoordinator } = useApp();
  React.useEffect(() => {
    projectEpochCoordinator.syncProjectId(project.id);
    dispatch({ type: 'SET_PROJECTS', payload: [project] });
    dispatch({ type: 'SET_CURRENT_PROJECT', payload: project.id });
    dispatch({ type: 'SET_DATASETS', payload: datasets });
    dispatch({ type: 'SET_SCRIPTS', payload: scripts });
    dispatch({ type: 'SET_SELECTED_DATASET', payload: selectedDatasetId });
    dispatch({ type: 'SET_METADATA_DATA', payload: metadataData });
    dispatch({ type: 'SET_ACTIVE_TAB', payload: 'metadata' });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return <>{children}</>;
}

describe('PIS-F22 (ICDE#22) Lineage Write-Path, Upstream Dataset/Script Jump & 422 Cycle Alert UI', () => {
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

  it('jumps to upstream dataset in 4-node multi-hop DAG and opens ScriptView on script click while preserving #5 Compare/Stale/Re-derive and #18 locked vN badge', async () => {
    const project: Project = {
      id: 'syn-f22w-proj',
      name: 'SYN-F22W-DEMO',
      description: '[SYNTHETIC DEMO] Multi-hop write-path test',
      is_verified_synthetic_lineage_demo: false,
      dataset_count: 4,
      script_count: 2,
      conversation_count: 0,
      created_at: '2026-12-15T00:00:00Z',
      updated_at: '2026-12-15T00:00:00Z',
    };

    const rawV1 = buildSynDataset({
      id: 'syn-raw-v1',
      name: 'SYNTH_RAW_V1',
      version_name: 'v1.0',
    });
    const rawV2 = buildSynDataset({
      id: 'syn-raw-v2',
      name: 'SYNTH_RAW_V2',
      version_name: 'v2.0',
      parent_dataset_id: 'syn-raw-v1',
    });
    const fas = buildSynDataset({
      id: 'syn-fas',
      name: 'SYNTH_FAS',
      type: 'DERIVED',
      source_dataset_id: 'syn-raw-v2',
      script_id: 'syn-script-fas',
      is_stale: true,
      stale_reason: "Upstream source 'SYNTH_RAW_V1' has a newer lock version 'SYNTH_RAW_V2' (hop 1).",
    });
    const subgrp = buildSynDataset({
      id: 'syn-subgrp',
      name: 'SYNTH_SUBGRP',
      type: 'DERIVED',
      source_dataset_id: 'syn-fas',
      script_id: 'syn-script-subgrp',
      is_stale: true,
      stale_reason: "Upstream ancestor 'SYNTH_RAW_V1' has a newer lock version 'SYNTH_RAW_V2' via 'SYNTH_FAS' (hop 2).",
    });

    const scriptFas = buildSynScript({
      id: 'syn-script-fas',
      name: 'synth_build_fas',
      display_name: 'Build Synthetic FAS',
    });
    const scriptSub = buildSynScript({
      id: 'syn-script-subgrp',
      name: 'synth_build_subgrp',
      display_name: 'Build Synthetic Subgroup',
    });

    const nodesForFocus = (focusId: string): LineageGraphNode[] => [
      { id: rawV1.id, name: rawV1.name, type: 'RAW', is_focused: focusId === rawV1.id },
      { id: rawV2.id, name: rawV2.name, type: 'RAW', is_focused: focusId === rawV2.id },
      {
        id: fas.id,
        name: fas.name,
        type: 'DERIVED',
        is_focused: focusId === fas.id,
        is_stale: true,
        stale_reason: fas.stale_reason,
        script_id: scriptFas.id,
        script_name: 'synth_build_fas.py',
      },
      {
        id: subgrp.id,
        name: subgrp.name,
        type: 'DERIVED',
        is_focused: focusId === subgrp.id,
        is_stale: true,
        stale_reason: subgrp.stale_reason,
        script_id: scriptSub.id,
        script_name: 'synth_build_subgrp.py',
      },
    ];

    const edges: LineageGraphEdge[] = [
      {
        id: 'e-v1-v2',
        source_id: rawV1.id,
        target_id: rawV2.id,
        parent_name: rawV1.name,
        child_name: rawV2.name,
        relationship: 'version_of',
      },
      {
        id: 'e-v2-fas',
        source_id: rawV2.id,
        target_id: fas.id,
        parent_name: rawV2.name,
        child_name: fas.name,
        relationship: 'derived_from',
        script_id: scriptFas.id,
        script_name: 'synth_build_fas.py',
        script_display_name: scriptFas.display_name,
        script_revision_number: 1,
        script_code_sha256: SHA_LOCKED_V1,
      },
      {
        id: 'e-fas-sub',
        source_id: fas.id,
        target_id: subgrp.id,
        parent_name: fas.name,
        child_name: subgrp.name,
        relationship: 'derived_from',
        script_id: scriptSub.id,
        script_name: 'synth_build_subgrp.py',
        script_display_name: scriptSub.display_name,
        script_revision_number: 1,
        script_code_sha256: SHA_LOCKED_V1,
      },
    ];

    const getLineageSpy = vi
      .spyOn(api, 'getDatasetLineage')
      .mockImplementation(async (datasetId: string) => {
        const ds =
          [rawV1, rawV2, fas, subgrp].find((d) => d.id === datasetId) ?? fas;
        return {
          dataset: { id: ds.id, name: ds.name, type: ds.type },
          ancestors: [],
          descendants: [],
          nodes: nodesForFocus(ds.id),
          edges,
        };
      });

    vi.spyOn(api, 'listScriptRevisions').mockResolvedValue([]);

    await act(async () => {
      root?.render(
        <AppProvider>
          <WorkspaceHarness
            project={project}
            datasets={[rawV1, rawV2, fas, subgrp]}
            scripts={[scriptFas, scriptSub]}
            selectedDatasetId={subgrp.id}
            metadataData={{
              dataset: { id: subgrp.id, name: subgrp.name, type: 'DERIVED' },
              ancestors: [],
              descendants: [],
              nodes: nodesForFocus(subgrp.id),
              edges,
            }}
          >
            <Canvas />
          </WorkspaceHarness>
        </AppProvider>
      );
    });

    // 1. Readable upstream dataset name & #5 Stale/Re-derive & #18 Locked Script v1 badge are all present
    const jumpToFasBtn = container.querySelector(
      `[data-testid="jump-upstream-dataset-${fas.id}"]`
    ) as HTMLButtonElement | null;
    expect(jumpToFasBtn).not.toBeNull();
    expect(jumpToFasBtn?.textContent).toContain('SYNTH_FAS');
    expect(jumpToFasBtn?.textContent).toContain('DERIVED_FROM');
    expect(container.querySelector('[data-testid="meta-stale-badge"]')?.textContent).toContain(
      'Stale'
    );
    expect(container.querySelector('[data-testid="rederive-dataset-btn"]')).not.toBeNull();
    expect(
      container.querySelector('[data-testid="locked-script-revision-badge"]')?.textContent
    ).toBe('Locked Script: v1 · sha256:a1b2c3d4');

    // 2. Click upstream dataset SYNTH_FAS -> focuses SYNTH_FAS in LineageGraph & DatasetMetaPanel
    await act(async () => {
      jumpToFasBtn?.click();
    });
    expect(getLineageSpy).toHaveBeenCalledWith(
      fas.id,
      project.id,
      expect.any(AbortSignal)
    );
    expect(container.querySelector('h2')?.textContent).toBe('SYNTH_FAS');

    // Hop one more level upstream to SYNTH_RAW_V2 and verify #5 Compare Versions button is preserved!
    const jumpToRawV2Btn = container.querySelector(
      `[data-testid="jump-upstream-dataset-${rawV2.id}"]`
    ) as HTMLButtonElement | null;
    expect(jumpToRawV2Btn?.textContent).toContain('SYNTH_RAW_V2');
    await act(async () => {
      jumpToRawV2Btn?.click();
    });
    expect(container.querySelector('h2')?.textContent).toBe('SYNTH_RAW_V2');
    expect(container.querySelector('[data-testid="compare-versions-btn"]')).not.toBeNull();

    // Jump back to SYNTH_FAS via graph/API and click Transformation Script -> opens ScriptView!
    await act(async () => {
      const fasNodeTitle = Array.from(container.querySelectorAll('svg g')).find((g) =>
        g.textContent?.includes('SYNTH_FAS')
      );
      fasNodeTitle?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    expect(container.querySelector('h2')?.textContent).toBe('SYNTH_FAS');

    const jumpScriptBtn = container.querySelector(
      '[data-testid="jump-upstream-script-btn"]'
    ) as HTMLButtonElement | null;
    expect(jumpScriptBtn).not.toBeNull();
    expect(jumpScriptBtn?.textContent).toContain('Build Synthetic FAS');

    await act(async () => {
      jumpScriptBtn?.click();
    });

    // Canvas switched from MetadataView to ScriptView displaying synth_build_fas.py code!
    expect(container.textContent).toContain('synth_build_fas.py');
    expect(container.textContent).toContain('Version History');
    expect(container.textContent).toContain('def transform(df):');
  });

  it('executes one-click Unbind updating graph, renders 422 LINEAGE_CYCLE_DETECTED cycle path alert cleanly, and disables deleted script label', async () => {
    const project: Project = {
      id: 'syn-f22w-proj',
      name: 'SYN-F22W-WRITE',
      description: 'Write-path test project',
      is_verified_synthetic_lineage_demo: false,
      dataset_count: 3,
      script_count: 0,
      conversation_count: 0,
      created_at: '2026-12-15T00:00:00Z',
      updated_at: '2026-12-15T00:00:00Z',
    };

    const synA = buildSynDataset({ id: 'syn-a', name: 'SYN_A' });
    const synB = buildSynDataset({
      id: 'syn-b',
      name: 'SYN_B',
      parent_dataset_id: 'syn-a',
    });
    const synC = buildSynDataset({
      id: 'syn-c',
      name: 'SYN_C',
      type: 'DERIVED',
      source_dataset_id: 'syn-b',
      script_id: null,
    });

    // First verify deleted-script graceful fallback in DatasetMetaPanel while keeping locked v1 badge
    await act(async () => {
      root?.render(
        <DatasetMetaPanel
          dataset={synC}
          datasets={[synA, synB, synC]}
          scripts={[]}
          lineageEdges={[
            {
              id: 'e-b-c',
              source_id: synB.id,
              target_id: synC.id,
              parent_name: synB.name,
              child_name: synC.name,
              relationship: 'derived_from',
              script_id: null,
              script_revision_number: 1,
              script_code_sha256: SHA_LOCKED_V1,
            },
          ]}
        />
      );
    });
    expect(
      container.querySelector('[data-testid="upstream-script-deleted-label"]')?.textContent
    ).toContain('已删除');
    expect(container.querySelector('[data-testid="jump-upstream-script-btn"]')).toBeNull();
    expect(
      container.querySelector('[data-testid="locked-script-revision-badge"]')?.textContent
    ).toBe('Locked Script: v1 · sha256:a1b2c3d4');

    // Now render full MetadataView for one-click Unbind + 422 cycle alert verification
    const unboundSynB: Dataset = {
      ...synB,
      parent_dataset_id: null,
      type: 'RAW',
    };

    // Stub AppProvider's initial loadProjects before mounting WorkspaceHarness, then restore listProjects for refreshDatasets()
    let currentDatasetsState: Dataset[] = [synA, synB, synC];
    const updateRelSpy = vi
      .spyOn(api, 'updateDatasetRelationship')
      .mockImplementationOnce(async () => {
        currentDatasetsState = [synA, unboundSynB, synC];
        return unboundSynB;
      })
      .mockImplementationOnce(async () => {
        throw new ApiError(
          422,
          'LINEAGE_CYCLE_DETECTED: Detected lineage cycle: SYN_A -> SYN_B -> SYN_C -> SYN_A',
          {
            code: 'LINEAGE_CYCLE_DETECTED',
            details: {
              code: 'LINEAGE_CYCLE_DETECTED',
              cycle_path: [
                { dataset_id: 'syn-a', dataset_name: 'SYN_A' },
                { dataset_id: 'syn-b', dataset_name: 'SYN_B' },
                { dataset_id: 'syn-c', dataset_name: 'SYN_C' },
                { dataset_id: 'syn-a', dataset_name: 'SYN_A' },
              ],
              cycle_display: 'SYN_A -> SYN_B -> SYN_C -> SYN_A',
            },
          }
        );
      });

    vi.spyOn(api, 'listProjects')
      .mockRejectedValueOnce(new Error('skip initial boot switch'))
      .mockResolvedValue([project]);
    vi.spyOn(api, 'listDatasets').mockImplementation(async () => currentDatasetsState);
    vi.spyOn(api, 'listScripts').mockResolvedValue([]);
    vi.spyOn(api, 'listReferences').mockResolvedValue([]);
    vi.spyOn(api, 'getProjectTree').mockResolvedValue({
      project_id: project.id,
      project_name: project.name,
      studies: [],
    });
    vi.spyOn(api, 'listUnassignedAssets').mockResolvedValue({
      dataset_count: 0,
      script_count: 0,
      datasets: [],
      scripts: [],
    });
    vi.spyOn(api, 'getDatasetLineage').mockResolvedValue({
      dataset: { id: synB.id, name: synB.name, type: 'RAW' },
      ancestors: [],
      descendants: [],
      nodes: [{ id: synB.id, name: synB.name, type: 'RAW', is_focused: true }],
      edges: [],
    });

    await act(async () => {
      root?.render(
        <AppProvider>
          <WorkspaceHarness
            project={project}
            datasets={[synA, synB, synC]}
            scripts={[]}
            selectedDatasetId={synB.id}
            metadataData={{
              dataset: { id: synB.id, name: synB.name, type: 'RAW' },
              ancestors: [],
              descendants: [],
              nodes: [
                { id: synA.id, name: synA.name, type: 'RAW', is_focused: false },
                { id: synB.id, name: synB.name, type: 'RAW', is_focused: true },
              ],
              edges: [
                {
                  id: 'e-a-b',
                  source_id: synA.id,
                  target_id: synB.id,
                  parent_name: 'SYN_A',
                  child_name: 'SYN_B',
                  relationship: 'version_of',
                },
              ],
            }}
          >
            <MetadataView />
          </WorkspaceHarness>
        </AppProvider>
      );
    });

    // 1. Click One-Click Unbind ("解除绑定")
    const unbindBtn = container.querySelector(
      '[data-testid="unbind-relationship-btn"]'
    ) as HTMLButtonElement | null;
    expect(unbindBtn).not.toBeNull();
    await act(async () => {
      unbindBtn?.click();
    });

    expect(updateRelSpy).toHaveBeenNthCalledWith(
      1,
      synB.id,
      { project_id: project.id, relationship_type: 'none' },
      project.id,
      expect.any(AbortSignal)
    );
    expect(container.textContent).toContain('No upstream lineage');
    expect(container.querySelector('[data-testid="unbind-relationship-btn"]')).toBeNull();

    // 2. Open inline Rebind form ("绑定/重设上游关系") and trigger 422 LINEAGE_CYCLE_DETECTED
    const toggleRebindBtn = container.querySelector(
      '[data-testid="toggle-rebind-form-btn"]'
    ) as HTMLButtonElement | null;
    expect(toggleRebindBtn).not.toBeNull();
    await act(async () => {
      toggleRebindBtn?.click();
    });

    const sourceSelect = container.querySelector(
      '[data-testid="rebind-source-dataset-select"]'
    ) as HTMLSelectElement;
    // Candidate list excludes self (synB) and includes synA & synC
    const optionValues = Array.from(sourceSelect.options).map((o) => o.value);
    expect(optionValues).toContain('syn-a');
    expect(optionValues).toContain('syn-c');
    expect(optionValues).not.toContain('syn-b');

    await act(async () => {
      sourceSelect.value = 'syn-a';
      sourceSelect.dispatchEvent(new Event('change', { bubbles: true }));
    });

    const submitBtn = container.querySelector(
      '[data-testid="submit-rebind-relationship-btn"]'
    ) as HTMLButtonElement;
    await act(async () => {
      submitBtn.click();
    });

    const errBanner = container.querySelector('[data-testid="relationship-error-banner"]');
    expect(errBanner).not.toBeNull();
    expect(
      container.querySelector('[data-testid="relationship-error-code"]')?.textContent
    ).toBe('LINEAGE_CYCLE_DETECTED');
    expect(errBanner?.textContent).toContain(
      '检测到血缘环路：SYN_A → SYN_B → SYN_C → SYN_A'
    );
    // Node selection and graph remain intact!
    expect(container.querySelector('h2')?.textContent).toBe('SYN_B');
  });

  it('P1-2 & P2-1 regressions: clears relationshipLoading & scriptJumpLoading across A -> B -> settle -> A (without B op), preserves B spinner on A(T1)->B(T2), and locks verified SYN-LINEAGE-DEMO controls', async () => {
    const project: Project = {
      id: 'syn-f22w-race-proj',
      name: 'SYN-F22W-RACE',
      description: 'Ticket race test project',
      is_verified_synthetic_lineage_demo: false,
      dataset_count: 2,
      script_count: 0,
      conversation_count: 0,
      created_at: '2026-12-15T00:00:00Z',
      updated_at: '2026-12-15T00:00:00Z',
    };

    const synA = buildSynDataset({
      id: 'syn-race-a',
      name: 'SYN_RACE_A',
      project_id: project.id,
      type: 'DERIVED',
      source_dataset_id: 'syn-race-b',
      script_id: 'syn-uncached-script',
    });
    const synB = buildSynDataset({
      id: 'syn-race-b',
      name: 'SYN_RACE_B',
      project_id: project.id,
      parent_dataset_id: 'syn-race-a',
    });

    const edges: LineageGraphEdge[] = [
      {
        id: 'e-b-a',
        source_id: synB.id,
        target_id: synA.id,
        parent_name: synB.name,
        child_name: synA.name,
        relationship: 'derived_from',
        script_id: 'syn-uncached-script',
        script_name: 'syn_uncached_step.py',
        script_display_name: 'Uncached Synthetic Script',
      },
    ];
    const nodesFor = (focusId: string): LineageGraphNode[] => [
      { id: synA.id, name: synA.name, type: 'DERIVED', is_focused: focusId === synA.id },
      { id: synB.id, name: synB.name, type: 'RAW', is_focused: focusId === synB.id },
    ];

    let rejectRelT1OnA!: (err: unknown) => void;
    let resolveRelT2OnB!: (ds: Dataset) => void;
    let rejectScriptJumpOnA!: (err: unknown) => void;

    vi.spyOn(api, 'listProjects')
      .mockRejectedValueOnce(new Error('skip initial boot switch'))
      .mockResolvedValue([project]);
    vi.spyOn(api, 'listDatasets').mockResolvedValue([synA, synB]);
    vi.spyOn(api, 'listScripts').mockResolvedValue([]);
    vi.spyOn(api, 'listReferences').mockResolvedValue([]);
    vi.spyOn(api, 'getProjectTree').mockResolvedValue({
      project_id: project.id,
      project_name: project.name,
      studies: [],
    });
    vi.spyOn(api, 'listUnassignedAssets').mockResolvedValue({
      dataset_count: 0,
      script_count: 0,
      datasets: [],
      scripts: [],
    });
    vi.spyOn(api, 'getDatasetLineage').mockImplementation(async (datasetId: string) => {
      const ds = datasetId === synB.id ? synB : synA;
      return {
        dataset: { id: ds.id, name: ds.name, type: ds.type },
        ancestors: [],
        descendants: [],
        nodes: nodesFor(ds.id),
        edges,
      };
    });

    vi.spyOn(api, 'updateDatasetRelationship')
      .mockImplementationOnce(
        () =>
          new Promise<Dataset>((_, reject) => {
            rejectRelT1OnA = reject;
          })
      )
      .mockImplementationOnce(
        () =>
          new Promise<Dataset>((_, reject) => {
            rejectRelT1OnA = reject;
          })
      )
      .mockImplementationOnce(
        () =>
          new Promise<Dataset>((resolve) => {
            resolveRelT2OnB = resolve;
          })
      );

    vi.spyOn(api, 'getScript').mockImplementationOnce(
      () =>
        new Promise<Script>((_, reject) => {
          rejectScriptJumpOnA = reject;
        })
    );

    await act(async () => {
      root?.render(
        <AppProvider>
          <WorkspaceHarness
            project={project}
            datasets={[synA, synB]}
            scripts={[]}
            selectedDatasetId={synA.id}
            metadataData={{
              dataset: { id: synA.id, name: synA.name, type: 'DERIVED' },
              ancestors: [],
              descendants: [],
              nodes: nodesFor(synA.id),
              edges,
            }}
          >
            <MetadataView />
          </WorkspaceHarness>
        </AppProvider>
      );
    });

    // 1. Start Unbind (T1) AND Script Jump (J1) on SYN_RACE_A -> both show loading=true (disabled)
    const unbindOnA = container.querySelector(
      '[data-testid="unbind-relationship-btn"]'
    ) as HTMLButtonElement;
    const scriptBtnOnA = container.querySelector(
      '[data-testid="jump-upstream-script-btn"]'
    ) as HTMLButtonElement;
    expect(unbindOnA.disabled).toBe(false);
    expect(scriptBtnOnA.disabled).toBe(false);

    await act(async () => {
      unbindOnA.click();
      scriptBtnOnA.click();
    });
    expect(
      (container.querySelector('[data-testid="unbind-relationship-btn"]') as HTMLButtonElement)
        .disabled
    ).toBe(true);
    expect(
      (container.querySelector('[data-testid="jump-upstream-script-btn"]') as HTMLButtonElement)
        .disabled
    ).toBe(true);

    // 2. Switch selection SYN_RACE_A -> SYN_RACE_B without starting any operation on B
    const jumpToB = container.querySelector(
      `[data-testid="jump-upstream-dataset-${synB.id}"]`
    ) as HTMLButtonElement;
    await act(async () => {
      jumpToB.click();
    });
    expect(container.querySelector('h2')?.textContent).toBe('SYN_RACE_B');

    // Settle both T1 and J1 while on SYN_RACE_B
    await act(async () => {
      rejectRelT1OnA(
        new ApiError(422, 'LINEAGE_CYCLE_DETECTED: SYN_RACE_A -> SYN_RACE_A', {
          code: 'LINEAGE_CYCLE_DETECTED',
          details: { cycle_display: 'SYN_RACE_A -> SYN_RACE_A' },
        })
      );
      rejectScriptJumpOnA(new ApiError(500, 'Stale script fetch failure'));
    });
    expect(container.querySelector('[data-testid="relationship-error-banner"]')).toBeNull();

    // Switch back SYN_RACE_B -> SYN_RACE_A: BOTH relationshipLoading and scriptJumpLoading MUST be false!
    await act(async () => {
      const nodeA = Array.from(container.querySelectorAll('svg g')).find((g) =>
        g.textContent?.includes('SYN_RACE_A')
      );
      nodeA?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    expect(container.querySelector('h2')?.textContent).toBe('SYN_RACE_A');
    expect(container.querySelector('[data-testid="relationship-error-banner"]')).toBeNull();
    expect(
      (container.querySelector('[data-testid="unbind-relationship-btn"]') as HTMLButtonElement)
        .disabled
    ).toBe(false);
    expect(
      (container.querySelector('[data-testid="toggle-rebind-form-btn"]') as HTMLButtonElement)
        .disabled
    ).toBe(false);
    expect(
      (container.querySelector('[data-testid="jump-upstream-script-btn"]') as HTMLButtonElement)
        .disabled
    ).toBe(false);

    // 3. Interleaving A (T1) -> switch to B -> B starts T2 (pending) -> T1 settles -> B's T2 stays loading!
    await act(async () => {
      (
        container.querySelector('[data-testid="unbind-relationship-btn"]') as HTMLButtonElement
      ).click();
    });
    await act(async () => {
      (
        container.querySelector(
          `[data-testid="jump-upstream-dataset-${synB.id}"]`
        ) as HTMLButtonElement
      ).click();
    });
    expect(container.querySelector('h2')?.textContent).toBe('SYN_RACE_B');

    // Start T2 on B
    await act(async () => {
      (
        container.querySelector('[data-testid="unbind-relationship-btn"]') as HTMLButtonElement
      ).click();
    });
    expect(
      (container.querySelector('[data-testid="unbind-relationship-btn"]') as HTMLButtonElement)
        .disabled
    ).toBe(true);

    // Settle T1 from A -> B's T2 loading MUST remain true!
    await act(async () => {
      rejectRelT1OnA(new Error('Aborted T1 on A'));
    });
    expect(
      (container.querySelector('[data-testid="unbind-relationship-btn"]') as HTMLButtonElement)
        .disabled
    ).toBe(true);

    // Now settle T2 on B -> loading clears cleanly
    await act(async () => {
      resolveRelT2OnB({ ...synB, parent_dataset_id: null });
    });
    expect(
      (container.querySelector('[data-testid="toggle-rebind-form-btn"]') as HTMLButtonElement)
        .disabled
    ).toBe(false);

    // 4. P2-1 UI Governance: verified SYN-LINEAGE-DEMO disables Unbind/Rebind with clear read-only notice
    //    while keeping upstream dataset & script jump controls interactive
    const onUpdateSpy = vi.fn();
    const onJumpDsSpy = vi.fn();
    const onJumpScriptSpy = vi.fn();
    await act(async () => {
      root?.render(
        <DatasetMetaPanel
          dataset={synA}
          datasets={[synA, synB]}
          scripts={[]}
          lineageNodes={nodesFor(synA.id)}
          lineageEdges={edges}
          isReadOnlyDemoProject={true}
          onUpdateRelationship={onUpdateSpy}
          onJumpToDataset={onJumpDsSpy}
          onJumpToScript={onJumpScriptSpy}
        />
      );
    });

    expect(
      container.querySelector('[data-testid="demo-project-readonly-hint"]')?.textContent
    ).toContain('SYN-LINEAGE-DEMO');
    expect(
      (container.querySelector('[data-testid="unbind-relationship-btn"]') as HTMLButtonElement)
        .disabled
    ).toBe(true);
    expect(
      (container.querySelector('[data-testid="toggle-rebind-form-btn"]') as HTMLButtonElement)
        .disabled
    ).toBe(true);
    expect(
      (
        container.querySelector(
          `[data-testid="jump-upstream-dataset-${synB.id}"]`
        ) as HTMLButtonElement
      ).disabled
    ).toBe(false);
    expect(
      (container.querySelector('[data-testid="jump-upstream-script-btn"]') as HTMLButtonElement)
        .disabled
    ).toBe(false);
  });
});
