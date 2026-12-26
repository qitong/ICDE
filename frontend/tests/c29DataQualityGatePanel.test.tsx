// @vitest-environment jsdom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DataQualityGatePanel } from '../src/components/workspace/DataQualityGatePanel';
import { runDataQualityGate, type QualityGateResponse } from '../src/services/dataQualityApi';
import { TabBar } from '../src/components/workspace/TabBar';
import { useApp } from '../src/contexts/AppContext';

vi.mock('../src/services/dataQualityApi', () => ({ runDataQualityGate: vi.fn() }));
vi.mock('../src/contexts/AppContext', () => ({ useApp: vi.fn() }));
(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const report = (projectId: string): QualityGateResponse => ({
  dataset_id: 'syn-dataset', project_id: projectId, file_id: 'syn-file', row_count: 60,
  columns: [{ name: 'AESTDTC', data_type: 'date', clinical_role: 'general' }],
  governance_notice: '只读合成质检', checks: [
    { rule_id: 'iso_date_distribution', dimension: 'conformance', status: 'warning', column: 'AESTDTC',
      related_column: null, checked_count: 59, violation_count: 3, missing_count: 1,
      missing_rate: null, null_count: 0, declared_missing_count: 0, valid_date_count: 56,
      partial_date_count: 3, invalid_date_count: 0, skipped_count: 0 },
    { rule_id: 'date_order', dimension: 'plausibility', status: 'not_configured', column: null,
      related_column: null, checked_count: 0, violation_count: 0, missing_count: 0,
      missing_rate: null, null_count: 0, declared_missing_count: 0, valid_date_count: 0,
      partial_date_count: 0, invalid_date_count: 0, skipped_count: 0 },
  ],
});

describe('SYN-DQG frontend read-only panel', () => {
  let container: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
    vi.mocked(runDataQualityGate).mockReset().mockResolvedValue(report('SYN-A'));
  });
  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
  });

  it('renders three dimensions, date distribution and explicitly unconfigured plausibility', async () => {
    await act(async () => root.render(<DataQualityGatePanel projectId="SYN-A" datasetId="syn-dataset" />));
    expect(container.textContent).toContain('Conformance');
    expect(container.textContent).toContain('Completeness');
    expect(container.textContent).toContain('User-Declared Plausibility');
    expect(container.textContent).toContain('部分 3');
    expect(container.textContent).toContain('未配置');
    expect(container.querySelector('[data-testid="quality-summary-conformance"]')?.textContent).toContain('告警 1');
    expect(runDataQualityGate).toHaveBeenCalledWith('syn-dataset', 'SYN-A', expect.objectContaining({ date_order_rules: [] }), expect.any(AbortSignal));
  });

  it('submits only explicit rules and never writes a value to the displayed report', async () => {
    await act(async () => root.render(<DataQualityGatePanel projectId="SYN-A" datasetId="syn-dataset" />));
    const inputs = Array.from(container.querySelectorAll('input'));
    const fill = (input: HTMLInputElement, value: string) => {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
      setter?.call(input, value);
      input.dispatchEvent(new Event('input', { bubbles: true }));
    };
    await act(async () => {
      fill(inputs[0], 'AESTDTC');
      fill(inputs[1], 'AESTDTC');
      fill(inputs[2], 'AEENDTC');
    });
    await act(async () => (container.querySelector('button[type="submit"]') as HTMLButtonElement).click());
    expect(vi.mocked(runDataQualityGate).mock.calls.length).toBe(2);
    expect(vi.mocked(runDataQualityGate).mock.calls[1][2]).toMatchObject({
      key_columns: ['AESTDTC'], date_order_rules: [{ start_col: 'AESTDTC', end_col: 'AEENDTC' }],
      numeric_range_rules: [],
    });
    expect(container.textContent).not.toContain('SYN-001');
  });

  it('aborts old project requests and ignores late responses', async () => {
    let resolveOld!: (value: QualityGateResponse) => void;
    vi.mocked(runDataQualityGate).mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }))
      .mockResolvedValueOnce(report('SYN-B'));
    await act(async () => root.render(<DataQualityGatePanel projectId="SYN-A" datasetId="syn-dataset" />));
    const oldSignal = vi.mocked(runDataQualityGate).mock.calls[0][3] as AbortSignal;
    await act(async () => root.render(<DataQualityGatePanel projectId="SYN-B" datasetId="syn-dataset" />));
    expect(oldSignal.aborted).toBe(true);
    await act(async () => resolveOld(report('SYN-A')));
    expect(container.textContent).toContain('只读合成质检');
    expect(vi.mocked(runDataQualityGate).mock.calls[1][1]).toBe('SYN-B');
  });

  it('rejects half-filled rules and trims submitted column names', async () => {
    await act(async () => root.render(<DataQualityGatePanel projectId="SYN-A" datasetId="syn-dataset" />));
    const inputs = Array.from(container.querySelectorAll('input'));
    const fill = (index: number, value: string) => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set?.call(inputs[index], value);
      inputs[index].dispatchEvent(new Event('input', { bubbles: true }));
    };
    const submit = async () => act(async () => (container.querySelector('button[type="submit"]') as HTMLButtonElement).click());
    await act(async () => fill(1, ' AESTDTC '));
    await submit();
    expect(container.querySelector('[role="alert"]')?.textContent).toContain('同时填写');
    expect(runDataQualityGate).toHaveBeenCalledTimes(1);
    await act(async () => { fill(1, ''); fill(3, ' AGE '); });
    await submit();
    expect(container.querySelector('[role="alert"]')?.textContent).toContain('至少一个上下界');
    expect(runDataQualityGate).toHaveBeenCalledTimes(1);
    await act(async () => { fill(0, ' SUBJID '); fill(1, ' AESTDTC '); fill(2, ' AEENDTC '); fill(5, '120'); });
    await submit();
    expect(vi.mocked(runDataQualityGate).mock.calls[1][2]).toMatchObject({
      key_columns: ['SUBJID'],
      date_order_rules: [{ start_col: 'AESTDTC', end_col: 'AEENDTC' }],
      numeric_range_rules: [{ column: 'AGE', max: 120 }],
    });
  });

  it('renders readable FastAPI 422 array errors', async () => {
    const actual = await vi.importActual<typeof import('../src/services/dataQualityApi')>('../src/services/dataQualityApi');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: false, status: 422,
      json: async () => ({ detail: [{ loc: ['body', 'date_order_rules'], msg: '结束日期列不能为空' }, { msg: '列类型必须为日期' }] }),
    }));
    await expect(actual.runDataQualityGate('SYN-D', 'SYN-A', {})).rejects.toThrow('结束日期列不能为空；列类型必须为日期');
  });

  it('keeps an active Quality Gate tab visible and allows switching away', async () => {
    const setActiveTab = vi.fn();
    vi.mocked(useApp).mockReturnValue({
      state: { activeTab: 'quality', currentProjectId: 'SYN-A', selectedDatasetId: null, selectedFilePreview: null },
      setActiveTab,
    } as unknown as ReturnType<typeof useApp>);
    await act(async () => root.render(<TabBar />));
    const quality = Array.from(container.querySelectorAll('button')).find((button) => button.textContent?.includes('Quality Gate'));
    expect(quality).toBeTruthy();
    await act(async () => (Array.from(container.querySelectorAll('button')).find((button) => button.textContent?.includes('Metadata')) as HTMLButtonElement).click());
    expect(setActiveTab).toHaveBeenCalledWith('metadata');
  });
});
