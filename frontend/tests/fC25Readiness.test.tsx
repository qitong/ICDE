// @vitest-environment jsdom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ReadinessPanel } from '../src/components/lineage/ReadinessPanel';
import { api, projectsApi } from '../src/services/api';
import type { CohortDraftDetail, Dataset, ProjectLineageGraph, Script } from '../src/types';
import { buildLineageReadiness, loadLineageReadiness, type ReadinessReader } from '../src/utils/lineageReadiness';
import { appReducer, createInitialAppState } from '../src/utils/workspaceState';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const dataset = (id: string, options: Partial<Dataset> = {}): Dataset => ({
  id, name: id, project_id: 'SYN-A', type: 'DERIVED', is_stale: false,
  stale_reason: null, study_name: 'SYN-STUDY', version_name: 'SYN-LOCK',
  ...options,
} as Dataset);
const graph = (projectId = 'SYN-A'): ProjectLineageGraph => ({
  project_id: projectId, project_name: 'SYN project', dataset_count: 4, edge_count: 3,
  nodes: [], edges: [
    { id: 'e1', source_id: 'raw', target_id: 'clean', relationship: 'derived_from', script_id: 'script', script_revision_number: 1 },
    { id: 'e2', source_id: 'clean', target_id: 'fas', relationship: 'derived_from' },
    { id: 'e3', source_id: 'fas', target_id: 'sub', relationship: 'derived_from' },
  ],
});
const script = { id: 'script', name: 'SYN_SCRIPT', display_name: 'SYN_SCRIPT', project_id: 'SYN-A', current_revision_number: 2 } as Script;
const draft = { id: 'draft', name: 'SYN-DRAFT', project_id: 'SYN-A', dataset_id: 'raw', file_id: 'file', status: 'draft', consort: { total_pending_adjudication_count: 1 } } as CohortDraftDetail;
const fixture = () => ({
  projectId: 'SYN-A',
  datasets: [
    dataset('raw', { name: 'SYN_RAW_v2', type: 'RAW' }),
    dataset('clean', { name: 'SYN_CLEAN', is_stale: true, stale_reason: 'SYN_RAW_v2 superseded' }),
    dataset('fas', { name: 'SYN_FAS', is_stale: true, stale_reason: 'SYN_CLEAN stale' }),
    dataset('sub', { name: 'SYN_SUB', is_stale: true, stale_reason: 'SYN_FAS stale' }),
    dataset('uncat', { name: 'SYN_UNCAT', study_name: null, version_name: null }),
  ],
  scripts: [script], graph: graph(), drafts: [draft],
});

describe('SYN-READINESS-01 whitebox topology and four governance categories', () => {
  it('orders the three-hop chain upstream first and identifies each approved item', () => {
    const result = buildLineageReadiness(fixture());
    expect(result.stale.map((item) => item.name)).toEqual(['SYN_CLEAN', 'SYN_FAS', 'SYN_SUB']);
    expect(result.stale[0].reason).toBe('SYN_RAW_v2 superseded');
    expect(result.oldScriptRevision).toMatchObject([{ datasetId: 'clean', scriptId: 'script', reason: 'SYN_SCRIPT：锁定 r1，最新 r2' }]);
    expect(result.pendingDraft).toMatchObject([{ draftId: 'draft', datasetId: 'raw', fileId: 'file', pendingCount: 1 }]);
    expect(result.uncategorized).toMatchObject([{ datasetId: 'uncat', reason: 'Uncategorized / Default' }]);
    expect(result.isReady).toBe(false);
  });

  it('sorts independent nodes in the same layer by name and ID, not input order', () => {
    const input = fixture();
    input.datasets.push(dataset('z', { name: 'SYN_Z', is_stale: true }), dataset('a2', { name: 'SYN_A', is_stale: true }), dataset('a1', { name: 'SYN_A', is_stale: true }));
    expect(buildLineageReadiness(input).stale.map((item) => item.id)).toEqual(['a1', 'a2', 'clean', 'z', 'fas', 'sub']);
  });
});

