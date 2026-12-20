import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ScriptMetadataView } from '../src/components/workspace/ScriptMetadataView';
import { AppProvider, useApp } from '../src/contexts/AppContext';
import type { Script } from '../src/types';
import type { ScriptContractInspection } from '../src/utils/scriptRevisions';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const SHA_R1 = 'a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90';
const SHA_R2 = '8f3a1c2b9d0e1f2a3b4c5d6e7f8091a28f3a1c2b9d0e1f2a3b4c5d6e7f8091a2';

function buildSynScript(overrides: Partial<Script> = {}): Script {
  return {
    id: 'syn-script-fas',
    project_id: 'syn-proj-c23',
    name: 'derive_syn_fas',
    display_name: 'Derive Synthetic FAS',
    description: 'SYN C23 script',
    code: 'def derive_syn_fas(df):\n    return df\n',
    keywords: ['SYN'],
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
    code_sha256: SHA_R2,
    parent_script_id: null,
    created_at: '2026-12-20T09:00:00Z',
    updated_at: '2026-12-20T09:05:00Z',
    ...overrides,
  };
}

function buildInspection(
  overrides: Partial<ScriptContractInspection> = {}
): ScriptContractInspection {
  return {
    script_id: 'syn-script-fas',
    project_id: 'syn-proj-c23',
    script_name: 'derive_syn_fas',
    inspected_revision_number: 2,
    inspected_code_sha256: SHA_R2,
    current_revision_number: 2,
    current_code_sha256: SHA_R2,
    is_current_revision: true,
    parse_status: 'ok',
    syntax_error: null,
    entry_function: 'derive_syn_fas',
    entry_function_signature:
      'def derive_syn_fas(df: pd.DataFrame, min_age: int = 18, arm: str = "SYN-A") -> pd.DataFrame',
    is_async_entry: false,
    parameters: [
      {
        name: 'df',
        display_name: 'df',
        kind: 'positional_or_keyword',
        type_annotation: 'pd.DataFrame',
        required: true,
        default_repr: null,
        default_value: null,
        description: 'Input analysis dataframe',
      },
      {
        name: 'min_age',
        display_name: 'min_age',
        kind: 'positional_or_keyword',
        type_annotation: 'int',
        required: false,
        default_repr: '18',
        default_value: 18,
        description: 'Minimum subject age',
      },
      {
        name: 'arm',
        display_name: 'arm',
        kind: 'positional_or_keyword',
        type_annotation: 'str',
        required: false,
        default_repr: "'SYN-A'",
        default_value: 'SYN-A',
        description: 'Treatment arm code',
      },
    ],
    returns: { return_annotation: 'pd.DataFrame', description: 'Final FAS dataframe' },
    summary: 'Derive synthetic FAS final.',
    proposed_parameters_schema: {
      type: 'object',
      properties: {
        df: { type: 'pd.DataFrame', description: 'Input analysis dataframe' },
        min_age: { type: 'int', description: 'Minimum subject age', default: 18 },
        arm: { type: 'str', description: 'Treatment arm code', default: 'SYN-A' },
      },
      required: ['df'],
    },
    proposed_returns_schema: { type: 'pd.DataFrame', description: 'Final FAS dataframe' },
    proposed_description: 'Derive synthetic FAS final.',
    available_revisions: [
      {
        revision_number: 2,
        code_sha256: SHA_R2,
        change_kind: 'edit',
        created_at: '2026-12-20T09:05:00Z',
      },
      {
        revision_number: 1,
        code_sha256: SHA_R1,
        change_kind: 'initial',
        created_at: '2026-12-20T09:00:00Z',
      },
    ],
    downstream_datasets: [
      {
        dataset_id: 'syn-ds-ia1',
        dataset_name: 'SYN_FAS_IA1',
        version: 'IA1',
        version_name: 'IA1',
        study_name: 'SYN-C23',
        parent_dataset_id: 'syn-raw',
        source_dataset_id: 'syn-raw',
        locked_revision_number: 1,
        locked_code_sha256: SHA_R1,
        is_stale: false,
        stale_reason: null,
        alignment_status: 'locked_older_revision',
      },
      {
        dataset_id: 'syn-ds-final',
        dataset_name: 'SYN_FAS_FINAL',
        version: 'FINAL',
        version_name: 'FINAL',
        study_name: 'SYN-C23',
        parent_dataset_id: 'syn-raw',
        source_dataset_id: 'syn-raw',
        locked_revision_number: 2,
        locked_code_sha256: SHA_R2,
        is_stale: false,
        stale_reason: null,
        alignment_status: 'aligned_latest',
      },
    ],
    downstream_total: 2,
    downstream_aligned_latest: 1,
    downstream_locked_older_revision: 1,
    downstream_stale: 0,
    ...overrides,
  };
}

