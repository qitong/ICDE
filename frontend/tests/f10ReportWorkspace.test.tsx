import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ReportWorkspace } from '../src/components/workspace/ReportWorkspace';
import type { ReportDetail, ReportSummary } from '../src/services/reportApi';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const api = vi.hoisted(() => ({
  list: vi.fn(), get: vi.fn(), save: vi.fn(), bind: vi.fn(),
  verify: vi.fn(), cells: vi.fn(), export: vi.fn(), chart: vi.fn(),
}));
vi.mock('../src/services/reportApi', () => ({ reportApi: api }));

const detail = (projectId: string): ReportDetail => ({
  id: `${projectId}-report`, project_id: projectId, title: 'SYN report', locale: 'en',
  body: 'Methods: {{n_0}} enrolled.', rendered_body: 'Methods: 8 enrolled.',
  revision: 1, status: 'draft', verified_revision: null, source_digest: 'sha256:SYN',
  template_version: 'en-academic-v1', format_version: 'f10-display-v1',
  report_type: 'table1',
  cohort: { snapshot_id: 'sha256:SYN-F06', source_sha256: 'sha256:SYN-RAW',
    derived_sha256: 'sha256:SYN-DERIVED', n0: 8, n_final: 8 },
  table1: { result_id: 'sha256:SYN-F08', total_n: 8, configuration: { variable_options: [
    { column_name: 'AGE', p_enabled: true, p_method: 'welch_t', method_confirmed: true },
  ] } },
  catalog: { n_0: { display: '8', source: 'cohort/n0', kind: 'count', raw_value: 8,
    status: 'ok', method: null, denominator: null,
    source_cell_set_digest: 'sha256:SYN-CELLS', source_cell_count: 8,
    denominator_cell_set_digest: null } },
  table: { caption: 'Table 1. Baseline characteristics', headers: ['Variable', 'Total (N={{n_0}})'],
    rows: [{ label: 'Age', cells: ['{{n_0}}'] }] },
  binding_allowances: { n_0: 1 },
});
const summaries = (projectId: string): ReportSummary[] => [{ id: `${projectId}-report`,
  title: 'SYN report', locale: 'en', status: 'draft', revision: 1,
  dataset_id: `${projectId}-dataset`, file_id: `${projectId}-file`,
  cohort_draft_id: `${projectId}-cohort`,
  report_type: 'table1', created_at: '2026-12-25' }];

afterEach(() => { document.body.innerHTML = ''; vi.clearAllMocks(); });

