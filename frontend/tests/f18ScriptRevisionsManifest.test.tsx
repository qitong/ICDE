import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { DatasetMetaPanel } from '../src/components/lineage/DatasetMetaPanel';
import { ExportBar } from '../src/components/workspace/ExportBar';
import { ScriptView } from '../src/components/workspace/ScriptView';
import { AppProvider, useApp } from '../src/contexts/AppContext';
import type {
  Dataset,
  Script,
  ScriptRevisionDiffResponse,
  ScriptRevisionSummary,
  ScriptRollbackResponse,
} from '../src/types';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const SHA_V1 = 'a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90';
const SHA_V2 = '8f3a1c2b9d0e1f2a3b4c5d6e7f8091a28f3a1c2b9d0e1f2a3b4c5d6e7f8091a2';

const CODE_V1 = `import pandas as pd

def transform(df: pd.DataFrame) -> pd.DataFrame:
    return df[df["RANDFL"] == "Y"].copy()
`;

const CODE_V2 = `import pandas as pd

def transform(df: pd.DataFrame) -> pd.DataFrame:
    return df[(df["RANDFL"] == "Y") & (df["AGE"] >= 50)].copy()
`;

function buildSynScript(overrides: Partial<Script> = {}): Script {
  return {
    id: 'syn-script-fas',
    project_id: 'syn-proj-f18',
    name: 'syn_derive_fas',
    display_name: 'Derive Synthetic FAS',
    description: '100% synthetic FAS cohort script',
    code: CODE_V2,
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
    code_sha256: SHA_V2,
    parent_script_id: null,
    created_at: '2026-12-14T09:00:00Z',
    updated_at: '2026-12-14T09:05:00Z',
    ...overrides,
  };
}

function buildSynDataset(overrides: Partial<Dataset> = {}): Dataset {
  return {
    id: 'syn-ds-fas',
    name: 'SYNTH_FAS',
    description: 'Derived synthetic FAS dataset',
    type: 'DERIVED',
    file_count: 1,
    total_size: 256,
    row_count: 54,
    column_count: 8,
    parent_dataset_id: null,
    crf_version: null,
    source_dataset_id: 'syn-ds-raw',
    script_id: 'syn-script-fas',
    patient_id_column: 'SUBJID',
    is_stale: false,
    stale_reason: null,
    is_manual: false,
    project_id: 'syn-proj-f18',
    study_name: 'SYN-STUDY-F18',
    version_name: 'v1.0',
    created_at: '2026-12-14T09:02:00Z',
    updated_at: '2026-12-14T09:02:00Z',
    ...overrides,
  };
}