function WorkspaceInitializer({
  projectId,
  scripts,
  selectedScriptId,
  children,
}: {
  projectId: string | null;
  scripts: Script[];
  selectedScriptId: string | null;
  children: React.ReactNode;
}) {
  const { state, dispatch, projectEpochCoordinator } = useApp();
  React.useEffect(() => {
    projectEpochCoordinator.syncProjectId(projectId);
    dispatch({ type: 'SET_CURRENT_PROJECT', payload: projectId });
    dispatch({ type: 'SET_SCRIPTS', payload: scripts });
    dispatch({ type: 'SET_SELECTED_SCRIPT', payload: selectedScriptId });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);
  React.useEffect(() => {
    if (scripts.length > 0 && state.scripts.length === 0) {
      dispatch({ type: 'SET_SCRIPTS', payload: scripts });
    }
    if (selectedScriptId && state.selectedScriptId !== selectedScriptId && state.scripts.length > 0) {
      dispatch({ type: 'SET_SELECTED_SCRIPT', payload: selectedScriptId });
    }
  }, [
    dispatch,
    scripts,
    selectedScriptId,
    state.scripts.length,
    state.selectedScriptId,
  ]);
  return <>{children}</>;
}

function JumpProbe() {
  const { state } = useApp();
  return <div data-testid="selected-dataset">{state.selectedDatasetId ?? ''}</div>;
}

async function flushAsyncUi(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

describe('PIS-C23 ScriptMetadataView AST contract preview, impact list, and race guards', () => {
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

  it('renders SYN AST contract, downstream badges, applies metadata, and jumps to datasets', async () => {
    const script = buildSynScript();
    const inspection = buildInspection();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/contract-inspection')) {
        return new Response(JSON.stringify(inspection), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.includes('/api/scripts/syn-script-fas') && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body ?? '{}')) as Record<string, unknown>;
        expect(body.code).toBeUndefined();
        expect(body.expected_revision_number).toBe(2);
        expect(body.expected_code_sha256).toBe(SHA_R2);
        return new Response(
          JSON.stringify({
            ...script,
            parameters_schema: inspection.proposed_parameters_schema,
            returns_schema: inspection.proposed_returns_schema,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/api/scripts?')) {
        return new Response(JSON.stringify([script]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.endsWith('/api/projects')) {
        return new Response(
          JSON.stringify([
            {
              id: 'syn-proj-c23',
              name: 'SYN-C23',
              description: 'SYN study',
              created_at: '2026-12-20T09:00:00Z',
              updated_at: '2026-12-20T09:00:00Z',
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/api/datasets?')) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.includes('/api/datasets/')) {
        return new Response(
          JSON.stringify({
            id: url.includes('syn-ds-ia1') ? 'syn-ds-ia1' : 'syn-ds-final',
            name: 'SYN',
            type: 'DERIVED',
            project_id: 'syn-proj-c23',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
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
            projectId="syn-proj-c23"
            scripts={[script]}
            selectedScriptId={script.id}
          >
            <ScriptMetadataView />
            <JumpProbe />
          </WorkspaceInitializer>
        </AppProvider>
      );
    });
    await flushAsyncUi();
    await flushAsyncUi();
    await flushAsyncUi();

    expect(container.textContent).toContain('只读静态 AST 契约预览面板');
    expect(container.textContent).toContain('df');
    expect(container.textContent).toContain('pd.DataFrame');
    expect(container.textContent).toContain('18');
    expect(container.textContent).toContain('SYN-A');
    expect(container.textContent).toContain('SYN_FAS_IA1');
    expect(container.textContent).toContain('锁定旧修订 r1');
    expect(container.textContent).toContain('SYN_FAS_FINAL');
    expect(container.textContent).toContain('对齐当前修订 r2');

    const applyButton = Array.from(container.querySelectorAll('button')).find((btn) =>
      (btn.textContent ?? '').includes('确认更新至脚本契约')
    );
    expect(applyButton).toBeTruthy();
    await act(async () => {
      applyButton?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    await flushAsyncUi();
    expect(
      fetchMock.mock.calls.some(
        (call) => String(call[0]).includes('/api/scripts/syn-script-fas') && call[1]?.method === 'PUT'
      )
    ).toBe(true);

    const jumpButtons = Array.from(container.querySelectorAll('button')).filter((btn) =>
      (btn.textContent ?? '').includes('跳转数据集详情')
    );
    expect(jumpButtons.length).toBe(2);
    await act(async () => {
      jumpButtons[0]?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    await flushAsyncUi();
    expect(container.querySelector('[data-testid="selected-dataset"]')?.textContent).toBe(
      'syn-ds-ia1'
    );
  });

  it('shows syntax diagnostics, disables apply, and ignores stale script/project responses', async () => {
    const script1 = buildSynScript({ id: 'syn-script-1', name: 'syn_script_1' });
    const script2 = buildSynScript({ id: 'syn-script-2', name: 'syn_script_2' });
    let resolveFirst: ((value: Response) => void) | null = null;
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('syn-script-1') && url.includes('revision_number=2')) {
        return new Promise<Response>((resolve) => {
          resolveFirst = resolve;
        });
      }
      if (url.includes('syn-script-1') && !url.includes('revision_number=')) {
        return Promise.resolve(
          new Response(JSON.stringify(buildInspection({ script_id: 'syn-script-1' })), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          })
        );
      }
      if (url.includes('syn-script-2')) {
        return Promise.resolve(
          new Response(
            JSON.stringify(
              buildInspection({
                script_id: 'syn-script-2',
                script_name: 'syn_script_2',
                parse_status: 'syntax_error',
                syntax_error: {
                  message: 'invalid syntax',
                  lineno: 1,
                  offset: 12,
                  text: 'def broken(:',
                },
                entry_function: null,
                parameters: [],
                proposed_parameters_schema: null,
                proposed_returns_schema: null,
                downstream_datasets: [],
                downstream_total: 0,
                downstream_aligned_latest: 0,
                downstream_locked_older_revision: 0,
              })
            ),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          )
        );
      }
      if (url.includes('/api/scripts?')) {
        return Promise.resolve(
          new Response(JSON.stringify([script1, script2]), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          })
        );
      }
      if (url.endsWith('/api/projects')) {
        return Promise.resolve(
          new Response(
            JSON.stringify([
              {
                id: 'syn-proj-a',
                name: 'SYN-C23-A',
                description: 'SYN study',
                created_at: '2026-12-20T09:00:00Z',
                updated_at: '2026-12-20T09:00:00Z',
              },
            ]),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          )
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    await act(async () => {
      root?.render(
        <AppProvider>
          <WorkspaceInitializer
            projectId="syn-proj-a"
            scripts={[script1, script2]}
            selectedScriptId="syn-script-1"
          >
            <ScriptMetadataView />
          </WorkspaceInitializer>
        </AppProvider>
      );
    });
    await flushAsyncUi();

    await act(async () => {
      root?.render(
        <AppProvider>
          <WorkspaceInitializer
            projectId="syn-proj-a"
            scripts={[script1, script2]}
            selectedScriptId="syn-script-2"
          >
            <ScriptMetadataView />
          </WorkspaceInitializer>
        </AppProvider>
      );
    });
    await flushAsyncUi();
    await flushAsyncUi();

    resolveFirst?.(
      new Response(JSON.stringify(buildInspection({ script_id: 'syn-script-1' })), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    );
    await flushAsyncUi();

    expect(container.textContent).toContain('行 1, 列 12');
    expect(container.textContent).toContain('def broken(:');
    const applyButton = Array.from(container.querySelectorAll('button')).find((btn) =>
      (btn.textContent ?? '').includes('确认更新至脚本契约')
    ) as HTMLButtonElement | undefined;
    expect(applyButton?.disabled).toBe(true);

    await act(async () => {
      root?.render(
        <AppProvider>
          <WorkspaceInitializer projectId={null} scripts={[]} selectedScriptId={null}>
            <ScriptMetadataView />
          </WorkspaceInitializer>
        </AppProvider>
      );
    });
    await flushAsyncUi();
    expect(container.textContent).toContain('No Script Selected');
    expect(container.textContent).not.toContain('解析中...');
  });
});
