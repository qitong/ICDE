import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { DatasetMetaPanel } from '../src/components/lineage/DatasetMetaPanel';
import { ExportBar } from '../src/components/workspace/ExportBar';
import { ScriptView } from '../src/components/workspace/ScriptView';
import { AppProvider, useApp } from '../src/contexts/AppContext';
import { api } from '../src/services/api';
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

  it.each(['script', 'project'] as const)(
    'SYN-P0-1: ignores a delayed Run result after switching %s',
    async (switchKind) => {
    const scriptA = buildSynScript({ id: 'syn-script-a', name: 'syn_script_a' });
    const scriptB = buildSynScript({
      id: 'syn-script-b',
      name: 'syn_script_b',
      project_id: switchKind === 'project' ? 'syn-proj-p0-1-b' : 'syn-proj-f18',
    });
    const raw = buildSynDataset({
      id: 'syn-ds-raw',
      name: 'SYN-P0-1-RAW',
      type: 'RAW',
      source_dataset_id: null,
      script_id: null,
    });
    let resolveDerive: (dataset: Dataset) => void = () => {};
    const derive = vi.spyOn(api, 'deriveDataset').mockImplementation(
      () => new Promise<Dataset>((resolve) => { resolveDerive = resolve; })
    );
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const body = url.endsWith('/api/projects')
        ? [{ id: 'syn-proj-f18', name: 'SYN-P0-1', created_at: '2026-12-14T09:00:00Z', updated_at: '2026-12-14T09:00:00Z' }]
        : url.includes('/api/projects/unassigned')
          ? { dataset_count: 0, script_count: 0, datasets: [], scripts: [] }
          : url.includes('/tree')
            ? { project_id: 'syn-proj-f18', project_name: 'SYN-P0-1', studies: [] }
            : url.includes('/api/scripts?')
              ? [scriptA, scriptB]
              : url.includes('/api/datasets?')
                ? [raw]
                : [];
      return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }));

    function RunSwitcher() {
      const { dispatch, projectEpochCoordinator } = useApp();
      return <>
        <button type="button" data-testid="syn-select-script-a" onClick={() => dispatch({ type: 'SET_SELECTED_SCRIPT', payload: scriptA.id })}>Select A</button>
        <button type="button" data-testid="syn-switch-script" onClick={() => {
          if (switchKind === 'project') {
            projectEpochCoordinator.syncProjectId('syn-proj-p0-1-b');
            dispatch({ type: 'SET_CURRENT_PROJECT', payload: 'syn-proj-p0-1-b' });
            dispatch({ type: 'SET_SCRIPTS', payload: [scriptB] });
            dispatch({ type: 'SET_DATASETS', payload: [raw] });
          }
          dispatch({ type: 'SET_SELECTED_SCRIPT', payload: scriptB.id });
        }}>Switch</button>
        <ScriptView />
      </>;
    }
    await act(async () => {
      root?.render(<AppProvider><WorkspaceInitializer projectId="syn-proj-f18" scripts={[scriptA, scriptB]} selectedScriptId={null} datasets={[raw]}><RunSwitcher /></WorkspaceInitializer></AppProvider>);
    });
    await flushAsyncUi();
    await act(async () => {
      (container.querySelector('[data-testid="syn-select-script-a"]') as HTMLButtonElement).click();
    });
    const runButton = container.querySelector('[title="Execute transformation in isolated subprocess and persist derived dataset"]') as HTMLButtonElement;
    expect(runButton.disabled).toBe(false);
    await act(async () => { runButton.click(); });
    expect(derive).toHaveBeenCalledWith(raw.id, expect.objectContaining({ script_id: scriptA.id }), 'syn-proj-f18');
    await act(async () => {
      (container.querySelector('[data-testid="syn-switch-script"]') as HTMLButtonElement).click();
    });
    await act(async () => { resolveDerive(buildSynDataset({ id: 'syn-p0-1-result' })); });
    await flushAsyncUi();
    expect(container.textContent).toContain('syn_script_b');
    expect(container.textContent).not.toContain('Created derived dataset');
    expect(container.textContent).not.toContain('Open Derived Dataset');
    }
  );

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
            project_id: '11111111-2222-5333-8444-555555555555',
          }),
          {
            status: 200,
            headers: {
              'Content-Type': 'application/json; charset=utf-8',
              'Content-Disposition':
                'attachment; filename="icde-lineage-manifest-11111111-2222-5333-8444-555555555555.json"',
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
    ).toContain(
      'Downloaded icde-lineage-manifest-11111111-2222-5333-8444-555555555555.json'
    );
    expect(activeBtn.disabled).toBe(false);
  });

  it('P2-2 regression: delayed Save completion from Script A never clears Script B active Save spinner', async () => {
    const scriptA = buildSynScript({
      id: 'syn-script-a',
      name: 'syn_script_a',
      code: CODE_V1,
    });
    const scriptB = buildSynScript({
      id: 'syn-script-b',
      name: 'syn_script_b',
      code: CODE_V2,
    });

    let resolveSaveA!: () => void;
    let resolveSaveB!: () => void;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? 'GET').toUpperCase();

      if (url.includes('/api/scripts/syn-script-a') && method === 'PUT') {
        await new Promise<void>((resolve) => {
          resolveSaveA = resolve;
        });
        return new Response(
          JSON.stringify({ ...scriptA, code: CODE_V1 + '# edited A\n', current_revision_number: 2 }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/api/scripts/syn-script-b') && method === 'PUT') {
        await new Promise<void>((resolve) => {
          resolveSaveB = resolve;
        });
        return new Response(
          JSON.stringify({ ...scriptB, code: CODE_V2 + '# edited B\n', current_revision_number: 3 }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.endsWith('/api/projects')) {
        return new Response(
          JSON.stringify([
            {
              id: 'syn-proj-f18',
              name: 'SYN-REPRO-F18',
              description: null,
              created_at: '2026-12-14T09:00:00Z',
              updated_at: '2026-12-14T09:00:00Z',
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/api/projects/unassigned')) {
        return new Response(
          JSON.stringify({ dataset_count: 0, script_count: 0, datasets: [], scripts: [] }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/api/projects/syn-proj-f18/tree')) {
        return new Response(
          JSON.stringify({ project_id: 'syn-proj-f18', project_name: 'SYN-REPRO-F18', studies: [] }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/api/scripts?')) {
        return new Response(JSON.stringify([scriptA, scriptB]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response('[]', { status: 200, headers: { 'Content-Type': 'application/json' } });
    });
    vi.stubGlobal('fetch', fetchMock);

    function ScriptSwitcherHarness({ activeScriptId }: { activeScriptId: string }) {
      const { dispatch } = useApp();
      React.useEffect(() => {
        dispatch({ type: 'SET_SELECTED_SCRIPT', payload: activeScriptId });
      }, [activeScriptId, dispatch]);
      return <ScriptView />;
    }

    await act(async () => {
      root?.render(
        <AppProvider>
          <WorkspaceInitializer
            projectId="syn-proj-f18"
            scripts={[scriptA, scriptB]}
            selectedScriptId="syn-script-a"
            datasets={[]}
          >
            <ScriptSwitcherHarness activeScriptId="syn-script-a" />
          </WorkspaceInitializer>
        </AppProvider>
      );
    });
    await flushAsyncUi();

    const setTextareaValue = (textarea: HTMLTextAreaElement, nextVal: string) => {
      const nativeSetter = Object.getOwnPropertyDescriptor(
        window.HTMLTextAreaElement.prototype,
        'value'
      )?.set;
      nativeSetter?.call(textarea, nextVal);
      textarea.dispatchEvent(new Event('input', { bubbles: true }));
      textarea.dispatchEvent(new Event('change', { bubbles: true }));
    };

    // 1. Edit Script A and trigger delayed Save A
    const textareaA = container.querySelector('textarea') as HTMLTextAreaElement;
    await act(async () => {
      setTextareaValue(textareaA, CODE_V1 + '# edited A\n');
    });
    const saveBtn = () => container.querySelector('[data-testid="script-save-btn"]') as HTMLButtonElement;
    expect(saveBtn().disabled).toBe(false);

    await act(async () => {
      saveBtn().click();
    });
    expect(saveBtn().textContent).toContain('Saving...');
    expect(saveBtn().disabled).toBe(true);

    // 2. Switch to Script B while Save A is still pending
    await act(async () => {
      root?.render(
        <AppProvider>
          <WorkspaceInitializer
            projectId="syn-proj-f18"
            scripts={[scriptA, scriptB]}
            selectedScriptId="syn-script-b"
            datasets={[]}
          >
            <ScriptSwitcherHarness activeScriptId="syn-script-b" />
          </WorkspaceInitializer>
        </AppProvider>
      );
    });
    // Wait: keep the SAME AppProvider instance so Save A's closure stays mounted in the same ScriptView!
    // Let's verify using an in-tree toggle button inside a single AppProvider mount:
    await act(async () => {
      resolveSaveA?.();
    });
    await flushAsyncUi();

    // Now exercise the exact single-mount ScriptView switch A -> B -> Save B -> resolve Save A!
    function SingleMountScriptToggle() {
      const { state, dispatch } = useApp();
      return (
        <div>
          <span data-testid="active-script-id">{state.selectedScriptId ?? ''}</span>
          <button
            type="button"
            data-testid="switch-to-script-b"
            onClick={() => dispatch({ type: 'SET_SELECTED_SCRIPT', payload: 'syn-script-b' })}
          >
            Switch B
          </button>
          <ScriptView />
        </div>
      );
    }

    await act(async () => {
      root?.render(
        <AppProvider>
          <WorkspaceInitializer
            projectId="syn-proj-f18"
            scripts={[scriptA, scriptB]}
            selectedScriptId={null}
            datasets={[]}
          >
            <SingleMountScriptToggle />
          </WorkspaceInitializer>
        </AppProvider>
      );
    });
    await flushAsyncUi();

    // Explicitly select Script A after initial loadProjects settles
    function SelectScriptAButton() {
      const { dispatch } = useApp();
      return (
        <button
          type="button"
          data-testid="select-script-a"
          onClick={() => dispatch({ type: 'SET_SELECTED_SCRIPT', payload: 'syn-script-a' })}
        >
          Select A
        </button>
      );
    }

    await act(async () => {
      root?.render(
        <AppProvider>
          <WorkspaceInitializer
            projectId="syn-proj-f18"
            scripts={[scriptA, scriptB]}
            selectedScriptId={null}
            datasets={[]}
          >
            <SelectScriptAButton />
            <SingleMountScriptToggle />
          </WorkspaceInitializer>
        </AppProvider>
      );
    });
    await flushAsyncUi();
    await act(async () => {
      (container.querySelector('[data-testid="select-script-a"]') as HTMLButtonElement).click();
    });
    expect(container.querySelector('[data-testid="active-script-id"]')?.textContent).toBe(
      'syn-script-a'
    );

    // Start delayed Save on Script A
    const ta1 = container.querySelector('textarea') as HTMLTextAreaElement;
    await act(async () => {
      setTextareaValue(ta1, CODE_V1 + '# edited A2\n');
    });
    await act(async () => {
      saveBtn().click();
    });
    expect(saveBtn().textContent).toContain('Saving...');

    // Switch to Script B in the same mounted ScriptView
    await act(async () => {
      (container.querySelector('[data-testid="switch-to-script-b"]') as HTMLButtonElement).click();
    });
    expect(saveBtn().textContent).toBe('Save');

    // Edit Script B and start delayed Save on Script B
    const ta2 = container.querySelector('textarea') as HTMLTextAreaElement;
    await act(async () => {
      setTextareaValue(ta2, CODE_V2 + '# edited B\n');
    });
    await act(async () => {
      saveBtn().click();
    });
    expect(saveBtn().textContent).toContain('Saving...');
    expect(saveBtn().disabled).toBe(true);

    // Resolve Script A's delayed Save -> Script B MUST remain in Saving... state!
    await act(async () => {
      resolveSaveA();
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(saveBtn().textContent).toContain('Saving...');
    expect(saveBtn().disabled).toBe(true);

    // Now resolve Script B's Save -> cleanly resets to Save
    await act(async () => {
      resolveSaveB();
    });
    await flushAsyncUi();
    expect(saveBtn().textContent).toBe('Save');
  });

  it('P2-3 regression: delayed ExportBar completion from Project A never clears Project B active Export spinner', async () => {
    const createObjectUrlSpy = vi.fn(() => 'blob:syn-manifest-url');
    Object.defineProperty(URL, 'createObjectURL', {
      configurable: true,
      writable: true,
      value: createObjectUrlSpy,
    });
    Object.defineProperty(URL, 'revokeObjectURL', {
      configurable: true,
      writable: true,
      value: vi.fn(),
    });
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

    let resolveExportA!: () => void;
    let resolveExportB!: () => void;

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/api/projects/syn-proj-a/lineage-manifest')) {
        await new Promise<void>((resolve) => {
          resolveExportA = resolve;
        });
        return new Response('{"schema_version":"1.0"}', {
          status: 200,
          headers: {
            'Content-Disposition':
              'attachment; filename="icde-lineage-manifest-aaaaaaaa-aaaa-5aaa-8aaa-aaaaaaaaaaaa.json"',
          },
        });
      }
      if (url.includes('/api/projects/syn-proj-b/lineage-manifest')) {
        await new Promise<void>((resolve) => {
          resolveExportB = resolve;
        });
        return new Response('{"schema_version":"1.0"}', {
          status: 200,
          headers: {
            'Content-Disposition':
              'attachment; filename="icde-lineage-manifest-bbbbbbbb-bbbb-5bbb-8bbb-bbbbbbbbbbbb.json"',
          },
        });
      }
      if (url.endsWith('/api/projects')) {
        return new Response(
          JSON.stringify([
            {
              id: 'syn-proj-a',
              name: 'SYN-PROJ-A',
              description: null,
              created_at: '2026-12-14T09:00:00Z',
              updated_at: '2026-12-14T09:00:00Z',
            },
            {
              id: 'syn-proj-b',
              name: 'SYN-PROJ-B',
              description: null,
              created_at: '2026-12-14T09:01:00Z',
              updated_at: '2026-12-14T09:01:00Z',
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/api/projects/unassigned')) {
        return new Response(
          JSON.stringify({ dataset_count: 0, script_count: 0, datasets: [], scripts: [] }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/tree')) {
        return new Response(
          JSON.stringify({ project_id: 'syn-proj-a', project_name: 'SYN-PROJ-A', studies: [] }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return new Response('[]', { status: 200, headers: { 'Content-Type': 'application/json' } });
    });
    vi.stubGlobal('fetch', fetchMock);

    function ProjectExportToggle() {
      const { dispatch, projectEpochCoordinator } = useApp();
      return (
        <div>
          <button
            type="button"
            data-testid="switch-to-proj-b"
            onClick={() => {
              projectEpochCoordinator.advanceEpoch('syn-proj-b');
              dispatch({ type: 'SET_CURRENT_PROJECT', payload: 'syn-proj-b' });
            }}
          >
            Switch Project B
          </button>
          <ExportBar />
        </div>
      );
    }

    await act(async () => {
      root?.render(
        <AppProvider>
          <WorkspaceInitializer
            projectId="syn-proj-a"
            scripts={[]}
            selectedScriptId={null}
            datasets={[]}
          >
            <ProjectExportToggle />
          </WorkspaceInitializer>
        </AppProvider>
      );
    });
    await flushAsyncUi();

    const exportBtn = () =>
      container.querySelector('[data-testid="export-lineage-manifest-btn"]') as HTMLButtonElement;

    // 1. Start delayed export on Project A
    await act(async () => {
      exportBtn().click();
    });
    expect(exportBtn().textContent).toContain('Exporting...');
    expect(exportBtn().disabled).toBe(true);

    // 2. Switch to Project B and start delayed export on Project B
    await act(async () => {
      (container.querySelector('[data-testid="switch-to-proj-b"]') as HTMLButtonElement).click();
    });
    expect(exportBtn().disabled).toBe(false);

    await act(async () => {
      exportBtn().click();
    });
    expect(exportBtn().textContent).toContain('Exporting...');
    expect(exportBtn().disabled).toBe(true);

    // 3. Resolve Project A's stale export -> Project B button MUST stay Exporting.../disabled!
    await act(async () => {
      resolveExportA();
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(exportBtn().textContent).toContain('Exporting...');
    expect(exportBtn().disabled).toBe(true);
    expect(createObjectUrlSpy).toHaveBeenCalledTimes(0);

    // 4. Resolve Project B's active export -> triggers download and resets button cleanly
    await act(async () => {
      resolveExportB();
    });
    await flushAsyncUi();
    expect(exportBtn().disabled).toBe(false);
    expect(exportBtn().textContent).toContain('Export Lineage Manifest');
    expect(createObjectUrlSpy).toHaveBeenCalledTimes(1);
    expect(
      container.querySelector('[data-testid="export-bar-success"]')?.textContent
    ).toContain(
      'Downloaded icde-lineage-manifest-bbbbbbbb-bbbb-5bbb-8bbb-bbbbbbbbbbbb.json'
    );
  });
});
