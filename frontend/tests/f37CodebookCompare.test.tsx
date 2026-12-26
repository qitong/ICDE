import { act, useEffect, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AppProvider, useApp } from '../src/contexts/AppContext';
import { VariablesCodebookView } from '../src/components/workspace/VariablesCodebookView';
import { api } from '../src/services/api';
import type {
  DatasetVariableProfile,
  DatasetVariablesResponse,
  TabularFileOption,
} from '../src/types';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock('../src/services/api', () => ({
  api: {
    listProjects: vi.fn().mockResolvedValue([
      { id: 'p1', name: 'Project 1' },
      { id: 'p2', name: 'Project 2' },
    ]),
    listDatasets: vi.fn().mockResolvedValue([
      { id: 'd1', name: 'Current DS' },
      { id: 'd2', name: 'Base DS' },
      { id: 'd3', name: 'Other Base' },
    ]),
    listScripts: vi.fn().mockResolvedValue([]),
    listUnassignedAssets: vi.fn().mockResolvedValue({ datasets: [], scripts: [] }),
    getProjectTree: vi.fn().mockResolvedValue({ assets: [] }),
    listConversations: vi.fn().mockResolvedValue([]),
    getLLMSettings: vi.fn().mockResolvedValue({}),
    getDatasetVariables: vi.fn(),
  },
}));

function fileOption(id: string, name: string): TabularFileOption {
  return {
    id,
    file_name: name,
    original_name: name,
    file_type: 'csv',
    row_count: 10,
    column_count: 5,
  };
}

function profile(overrides: Partial<DatasetVariableProfile> = {}): DatasetVariableProfile {
  return {
    id: 'v1',
    dataset_id: 'd1',
    file_id: 'f1',
    column_name: 'Age',
    label: 'Old Age',
    effective_data_type: 'numeric',
    unit: 'years',
    clinical_role: 'baseline_covariate',
    value_labels: null,
    missing_codes: [],
    inferred_data_type: 'numeric',
    is_type_overridden: false,
    description: null,
    total_count: 10,
    non_null_count: 10,
    missing_count: 0,
    null_missing_count: 0,
    sentinel_missing_count: 0,
    missing_rate: 0,
    unique_count: 5,
    unparseable_count: 0,
    quantiles: null,
    frequencies: null,
    other_count: 0,
    column_order: 1,
    ...overrides,
  };
}

function codebook(options: {
  projectId?: string;
  datasetId?: string;
  fileId?: string;
  variables: DatasetVariableProfile[];
  files?: TabularFileOption[];
}): DatasetVariablesResponse {
  const fileId = options.fileId ?? 'f1';
  return {
    project_id: options.projectId ?? 'p1',
    dataset_id: options.datasetId ?? 'd1',
    file_id: fileId,
    dataset_name: 'Current DS',
    filename: `${fileId}.csv`,
    row_count: 10,
    column_count: 5,
    patient_id_column: null,
    governance_notice: '',
    available_files: options.files ?? [fileOption(fileId, `${fileId}.csv`)],
    variables: options.variables,
  };
}

function deferred<T>() {
  let resolvePromise: (value: T) => void = () => undefined;
  let rejectPromise: (reason?: unknown) => void = () => undefined;
  const promise = new Promise<T>((resolve, reject) => {
    resolvePromise = resolve;
    rejectPromise = reject;
  });
  promise.catch(() => undefined);
  return { promise, resolve: resolvePromise, reject: rejectPromise };
}