function WorkspaceInitializer({
  projectId,
  scripts,
  selectedScriptId,
  datasets,
  children,
}: {
  projectId: string | null;
  scripts: Script[];
  selectedScriptId: string | null;
  datasets: Dataset[];
  children: React.ReactNode;
}) {
  const { state, dispatch, projectEpochCoordinator } = useApp();
  React.useEffect(() => {
    projectEpochCoordinator.syncProjectId(projectId);
    dispatch({ type: 'SET_CURRENT_PROJECT', payload: projectId });
    dispatch({ type: 'SET_SCRIPTS', payload: scripts });
    dispatch({ type: 'SET_SELECTED_SCRIPT', payload: selectedScriptId });
    dispatch({ type: 'SET_DATASETS', payload: datasets });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);
  React.useEffect(() => {
    if (selectedScriptId && state.selectedScriptId !== selectedScriptId && state.scripts.length > 0) {
      dispatch({ type: 'SET_SELECTED_SCRIPT', payload: selectedScriptId });
    }
  }, [dispatch, selectedScriptId, state.scripts.length, state.selectedScriptId]);
  return <>{children}</>;
}

async function flushAsyncUi(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

describe('PIS-F18 (ICDE#18) ScriptHistoryDrawer Diff/Rollback, Locked Badge & ExportBar Suite', () => {
  let container: HTMLDivElement;
  let root: Root | null;

  beforeEach(() => {
    localStorage.clear();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    if (root) {
      await act(async () => {
        root?.unmount();
      });
      root = null;
    }
    container.remove();
  });

  it('opens Version History drawer in ScriptView, renders v1 -> v2 highlighted Myers diff, and appends v3 on one-click Rollback', async () => {
    let revisionsState: ScriptRevisionSummary[] = [
      {
        id: 'syn-rev-2',
        script_id: 'syn-script-fas',
        project_id: 'syn-proj-f18',
        revision_number: 2,
        code_sha256: SHA_V2,
        line_count: 4,
        byte_length: CODE_V2.length,
        change_kind: 'edit',
        source_revision_number: null,
        is_current: true,
        locked_datasets: [],
        created_at: '2026-12-14T09:05:00Z',
      },
      {
        id: 'syn-rev-1',
        script_id: 'syn-script-fas',
        project_id: 'syn-proj-f18',
        revision_number: 1,
        code_sha256: SHA_V1,
        line_count: 4,
        byte_length: CODE_V1.length,
        change_kind: 'initial',
        source_revision_number: null,
        is_current: false,
        locked_datasets: [
          {
            dataset_id: 'syn-ds-fas',
            dataset_name: 'SYNTH_FAS',
            lineage_id: 'syn-lin-1',
            locked_at: '2026-12-14T09:02:00Z',
          },
        ],
        created_at: '2026-12-14T09:00:00Z',
      },
    ];

    const diffV1ToV2: ScriptRevisionDiffResponse = {
      script_id: 'syn-script-fas',
      project_id: 'syn-proj-f18',
      from_revision: 1,
      to_revision: 2,
      from_sha256: SHA_V1,
      to_sha256: SHA_V2,
      added_lines: 1,
      removed_lines: 1,
      unchanged_lines: 3,
      lines: [
        { tag: 'equal', old_line_no: 1, new_line_no: 1, content: 'import pandas as pd' },
        { tag: 'equal', old_line_no: 2, new_line_no: 2, content: '' },
        {
          tag: 'equal',
          old_line_no: 3,
          new_line_no: 3,
          content: 'def transform(df: pd.DataFrame) -> pd.DataFrame:',
        },
        {
          tag: 'delete',
          old_line_no: 4,
          new_line_no: null,
          content: '    return df[df["RANDFL"] == "Y"].copy()',
        },
        {
          tag: 'insert',
          old_line_no: null,
          new_line_no: 4,
          content: '    return df[(df["RANDFL"] == "Y") & (df["AGE"] >= 50)].copy()',
        },
      ],
    };

    const diffV2ToV3: ScriptRevisionDiffResponse = {
      script_id: 'syn-script-fas',
      project_id: 'syn-proj-f18',
      from_revision: 2,
      to_revision: 3,
      from_sha256: SHA_V2,
      to_sha256: SHA_V1,
      added_lines: 1,
      removed_lines: 1,
      unchanged_lines: 3,
      lines: [
        { tag: 'equal', old_line_no: 1, new_line_no: 1, content: 'import pandas as pd' },
        { tag: 'equal', old_line_no: 2, new_line_no: 2, content: '' },
        {
          tag: 'equal',
          old_line_no: 3,
          new_line_no: 3,
          content: 'def transform(df: pd.DataFrame) -> pd.DataFrame:',
        },
        {
          tag: 'delete',
          old_line_no: 4,
          new_line_no: null,
          content: '    return df[(df["RANDFL"] == "Y") & (df["AGE"] >= 50)].copy()',
        },
        {
          tag: 'insert',
          old_line_no: null,
          new_line_no: 4,
          content: '    return df[df["RANDFL"] == "Y"].copy()',
        },
      ],
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? 'GET').toUpperCase();

      if (url.includes('/api/scripts/syn-script-fas/revisions/1/rollback') && method === 'POST') {
        const rolledScript = buildSynScript({
          code: CODE_V1,
          current_revision_number: 3,
          code_sha256: SHA_V1,
        });
        revisionsState = [
          {
            id: 'syn-rev-3',
            script_id: 'syn-script-fas',
            project_id: 'syn-proj-f18',
            revision_number: 3,
            code_sha256: SHA_V1,
            line_count: 4,
            byte_length: CODE_V1.length,
            change_kind: 'rollback',
            source_revision_number: 1,
            is_current: true,
            locked_datasets: [],
            created_at: '2026-12-14T09:10:00Z',
          },
          ...revisionsState.map((r) => ({ ...r, is_current: false })),
        ];
        const payload: ScriptRollbackResponse = {
          script: rolledScript,
          revision: {
            ...revisionsState[0],
            code: CODE_V1,
          },
          revision_number: 3,
          code_sha256: SHA_V1,
          change_kind: 'rollback',
          source_revision_number: 1,
        };
        return new Response(JSON.stringify(payload), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }

      if (url.includes('/api/scripts/syn-script-fas/revisions/diff')) {
        const payload = url.includes('to_revision=3') ? diffV2ToV3 : diffV1ToV2;
        return new Response(JSON.stringify(payload), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }

      if (url.includes('/api/scripts/syn-script-fas/revisions')) {
        return new Response(JSON.stringify(revisionsState), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }

      if (url.endsWith('/api/projects')) {
        return new Response(
          JSON.stringify([
            {
              id: 'syn-proj-f18',
              name: 'SYN-REPRO-F18',
              description: 'SYN study',
              created_at: '2026-12-14T09:00:00Z',
              updated_at: '2026-12-14T09:00:00Z',
            },
          ]),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      if (url.includes('/api/projects/unassigned')) {
        return new Response(
          JSON.stringify({ dataset_count: 0, script_count: 0, datasets: [], scripts: [] }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      if (url.includes('/api/projects/syn-proj-f18/tree')) {
        return new Response(
          JSON.stringify({ project_id: 'syn-proj-f18', project_name: 'SYN-REPRO-F18', studies: [] }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      if (url.includes('/api/scripts?')) {
        return new Response(JSON.stringify([buildSynScript()]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }

      if (url.includes('/api/datasets?')) {
        return new Response(
          JSON.stringify([buildSynDataset({ id: 'syn-ds-raw', name: 'SYN_DM_RAW', type: 'RAW' })]),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    vi.stubGlobal('fetch', fetchMock);

    await act(async () => {
      root?.render(
        <AppProvider>
          <WorkspaceInitializer
            projectId="syn-proj-f18"
            scripts={[buildSynScript()]}
            selectedScriptId="syn-script-fas"
            datasets={[buildSynDataset({ id: 'syn-ds-raw', name: 'SYN_DM_RAW', type: 'RAW' })]}
          >
            <ScriptView />
          </WorkspaceInitializer>
        </AppProvider>
      );
    });
    await flushAsyncUi();

    const revBadge = () =>
      container.querySelector('[data-testid="script-current-revision-badge"]');
    expect(revBadge()?.textContent).toContain('v2 · sha256:8f3a1c2b');

    // Open Version History drawer
    const historyBtn = container.querySelector(
      '[data-testid="script-version-history-btn"]'
    ) as HTMLButtonElement;
    expect(historyBtn).not.toBeNull();
    await act(async () => {
      historyBtn.click();
    });
    await flushAsyncUi();

    const drawer = container.querySelector('[data-testid="script-history-drawer"]');
    expect(drawer).not.toBeNull();
    expect(
      container.querySelector('[data-testid="locked-dataset-badge-v1-SYNTH_FAS"]')?.textContent
    ).toContain('Locked: SYNTH_FAS');
    expect(container.querySelector('[data-testid="diff-stats-summary"]')?.textContent).toBe(
      '+1 / -1 · 3 unchanged'
    );

    const deleteRows = container.querySelectorAll('[data-diff-tag="delete"]');
    const insertRows = container.querySelectorAll('[data-diff-tag="insert"]');
    expect(deleteRows.length).toBe(1);
    expect(insertRows.length).toBe(1);
    expect(deleteRows[0].textContent).toContain('df["RANDFL"] == "Y"');
    expect(insertRows[0].textContent).toContain('df["AGE"] >= 50');

    // Click one-click Rollback on v1 -> appends v3, updates editor textarea, resets button state
    const rollbackBtn = container.querySelector(
      '[data-testid="rollback-to-v1"]'
    ) as HTMLButtonElement;
    expect(rollbackBtn.disabled).toBe(false);
    await act(async () => {
      rollbackBtn.click();
    });
    await flushAsyncUi();

    const v3Item = container.querySelector('[data-testid="revision-item-v3"]');
    expect(v3Item).not.toBeNull();
    expect(v3Item?.textContent).toContain('rollback from v1');
    expect(revBadge()?.textContent).toContain('v3 · sha256:a1b2c3d4');

    const editorTextarea = container.querySelector('textarea') as HTMLTextAreaElement;
    expect(editorTextarea.value).toBe(CODE_V1);

    const rollbackBtnAfter = container.querySelector(
      '[data-testid="rollback-to-v1"]'
    ) as HTMLButtonElement;
    expect(rollbackBtnAfter.disabled).toBe(false);
    expect(rollbackBtnAfter.textContent).toContain('Rollback');
  });

  it('displays locked historical script revision & short SHA-256 in DatasetMetaPanel', async () => {
    const derivedDs = buildSynDataset();
    await act(async () => {
      root?.render(
        <DatasetMetaPanel
          dataset={derivedDs}
          datasets={[
            buildSynDataset({ id: 'syn-ds-raw', name: 'SYN_DM_RAW', type: 'RAW' }),
            derivedDs,
          ]}
          scripts={[buildSynScript()]}
          lineageEdges={[
            {
              id: 'edge:syn-ds-raw:syn-ds-fas:derived_from',
              source_id: 'syn-ds-raw',
              target_id: 'syn-ds-fas',
              relationship: 'derived_from',
              script_id: 'syn-script-fas',
              script_name: 'syn_derive_fas.py',
              script_revision_number: 1,
              script_code_sha256: SHA_V1,
            },
          ]}
        />
      );
    });

    const badge = container.querySelector('[data-testid="locked-script-revision-badge"]');
    expect(badge?.textContent).toBe('Locked Script: v1 · sha256:a1b2c3d4');
  });

  it('disables ExportBar when no project is selected and downloads manifest.json for active project', async () => {
    const createObjectUrlSpy = vi.fn(() => 'blob:syn-manifest-url');
    const revokeObjectUrlSpy = vi.fn();
    Object.defineProperty(URL, 'createObjectURL', {
      configurable: true,
      writable: true,
      value: createObjectUrlSpy,
    });
    Object.defineProperty(URL, 'revokeObjectURL', {
      configurable: true,
      writable: true,
      value: revokeObjectUrlSpy,
    });
    const anchorClickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(() => {});

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/api/projects/syn-proj-f18/lineage-manifest')) {
        return new Response(
          JSON.stringify({
            schema_version: '1.0',
            manifest_kind: 'icde_zero_free_text_lineage_manifest',
            project_id: 'syn-proj-f18',
          }),
          {
            status: 200,
            headers: {
              'Content-Type': 'application/json; charset=utf-8',
              'Content-Disposition':
                'attachment; filename="icde-lineage-manifest-syn-proj-f18.json"',
            },
          }
        );
      }
      return new Response('[]', { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);

    // 1. No active project -> button disabled with hint
    await act(async () => {
      root?.render(
        <AppProvider>
          <WorkspaceInitializer
            projectId={null}
            scripts={[]}
            selectedScriptId={null}
            datasets={[]}
          >
            <ExportBar />
          </WorkspaceInitializer>
        </AppProvider>
      );
    });
    await flushAsyncUi();

    const disabledBtn = container.querySelector(
      '[data-testid="export-lineage-manifest-btn"]'
    ) as HTMLButtonElement;
    expect(disabledBtn.disabled).toBe(true);
    expect(
      container.querySelector('[data-testid="export-bar-no-project-hint"]')?.textContent
    ).toContain('Select a project workspace');

    // 2. Active project -> downloads manifest.json cleanly
    await act(async () => {
      root?.render(
        <AppProvider>
          <WorkspaceInitializer
            projectId="syn-proj-f18"
            scripts={[]}
            selectedScriptId={null}
            datasets={[]}
          >
            <ExportBar />
          </WorkspaceInitializer>
        </AppProvider>
      );
    });
    await flushAsyncUi();

    const activeBtn = container.querySelector(
      '[data-testid="export-lineage-manifest-btn"]'
    ) as HTMLButtonElement;
    expect(activeBtn.disabled).toBe(false);

    await act(async () => {
      activeBtn.click();
    });
    await flushAsyncUi();

    expect(createObjectUrlSpy).toHaveBeenCalledTimes(1);
    expect(anchorClickSpy).toHaveBeenCalledTimes(1);
    expect(revokeObjectUrlSpy).toHaveBeenCalledTimes(1);
    expect(
      container.querySelector('[data-testid="export-bar-success"]')?.textContent
    ).toContain('Downloaded icde-lineage-manifest-syn-proj-f18.json');
    expect(activeBtn.disabled).toBe(false);
  });
});
