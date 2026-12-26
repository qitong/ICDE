// @vitest-environment jsdom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DataQualityGatePanel } from '../src/components/workspace/DataQualityGatePanel';
import { runDataQualityGate, type QualityGateResponse } from '../src/services/dataQualityApi';

vi.mock('../src/services/dataQualityApi', () => ({ runDataQualityGate: vi.fn() }));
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
});
