import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { BaselinePreviewPanel } from '../src/components/workspace/BaselinePreviewPanel';
import type { DatasetVariableProfile } from '../src/types';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const calls = vi.hoisted(() => [] as Array<{ dataset: string; project: string; payload: unknown; signal?: AbortSignal }>);
vi.mock('../src/services/api', () => ({
  api: { getBaselinePreview: (dataset: string, project: string, payload: unknown, signal?: AbortSignal) => {
    calls.push({ dataset, project, payload, signal });
    return Promise.resolve({
      dataset_id: dataset, project_id: project, file_id: 'SYN-FILE', subject_key: 'SUBJID',
      group_column: 'ARM', total_n: 60, groups: [{ value: 'SYN-A', label: null, n: 30 }, { value: 'SYN-B', label: null, n: 30 }],
      governance_notice: 'SYN only', variables: [{ column_name: 'AGE', label: null, unit: null, data_type: 'numeric', statistics: [
        { group_value: null, n: 60, valid_n: 60, missing_n: 0, missing_percent: 0, mean: 40, sd: 2, median: 40, q1: 39, q3: 41, min: 35, max: 45, categories: null },
        { group_value: 'SYN-A', n: 30, valid_n: 1, missing_n: 29, missing_percent: 96.67, mean: null, sd: null, median: null, q1: null, q3: null, min: null, max: null, categories: null },
        { group_value: 'SYN-B', n: 30, valid_n: 30, missing_n: 0, missing_percent: 0, mean: 41, sd: 3, median: 41, q1: 39, q3: 43, min: 35, max: 46, categories: null },
      ] }],
    });
  } },
}));

const variable = (column_name: string, effective_data_type: string, unique_count: number): DatasetVariableProfile => ({
  id: column_name, dataset_id: 'SYN-DS', file_id: 'SYN-FILE', column_name, column_order: 0,
  inferred_data_type: effective_data_type as DatasetVariableProfile['inferred_data_type'],
  effective_data_type: effective_data_type as DatasetVariableProfile['effective_data_type'],
  is_type_overridden: false, label: null, unit: null, clinical_role: column_name === 'SUBJID' ? 'primary_key' : 'general',
  value_labels: null, missing_codes: [], description: null, total_count: 60, non_null_count: 60,
  missing_count: 0, null_missing_count: 0, sentinel_missing_count: 0, missing_rate: 0, unique_count,
  unparseable_count: 0, quantiles: null, frequencies: null, other_count: 0,
});

afterEach(() => { document.body.innerHTML = ''; calls.length = 0; });

describe('SYN-STRAT-DESC-01/02 UI', () => {
  it('passes only selected scope and renders one-valid numeric cells as hidden', async () => {
    const host = document.createElement('div');
    document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<BaselinePreviewPanel datasetId="SYN-DS" projectId="SYN-P" fileId="SYN-FILE" variables={[
      variable('SUBJID', 'identifier', 60), variable('ARM', 'categorical', 2), variable('AGE', 'numeric', 20), variable('NOTE', 'text', 60),
    ]} />));
    expect(host.textContent).not.toContain('NOTE (text)');
    const group = host.querySelector<HTMLSelectElement>('select[aria-label="分组列"]')!;
    await act(async () => { group.value = 'ARM'; group.dispatchEvent(new Event('change', { bubbles: true })); });
    const age = [...host.querySelectorAll('label')].find(x => x.textContent?.includes('AGE (numeric)'))!.querySelector('input')!;
    await act(async () => { age.click(); });
    const button = [...host.querySelectorAll('button')].find(x => x.textContent?.includes('只读预览'))!;
    await act(async () => { button.click(); });
    expect(calls).toHaveLength(1);
    expect(calls[0].payload).toEqual({ group_column: 'ARM', analysis_columns: ['AGE'], file_id: 'SYN-FILE' });
    const meanRow = [...host.querySelectorAll('tr')].find(x => x.textContent?.includes('Mean (SD)'))!;
    expect(meanRow.querySelectorAll('td')[1].textContent).toBe('—');
    expect(host.textContent).toContain('有效分母 n');
    await act(async () => root.unmount());
  });
});
