import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AppProvider, useApp } from '../src/contexts/AppContext';
import { VariablesCodebookView } from '../src/components/workspace/VariablesCodebookView';
import { api } from '../src/services/api';
import type { DatasetVariableProfile } from '../src/types';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock('../src/services/api', () => ({
  api: {
    listProjects: vi.fn().mockResolvedValue([{ id: 'p1', name: 'Project 1' }]),
    listDatasets: vi.fn().mockResolvedValue([{ id: 'd1', name: 'Current DS' }, { id: 'd2', name: 'Base DS' }]),
    listScripts: vi.fn().mockResolvedValue([]),
    listUnassignedAssets: vi.fn().mockResolvedValue({ datasets: [], scripts: [] }),
    getProjectTree: vi.fn().mockResolvedValue({ assets: [] }),
    listConversations: vi.fn().mockResolvedValue([]),
    getLLMSettings: vi.fn().mockResolvedValue({}),
    getDatasetVariables: vi.fn(),
  },
}));

function TestHarness() {
  const { state, dispatch } = useApp();
  const seeded = React.useRef(false);

  React.useEffect(() => {
    if (seeded.current || state.datasets.length === 0) return;
    seeded.current = true;
    dispatch({ type: 'SET_CURRENT_PROJECT', payload: 'p1' });
    dispatch({ type: 'SET_SELECTED_DATASET', payload: 'd1' });
    dispatch({ 
      type: 'SET_SELECTED_FILE_PREVIEW', 
      payload: { datasetId: 'd1', fileId: 'f1', fileType: 'csv', fileName: 'f1.csv', totalRows: 10, totalColumns: 5, columns: [], rows: [], sample_rows: [] }
    });
  }, [state.datasets.length, dispatch]);

  if (!seeded.current) return null;
  return <VariablesCodebookView />;
}

describe('PIS-F37 Codebook Compare UI', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;

  beforeEach(() => {
    vi.clearAllMocks();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => {
      root?.unmount();
    });
    container?.remove();
    container = null;
    root = null;
  });

  const createMockResponse = (vars: any[]) => ({
    project_id: 'p1',
    dataset_id: 'd1',
    file_id: 'f1',
    dataset_name: 'Current DS',
    available_files: [{ id: 'f1', file_name: 'f1.csv' }],
    variables: vars,
    row_count: 10,
  });

  const baseVar: DatasetVariableProfile = {
    id: 'v1', dataset_id: 'd1', file_id: 'f1', column_name: 'Age',
    label: 'Old Age', effective_data_type: 'numeric', unit: 'years',
    clinical_role: 'baseline_covariate', value_labels: null, missing_codes: [],
    inferred_data_type: 'numeric', is_type_overridden: false, description: null,
    total_count: 10, non_null_count: 10, missing_count: 0, null_missing_count: 0,
    sentinel_missing_count: 0, missing_rate: 0, unique_count: 5, unparseable_count: 0,
    quantiles: null, frequencies: null, other_count: 0, column_order: 1
  };

  const selectOption = (element: HTMLSelectElement, value: string) => {
    const setter = Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, 'value')?.set;
    setter?.call(element, value);
    element.dispatchEvent(new Event('change', { bubbles: true }));
  };

  it('handles compare flows correctly', async () => {
    const currentVar = { ...baseVar, label: 'New Age' };

    (api.getDatasetVariables as any).mockResolvedValueOnce(createMockResponse([currentVar]));

    await act(async () => {
      root?.render(
        <AppProvider>
          <TestHarness />
        </AppProvider>
      );
    });
    
    await new Promise(r => setTimeout(r, 10));

    expect(api.getDatasetVariables).toHaveBeenCalledWith('d1', 'p1', { fileId: 'f1' }, expect.anything());

    // Click Compare
    await act(async () => {
      Array.from(container!.querySelectorAll('button')).find(b => b.textContent?.includes('Compare'))?.click();
    });

    const baseSelect = container!.querySelectorAll('select')[0];
    
    (api.getDatasetVariables as any).mockResolvedValueOnce({
      ...createMockResponse([baseVar]),
      dataset_id: 'd2',
    });

    await act(async () => {
      selectOption(baseSelect as HTMLSelectElement, 'd2');
    });
    
    await new Promise(r => setTimeout(r, 10)); // flush UI
    
    expect(container?.innerHTML).toContain('Modified');
    expect(container?.innerHTML).toContain('Old Age');
    expect(container?.innerHTML).toContain('New Age');
    
    // Check that we restore the UI when closing
    await act(async () => {
      Array.from(container!.querySelectorAll('button')).find(b => b.textContent?.includes('Close Compare'))?.click();
    });
    
    // "导入字典" should be back
    expect(container?.innerHTML).toContain('导入字典');
  });
});