function TestHarness() {
  const { state, dispatch, switchProject } = useApp();
  const [viewReady, setViewReady] = useState(false);
  if (
    !viewReady &&
    state.currentProjectId === 'p1' &&
    state.selectedFilePreview?.fileId === 'f1'
  ) {
    setViewReady(true);
  }

  useEffect(() => {
    if (state.currentProjectId !== 'p1') return;
    if (!state.datasets.some((dataset) => dataset.id === 'd1')) return;
    if (state.selectedFilePreview?.fileId === 'f1') return;
    dispatch({ type: 'SET_SELECTED_DATASET', payload: 'd1' });
    dispatch({
      type: 'SET_SELECTED_FILE_PREVIEW',
      payload: { datasetId: 'd1', fileId: 'f1', fileName: 'f1.csv', fileType: 'csv' },
    });
  }, [state.currentProjectId, state.datasets, state.selectedFilePreview, dispatch]);

  return (
    <div>
      {viewReady ? <VariablesCodebookView /> : null}
      <button type="button" data-testid="switch-project" onClick={() => void switchProject('p2')}>
        Switch Project
      </button>
      <button
        type="button"
        data-testid="reselect-scope"
        onClick={() => {
          dispatch({ type: 'SET_SELECTED_DATASET', payload: 'd1' });
          dispatch({
            type: 'SET_SELECTED_FILE_PREVIEW',
            payload: { datasetId: 'd1', fileId: 'f1', fileName: 'f1.csv', fileType: 'csv' },
          });
        }}
      >
        Reselect Scope
      </button>
    </div>
  );
}