describe('SYN-READINESS-02 negative and boundary cases', () => {
  it('excludes project B and unassigned assets, and distinguishes a clean project', () => {
    const input = fixture();
    input.datasets.push(dataset('foreign', { project_id: 'SYN-B', is_stale: true }), dataset('unassigned', { project_id: null, is_stale: true }));
    input.drafts.push({ ...draft, id: 'foreign-draft', project_id: 'SYN-B' });
    const result = buildLineageReadiness(input);
    expect(result.stale).toHaveLength(3);
    expect(result.pendingDraft).toHaveLength(1);
    const clean = buildLineageReadiness({ projectId: 'SYN-A', datasets: [dataset('clean')], scripts: [], graph: graph(), drafts: [] });
    expect(clean.isReady).toBe(true);
    expect(clean.stale).toEqual([]);
  });

  it('fails closed on a project mismatch or cyclic stale derivation', () => {
    const input = fixture();
    expect(() => buildLineageReadiness({ ...input, graph: graph('SYN-B') })).toThrow(/不一致/);
    input.graph.edges.push({ id: 'cycle', source_id: 'sub', target_id: 'clean', relationship: 'derived_from' });
    expect(() => buildLineageReadiness(input)).toThrow(/环路/);
  });

  it('never turns a failed or aborted read into a clean result and issues no writes', async () => {
    const calls: string[] = [];
    const reader: ReadinessReader = {
      listDatasets: async () => { calls.push('GET datasets'); return [dataset('clean')]; },
      listScripts: async () => { calls.push('GET scripts'); return []; },
      getGraph: async () => { calls.push('GET graph'); return graph(); },
      listDrafts: async () => { calls.push('GET drafts'); throw new Error('SYN network failure'); },
      getDraft: async () => { calls.push('GET draft detail'); return draft; },
    };
    await expect(loadLineageReadiness(reader, 'SYN-A', new AbortController().signal)).rejects.toThrow('SYN network failure');
    expect(calls).toEqual(['GET datasets', 'GET scripts', 'GET graph', 'GET drafts']);
    const abort = new AbortController();
    abort.abort();
    await expect(loadLineageReadiness(reader, 'SYN-A', abort.signal)).rejects.toMatchObject({ name: 'AbortError' });
  });

  it('clears the exact draft jump on a project reset', () => {
    let state = createInitialAppState({ persistedProjectId: 'SYN-A' });
    state = appReducer(state, { type: 'SET_COHORT_DRAFT_NAVIGATION', payload: { projectId: 'SYN-A', datasetId: 'raw', draftId: 'draft', fileId: 'file' } });
    state = appReducer(state, { type: 'RESET_PROJECT_WORKSPACE', payload: 'SYN-B' });
    expect(state.cohortDraftNavigation).toBeNull();
  });
});