describe('F10 report workspace', () => {
  it('keeps ordinary F10 downloads on verified R1a with unconfirmed methods and explains ARS availability', async () => {
    const report = detail('SYN-P');
    report.table1.configuration.variable_options[0].method_confirmed = false;
    api.list.mockResolvedValue(summaries('SYN-P'));
    api.get.mockResolvedValue({ ...report, status: 'verified', verified_revision: 1 });
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<ReportWorkspace projectId="SYN-P" />));
    expect(host.querySelector('[aria-label="CDISC ARS v1.0"]')).toBeNull();
    const notice = host.querySelector('[aria-label="ARS 可用性"]');
    expect(notice?.textContent).toContain('检验方法尚未全部确认');
    expect(notice?.textContent).toContain('重新生成报告');
    expect([...host.querySelectorAll('button')].find(button => button.textContent === '下载 PDF')?.disabled).toBe(false);
    await act(async () => root.unmount());
  });

  it('previews bound values and blocks download until server verification', async () => {
    api.list.mockResolvedValue(summaries('SYN-P'));
    api.get.mockResolvedValue(detail('SYN-P'));
    api.verify.mockResolvedValue({ ...detail('SYN-P'), status: 'verified', verified_revision: 1 });
    api.cells.mockResolvedValue({ source_cell_set_digest: 'sha256:SYN-CELLS',
      cells: [{ subject_id: 'SYN-001', column_name: 'SUBJID' }],
      denominator_cell_set_digest: null, denominator_cells: [] });
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<ReportWorkspace projectId="SYN-P" />));
    expect(host.textContent).toContain('Methods: 8 enrolled.');
    const download = [...host.querySelectorAll('button')].find(button => button.textContent === '下载 PDF')!;
    expect(download.disabled).toBe(true);
    expect(host.querySelector('[aria-label="CDISC ARS v1.0"]')).toBeNull();
    await act(async () => { [...host.querySelectorAll('button')].find(button => button.textContent === '8')!.click(); });
    expect(host.textContent).toContain('SYN-001 / SUBJID');
    await act(async () => { [...host.querySelectorAll('button')].find(button => button.textContent === '核验来源与数字')!.click(); });
    expect(api.verify).toHaveBeenCalledWith('SYN-P', 'SYN-P-report');
    expect(download.disabled).toBe(false);
    expect(host.querySelector('[aria-label="CDISC ARS v1.0"]')).not.toBeNull();
    await act(async () => root.unmount());
  });

  it('does not populate the next project from a late previous response', async () => {
    let resolveOld!: (rows: ReportSummary[]) => void;
    api.list.mockImplementation((projectId: string) => projectId === 'SYN-OLD'
      ? new Promise(resolve => { resolveOld = resolve; }) : Promise.resolve(summaries('SYN-NEW')));
    api.get.mockResolvedValue(detail('SYN-NEW'));
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<ReportWorkspace key="SYN-OLD" projectId="SYN-OLD" />));
    await act(async () => root.render(<ReportWorkspace key="SYN-NEW" projectId="SYN-NEW" />));
    await act(async () => resolveOld(summaries('SYN-OLD')));
    expect(api.get).toHaveBeenCalledWith('SYN-NEW', 'SYN-NEW-report', expect.any(AbortSignal));
    expect(api.get).not.toHaveBeenCalledWith('SYN-OLD', 'SYN-OLD-report', expect.anything());
    expect(host.querySelector('select')?.value).toBe('SYN-NEW-report');
    await act(async () => root.unmount());
  });

  it('keeps a manual report selection when the initial detail returns late', async () => {
    let finishInitial!: (value: ReportDetail) => void;
    const rows = [
      { ...summaries('SYN-P')[0], id: 'r1', title: 'First' },
      { ...summaries('SYN-P')[0], id: 'r2', title: 'Second' },
    ];
    api.list.mockResolvedValue(rows);
    api.get.mockImplementation((_projectId: string, id: string) => id === 'r1'
      ? new Promise(resolve => { finishInitial = resolve; })
      : Promise.resolve({ ...detail('SYN-P'), id: 'r2', body: 'Second report body' }));
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<ReportWorkspace projectId="SYN-P" />));
    expect(api.get).toHaveBeenCalledWith('SYN-P', 'r1', expect.any(AbortSignal));
    await act(async () => {
      const select = host.querySelector('select')!;
      select.value = 'r2';
      select.dispatchEvent(new Event('change', { bubbles: true }));
    });
    expect(host.textContent).toContain('Second report body');
    await act(async () => finishInitial({ ...detail('SYN-P'), id: 'r1', body: 'First report body' }));
    expect(host.querySelector('select')?.value).toBe('r2');
    expect(host.textContent).toContain('Second report body');
    expect(host.textContent).not.toContain('First report body');
    await act(async () => root.unmount());
  });

  it('clears a previous report when the same component switches to an empty project', async () => {
    api.list.mockImplementation((projectId: string) => Promise.resolve(
      projectId === 'SYN-OLD' ? summaries('SYN-OLD') : []));
    api.get.mockResolvedValue(detail('SYN-OLD'));
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<ReportWorkspace projectId="SYN-OLD" />));
    expect(host.textContent).toContain('Methods: 8 enrolled.');
    await act(async () => root.render(<ReportWorkspace projectId="SYN-EMPTY" />));
    expect(host.textContent).not.toContain('Methods: 8 enrolled.');
    expect(host.querySelector('select')?.value ?? '').not.toBe('SYN-OLD-report');
    await act(async () => root.unmount());
  });

  it('ignores a late verification from the previous project without a key', async () => {
    let finishVerify!: (value: ReportDetail) => void;
    api.list.mockImplementation((projectId: string) => Promise.resolve(
      projectId === 'SYN-OLD' ? summaries('SYN-OLD') : []));
    api.get.mockResolvedValue(detail('SYN-OLD'));
    api.verify.mockReturnValue(new Promise(resolve => { finishVerify = resolve; }));
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<ReportWorkspace projectId="SYN-OLD" />));
    await act(async () => {
      [...host.querySelectorAll('button')].find(button => button.textContent === '核验来源与数字')!.click();
    });
    await act(async () => root.render(<ReportWorkspace projectId="SYN-EMPTY" />));
    await act(async () => finishVerify({ ...detail('SYN-OLD'), status: 'verified', verified_revision: 1 }));
    expect(host.textContent).not.toContain('Methods: 8 enrolled.');
    expect(host.textContent).not.toContain('核验通过');
    await act(async () => root.unmount());
  });

  it('shows stale source on reopen and keeps downloads disabled even when list was formerly verified', async () => {
    api.list.mockResolvedValue([{ ...summaries('SYN-P')[0], status: 'verified' }]);
    api.get.mockResolvedValue({ ...detail('SYN-P'), status: 'stale', verified_revision: null });
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<ReportWorkspace projectId="SYN-P" />));
    expect(host.querySelector('[role="alert"]')?.textContent).toContain('来源已变化');
    expect(host.textContent).toContain('状态：stale');
    expect([...host.querySelectorAll('button')].find(button => button.textContent === '下载 PDF')?.disabled).toBe(true);
    expect([...host.querySelectorAll('button')].find(button => button.textContent === '下载 DOCX')?.disabled).toBe(true);
    expect(api.export).not.toHaveBeenCalled();
    await act(async () => root.unmount());
  });

  it('previews server chart bytes and revokes verification after a style edit', async () => {
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: vi.fn(() => 'blob:SYN-chart') });
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() });
    const survival = { ...detail('SYN-P'), status: 'verified' as const, verified_revision: 1,
      report_type: 'survival' as const, chart_style: 'standard' as const,
      chart_titles: { km_risk: 'Kaplan–Meier / N(t-), N(t+)',
        cox_coefficients: 'Adjusted Cox coefficients' },
      chart_spec: { digest: 'sha256:SYN-CHART', version: 'f10-survival-chart-v1',
        result_id: 'sha256:SYN-F09', style: 'standard' as const },
      survival: { result_id: 'sha256:SYN-F09' } as ReportDetail['survival'] };
    api.list.mockResolvedValue([{ ...summaries('SYN-P')[0], report_type: 'survival', status: 'verified' }]);
    api.get.mockResolvedValue(survival);
    api.chart.mockResolvedValue(new Blob(['SYN-image'], { type: 'image/png' }));
    api.save.mockResolvedValue({ ...survival, status: 'draft', verified_revision: null,
      revision: 2, chart_style: 'accessible',
      chart_spec: { ...survival.chart_spec, digest: 'sha256:SYN-NEW-CHART', style: 'accessible' } });
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<ReportWorkspace projectId="SYN-P" />));
    expect(api.chart).toHaveBeenCalledTimes(2);
    expect(host.querySelector('[aria-label="CDISC ARS v1.0"]')).toBeNull();
    expect(host.querySelectorAll('img')).toHaveLength(2);
    expect(host.textContent).toContain('KM curve and N(t-)/N(t+) risk table');
    expect(host.textContent).toContain('Adjusted Cox coefficient forest plot');
    const palette = [...host.querySelectorAll('select')].find(select => select.value === 'standard')!;
    await act(async () => { palette.value = 'accessible'; palette.dispatchEvent(new Event('change', { bubbles: true })); });
    expect([...host.querySelectorAll('button')].find(button => button.textContent === '下载 PDF')!.disabled).toBe(true);
    expect([...host.querySelectorAll('button')].find(button => button.textContent === '核验来源与数字')!.disabled).toBe(true);
    const source = host.querySelector('select[aria-label="插入来源数字"]')!;
    await act(async () => { source.value = 'n_0'; source.dispatchEvent(new Event('change', { bubbles: true })); });
    expect([...host.querySelectorAll('button')].find(button => button.textContent === '插入并绑定')!.disabled).toBe(true);
    expect(host.textContent).toContain('图样式尚未保存');
    await act(async () => { [...host.querySelectorAll('button')].find(button => button.textContent === '保存修订')!.click(); });
    expect(api.save).toHaveBeenCalledWith('SYN-P', 'SYN-P-report', 1, survival.body, 'accessible',
      survival.chart_titles);
    expect(host.textContent).toContain('状态：draft');
    await act(async () => root.unmount());
  });
});