describe('PIS-F37 Codebook Compare UI', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;
  const variablesApi = vi.mocked(api.getDatasetVariables);

  beforeEach(() => {
    localStorage.removeItem('icde_current_project_id');
    vi.clearAllMocks();
    variablesApi.mockReset();
    variablesApi.mockResolvedValue(codebook({ variables: [profile({ label: 'New Age' })] }));
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    localStorage.removeItem('icde_current_project_id');
    act(() => {
      root?.unmount();
    });
    container?.remove();
    container = null;
    root = null;
  });

  async function settle() {
    for (let i = 0; i < 4; i += 1) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    }
  }

  async function waitFor(predicate: () => boolean, label: string) {
    for (let i = 0; i < 40; i += 1) {
      if (predicate()) return;
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 10));
      });
    }
    throw new Error(`timeout: ${label}; html=${container?.textContent ?? ''}`);
  }

  async function renderView() {
    await act(async () => {
      root?.render(
        <AppProvider>
          <TestHarness />
        </AppProvider>
      );
    });
    await waitFor(() => container?.textContent?.includes('导入字典') ?? false, 'codebook ready');
  }

  function compareButton(): HTMLButtonElement {
    const button = Array.from(container!.querySelectorAll('button')).find(
      (candidate) =>
        candidate.textContent?.includes('Compare') && !candidate.textContent?.includes('Close')
    );
    if (!(button instanceof HTMLButtonElement)) throw new Error('Compare button missing');
    return button;
  }

  async function openCompare() {
    await waitFor(() => !compareButton().disabled, 'Compare enabled');
    await act(async () => {
      compareButton().click();
    });
  }

  function selectByValue(element: HTMLSelectElement, value: string) {
    const setter = Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, 'value')?.set;
    setter?.call(element, value);
    element.dispatchEvent(new Event('change', { bubbles: true }));
  }

  function datasetSelect(): HTMLSelectElement {
    const found = Array.from(container!.querySelectorAll('select')).find((element) =>
      Array.from(element.options).some((option) => option.textContent?.includes('Select Dataset'))
    );
    if (!(found instanceof HTMLSelectElement)) throw new Error('dataset select missing');
    return found;
  }

  function selectWithOption(value: string): HTMLSelectElement {
    const found = Array.from(container!.querySelectorAll('select')).find((element) =>
      Array.from(element.options).some((option) => option.value === value)
    );
    if (!(found instanceof HTMLSelectElement)) throw new Error(`select ${value} missing`);
    return found;
  }

  it('keeps Table 1, Survival, C26 preview and Compare mutually exclusive at the shared entry', async () => {
    await renderView();
    const button = (label: string) => Array.from(container!.querySelectorAll('button')).find(
      candidate => candidate.textContent?.trim() === label) as HTMLButtonElement;
    expect(button('Table 1')).toBeTruthy();
    expect(button('Survival')).toBeTruthy();
    await act(async () => { button('Table 1').click(); });
    expect(container?.querySelector('section[aria-label="Table 1 分组基线表"]')).toBeTruthy();
    await act(async () => { button('Survival').click(); });
    expect(container?.querySelector('section[aria-label="Table 1 分组基线表"]')).toBeFalsy();
    expect(container?.querySelector('section[aria-label="F09 生存分析工作区"]')).toBeTruthy();
    await act(async () => { button('分组基线预览').click(); });
    expect(container?.querySelector('section[aria-label="F09 生存分析工作区"]')).toBeFalsy();
    expect(container?.querySelector('section[aria-label="分组描述性基线预览"]')).toBeTruthy();
    await act(async () => { compareButton().click(); });
    expect(container?.querySelector('section[aria-label="分组描述性基线预览"]')).toBeFalsy();
  });

  it('shows both field values, filters rows, switches baseline files, and restores edit controls', async () => {
    const currentFiles = [fileOption('f1', 'f1.csv')];
    const baseFiles = [fileOption('fb1', 'b1.csv'), fileOption('fb2', 'b2.csv')];
    variablesApi.mockImplementation(async (datasetId, _projectId, options) => {
      if (datasetId === 'd2' && options?.fileId === 'fb2') {
        return codebook({
          datasetId: 'd2',
          fileId: 'fb2',
          files: baseFiles,
          variables: [profile({ dataset_id: 'd2', file_id: 'fb2', label: 'Only Second', unit: 'months' })],
        });
      }
      if (datasetId === 'd2') {
        return codebook({
          datasetId: 'd2',
          fileId: 'fb1',
          files: baseFiles,
          variables: [profile({
            dataset_id: 'd2',
            file_id: 'fb1',
            label: 'Old Age',
            unit: 'years',
            clinical_role: 'endpoint',
            value_labels: { '1': 'yes' },
            missing_codes: ['NA'],
          })],
        });
      }
      return codebook({
        files: currentFiles,
        variables: [profile({
          label: 'New Age',
          unit: 'days',
          clinical_role: 'baseline_covariate',
          value_labels: { '1': 'no' },
          missing_codes: ['999'],
        })],
      });
    });

    await renderView();
    expect(variablesApi).toHaveBeenCalledWith('d1', 'p1', { fileId: 'f1' }, expect.anything());
    await openCompare();
    await act(async () => {
      selectByValue(datasetSelect(), 'd2');
    });
    await waitFor(() => container?.textContent?.includes('Old Age') ?? false, 'base label');

    const text = container?.textContent ?? '';
    expect(text).toContain('Modified');
    expect(text).toContain('New Age');
    expect(text).toContain('years');
    expect(text).toContain('days');
    expect(text).toContain('endpoint');
    expect(text).toContain('baseline_covariate');
    expect(text).toContain('yes');
    expect(text).toContain('no');
    expect(text).toContain('NA');
    expect(text).toContain('999');
    expect(text).not.toContain('导入字典');
    expect(text).not.toContain('保存修改');

    await act(async () => {
      selectByValue(selectWithOption('added'), 'added');
    });
    expect(container?.textContent).toContain('No items match this filter.');
    expect(container?.textContent).not.toContain('Old Age');

    await act(async () => {
      selectByValue(selectWithOption('all'), 'all');
    });
    await act(async () => {
      selectByValue(selectWithOption('fb2'), 'fb2');
    });
    await waitFor(() => container?.textContent?.includes('Only Second') ?? false, 'second baseline file');
    expect(container?.textContent).not.toContain('Old Age');
    expect(selectWithOption('fb2').value).toBe('fb2');

    await act(async () => {
      Array.from(container!.querySelectorAll('button')).find((button) => button.textContent?.includes('Close Compare'))?.click();
    });
    expect(container?.textContent).toContain('导入字典');
    expect(container?.textContent).toContain('保存修改');
  });

  it('drops a delayed baseline success after the baseline dataset is cleared', async () => {
    const pending = deferred<DatasetVariablesResponse>();
    variablesApi.mockImplementation(async (datasetId) => {
      if (datasetId === 'd2') return pending.promise;
      return codebook({ variables: [profile({ label: 'New Age' })] });
    });

    await renderView();
    await openCompare();
    await act(async () => {
      selectByValue(datasetSelect(), 'd2');
    });
    await waitFor(() => container?.textContent?.includes('正在加载比较数据') ?? false, 'compare loading');

    await act(async () => {
      selectByValue(datasetSelect(), '');
    });
    expect(container?.textContent).not.toContain('正在加载比较数据');
    expect(datasetSelect().value).toBe('');

    await act(async () => {
      pending.resolve(codebook({
        datasetId: 'd2',
        variables: [profile({ dataset_id: 'd2', column_name: 'STALE_CLEAR', label: 'Stale Clear' })],
      }));
      await pending.promise;
    });
    await settle();
    expect(container?.textContent).not.toContain('STALE_CLEAR');
    expect(container?.textContent).not.toContain('Stale Clear');
    expect(container?.textContent).toContain('请选择基准数据集进行比较');
    expect(container?.textContent).not.toContain('正在加载比较数据');
  });

  it('drops a delayed baseline failure when Compare is closed from the toolbar and reopened', async () => {
    const pending = deferred<DatasetVariablesResponse>();
    variablesApi.mockImplementation(async (datasetId) => {
      if (datasetId === 'd2') return pending.promise;
      return codebook({ variables: [profile({ label: 'New Age' })] });
    });

    await renderView();
    await openCompare();
    await act(async () => {
      selectByValue(datasetSelect(), 'd2');
    });
    await waitFor(() => container?.textContent?.includes('正在加载比较数据') ?? false, 'compare loading');

    await act(async () => {
      compareButton().click();
    });
    expect(container?.textContent).toContain('导入字典');
    expect(container?.textContent).not.toContain('正在加载比较数据');

    await act(async () => {
      pending.reject(new Error('TOPBAR_STALE_ERROR'));
    });
    await settle();
    expect(container?.textContent).not.toContain('TOPBAR_STALE_ERROR');

    await openCompare();
    expect(container?.textContent).not.toContain('正在加载比较数据');
    expect(container?.textContent).not.toContain('TOPBAR_STALE_ERROR');
    expect(container?.textContent).toContain('请选择基准数据集进行比较');
  });

  it('does not keep compare loading or stale rows after the project changes', async () => {
    const pending = deferred<DatasetVariablesResponse>();
    variablesApi.mockImplementation(async (datasetId, projectId) => {
      if (datasetId === 'd2') return pending.promise;
      return codebook({ projectId, variables: [profile({ label: 'New Age' })] });
    });

    await renderView();
    await openCompare();
    await act(async () => {
      selectByValue(datasetSelect(), 'd2');
    });
    await waitFor(() => container?.textContent?.includes('正在加载比较数据') ?? false, 'compare loading');

    await act(async () => {
      container!.querySelector<HTMLButtonElement>('[data-testid="switch-project"]')?.click();
    });
    await waitFor(() => container?.textContent?.includes('未选中数据集') ?? false, 'project workspace reset');
    await act(async () => {
      container!.querySelector<HTMLButtonElement>('[data-testid="reselect-scope"]')?.click();
    });
    await waitFor(() => container?.textContent?.includes('导入字典') ?? false, 'codebook restored after project change');

    await openCompare();
    expect(container?.textContent).not.toContain('正在加载比较数据');
    expect(container?.textContent).toContain('请选择基准数据集进行比较');

    await act(async () => {
      pending.resolve(codebook({
        datasetId: 'd2',
        variables: [profile({ dataset_id: 'd2', column_name: 'STALE_PROJECT', label: 'Stale Project' })],
      }));
      await pending.promise;
    });
    await settle();
    expect(container?.textContent).not.toContain('STALE_PROJECT');
    expect(container?.textContent).not.toContain('正在加载比较数据');
  });

  it('does not keep compare loading or a stale error after the current table file changes', async () => {
    const pending = deferred<DatasetVariablesResponse>();
    const files = [fileOption('f1', 'f1.csv'), fileOption('f2', 'f2.csv')];
    variablesApi.mockImplementation(async (datasetId, _projectId, options) => {
      if (datasetId === 'd2') return pending.promise;
      const fileId = options?.fileId === 'f2' ? 'f2' : 'f1';
      return codebook({
        fileId,
        files,
        variables: [profile({ file_id: fileId, column_name: fileId === 'f2' ? 'Weight' : 'Age', label: 'New Age' })],
      });
    });

    await renderView();
    await openCompare();
    await act(async () => {
      selectByValue(datasetSelect(), 'd2');
    });
    await waitFor(() => container?.textContent?.includes('正在加载比较数据') ?? false, 'compare loading');

    const currentFile = container!.querySelector<HTMLSelectElement>('select[aria-label="选择数据表文件"]');
    if (!currentFile) throw new Error('current file select missing');
    await act(async () => {
      selectByValue(currentFile, 'f2');
    });
    await waitFor(
      () => Boolean(container?.textContent?.includes('Weight') && !compareButton().disabled),
      'current file reloaded'
    );

    await openCompare();
    expect(container?.textContent).not.toContain('正在加载比较数据');
    expect(container?.textContent).toContain('请选择基准数据集进行比较');

    await act(async () => {
      pending.reject(new Error('FILE_SCOPE_STALE_ERROR'));
    });
    await settle();
    expect(container?.textContent).not.toContain('FILE_SCOPE_STALE_ERROR');
    expect(container?.textContent).not.toContain('正在加载比较数据');
  });

  it('does not keep the previous baseline rows when a replacement dataset or file fails', async () => {
    const files = [fileOption('fb1', 'b1.csv'), fileOption('fb2', 'b2.csv')];
    variablesApi.mockImplementation(async (datasetId, _projectId, options) => {
      if (datasetId === 'd3') {
        throw new Error('REPLACEMENT_DATASET_FAIL');
      }
      if (datasetId === 'd2' && options?.fileId === 'fb2') {
        throw new Error('REPLACEMENT_FILE_FAIL');
      }
      if (datasetId === 'd2') {
        return codebook({
          datasetId: 'd2',
          fileId: 'fb1',
          files,
          variables: [profile({ dataset_id: 'd2', file_id: 'fb1', column_name: 'Age', label: 'BASE_ONE_LABEL' })],
        });
      }
      return codebook({ variables: [profile({ label: 'New Age' })] });
    });

    await renderView();
    await openCompare();
    await act(async () => {
      selectByValue(datasetSelect(), 'd2');
    });
    await waitFor(() => container?.textContent?.includes('BASE_ONE_LABEL') ?? false, 'first baseline');

    await act(async () => {
      selectByValue(selectWithOption('fb2'), 'fb2');
    });
    await waitFor(() => container?.textContent?.includes('REPLACEMENT_FILE_FAIL') ?? false, 'file failure');
    expect(selectWithOption('fb2').value).toBe('fb2');
    expect(container?.textContent).not.toContain('BASE_ONE_LABEL');
    expect(container?.textContent).not.toContain('正在加载比较数据');

    await act(async () => {
      selectByValue(datasetSelect(), 'd3');
    });
    await waitFor(() => container?.textContent?.includes('REPLACEMENT_DATASET_FAIL') ?? false, 'dataset failure');
    expect(datasetSelect().value).toBe('d3');
    expect(container?.textContent).not.toContain('BASE_ONE_LABEL');
    expect(container?.textContent).not.toContain('REPLACEMENT_FILE_FAIL');
    expect(container?.textContent).not.toContain('正在加载比较数据');
  });
});