describe('SYN-READINESS-02 blackbox panel states and navigation', () => {
  let container: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
    vi.spyOn(api, 'listDatasets').mockResolvedValue([dataset('clean')]);
    vi.spyOn(api, 'listScripts').mockResolvedValue([]);
    vi.spyOn(projectsApi, 'getLineage').mockResolvedValue(graph());
    vi.spyOn(api, 'listCohortDrafts').mockResolvedValue([]);
  });
  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    vi.restoreAllMocks();
  });

  it('shows all ready only after complete reads, then shows a retryable read error', async () => {
    const props = { projectId: 'SYN-A', onClose: vi.fn(), onDataset: vi.fn(), onScript: vi.fn(), onDraft: vi.fn() };
    await act(async () => root.render(<ReadinessPanel {...props} />));
    expect(container.textContent).toContain('全部就绪');
    vi.mocked(api.listCohortDrafts).mockRejectedValueOnce(new Error('SYN offline'));
    await act(async () => (container.querySelector('[data-testid="readiness-refresh"]') as HTMLButtonElement).click());
    expect(container.textContent).toContain('读取失败：SYN offline');
    expect(container.textContent).not.toContain('全部就绪');
    await act(async () => (Array.from(container.querySelectorAll('button')).find((button) => button.textContent === '重试') as HTMLButtonElement).click());
    expect(container.textContent).toContain('全部就绪');
  });

  it('shows four accurate counts and jumps to the exact draft, dataset and script', async () => {
    const input = fixture();
    vi.mocked(api.listDatasets).mockResolvedValue(input.datasets);
    vi.mocked(api.listScripts).mockResolvedValue(input.scripts);
    vi.mocked(projectsApi.getLineage).mockResolvedValue(input.graph);
    vi.mocked(api.listCohortDrafts).mockImplementation(async (datasetId) => datasetId === 'raw' ? [draft as never] : []);
    vi.spyOn(api, 'getCohortDraft').mockResolvedValue(draft);
    const onDataset = vi.fn();
    const onScript = vi.fn();
    const onDraft = vi.fn();
    await act(async () => root.render(<ReadinessPanel projectId="SYN-A" onClose={vi.fn()} onDataset={onDataset} onScript={onScript} onDraft={onDraft} />));
    for (const [category, count] of [['stale', '3'], ['oldScriptRevision', '1'], ['pendingDraft', '1'], ['uncategorized', '1']]) {
      expect(container.querySelector(`[data-testid="readiness-count-${category}"]`)?.textContent).toContain(count);
    }
    const buttons = Array.from(container.querySelectorAll('button'));
    await act(async () => (buttons.find((button) => button.getAttribute('aria-label') === 'SYN-DRAFT：前往队列构建器') as HTMLButtonElement).click());
    expect(onDraft).toHaveBeenCalledWith('raw', 'draft', 'file');
    await act(async () => (buttons.find((button) => button.getAttribute('aria-label') === 'SYN_CLEAN：前往数据集详情') as HTMLButtonElement).click());
    expect(onDataset).toHaveBeenCalledWith('clean');
    await act(async () => (buttons.find((button) => button.getAttribute('aria-label') === 'SYN_CLEAN：前往脚本视图') as HTMLButtonElement).click());
    expect(onScript).toHaveBeenCalledWith('script');
  });

  it('drops an old project response after switching project and keeps the new result clean', async () => {
    let resolveOld!: (items: Dataset[]) => void;
    vi.mocked(api.listDatasets).mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }))
      .mockResolvedValueOnce([dataset('new', { project_id: 'SYN-B' })]);
    vi.mocked(projectsApi.getLineage).mockResolvedValueOnce(graph('SYN-A')).mockResolvedValueOnce(graph('SYN-B'));
    const props = { onClose: vi.fn(), onDataset: vi.fn(), onScript: vi.fn(), onDraft: vi.fn() };
    await act(async () => root.render(<ReadinessPanel projectId="SYN-A" {...props} />));
    await act(async () => root.render(<ReadinessPanel projectId="SYN-B" {...props} />));
    await act(async () => resolveOld(fixture().datasets));
    expect(container.textContent).toContain('全部就绪');
    expect(container.textContent).not.toContain('SYN_CLEAN');
  });

  it('disables the quality shortcut until a dataset is selected', async () => {
    const onQualityGate = vi.fn();
    const props = { projectId: 'SYN-A', onClose: vi.fn(), onDataset: vi.fn(), onScript: vi.fn(), onDraft: vi.fn(), onQualityGate };
    await act(async () => root.render(<ReadinessPanel {...props} qualityGateAvailable={false} />));
    const shortcut = container.querySelector('[data-testid="readiness-quality-link"]') as HTMLButtonElement;
    expect(shortcut.disabled).toBe(true);
    expect(shortcut.textContent).toContain('请先选择');
    await act(async () => shortcut.click());
    expect(onQualityGate).not.toHaveBeenCalled();
    await act(async () => root.render(<ReadinessPanel {...props} qualityGateAvailable />));
    const enabled = container.querySelector('[data-testid="readiness-quality-link"]') as HTMLButtonElement;
    expect(enabled.disabled).toBe(false);
    await act(async () => enabled.click());
    expect(onQualityGate).toHaveBeenCalledTimes(1);
  });
});
