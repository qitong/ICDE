import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Table1Panel } from '../src/components/workspace/Table1Panel';
import type { DatasetVariableProfile } from '../src/types';
import type { Table1Request, Table1ResultV1 } from '../src/types/table1Result';
import type { ArsCohortContext } from '../src/services/table1Api';
import { buildTable1Display, table1ToHtml, table1ToTsv } from '../src/utils/table1Presentation';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;
const calls = vi.hoisted(() => ({
  requests: [] as Array<{ payload: unknown; resolve: (result: unknown, context?: ArsCohortContext) => void }>,
}));
const reportCalls = vi.hoisted(() => ({ sources: vi.fn(), create: vi.fn() }));
vi.mock('../src/services/table1Api', () => ({
  getTable1Result: (payload: unknown, _signal: AbortSignal, onContext?: (context: ArsCohortContext) => void) =>
    new Promise(resolve => calls.requests.push({
      payload,
      resolve: (result, context) => { if (context) onContext?.(context); resolve(result); },
    })),
}));
vi.mock('../src/services/reportApi', () => ({ reportApi: reportCalls }));

const variable = (name: string, type: string, unique = 8): DatasetVariableProfile => ({
  id: name, dataset_id: 'SYN-D', file_id: 'SYN-F', column_name: name, column_order: 0,
  inferred_data_type: type as DatasetVariableProfile['inferred_data_type'],
  effective_data_type: type as DatasetVariableProfile['effective_data_type'],
  is_type_overridden: false, label: null, unit: null, clinical_role: name === 'SUBJID' ? 'primary_key' : 'general',
  value_labels: null, missing_codes: [], description: null, total_count: 8, non_null_count: 8,
  missing_count: 0, null_missing_count: 0, sentinel_missing_count: 0, missing_rate: 0,
  unique_count: unique, unparseable_count: 0, quantiles: null, frequencies: null, other_count: 0,
});
const variables = [variable('SUBJID', 'identifier'), variable('ARM', 'categorical', 2), variable('AGE', 'numeric')];
const binaryVariables = [...variables, variable('ECOG', 'categorical', 2)];
const multiVariables = [
  variable('SUBJID', 'identifier'),
  variable('ARM', 'categorical', 2),
  variable('STRATA', 'categorical', 2),
  variable('AGE', 'numeric'),
  variable('SEX', 'categorical', 2),
];

function result(marker = 'SYN-RESULT'): Table1ResultV1 {
  const stat = (group_value: string | null, n: number, mean: number) => ({ group_value, n, valid_n: n,
    missing_n: 0, missing_percent: 0, mean, sd: 1, median: mean, q1: mean - 1, q3: mean + 1, categories: null });
  const smd = { metric_id: 'table1/AGE/smd/SYN-A_vs_SYN-B', value: -.7745966692414834, status: 'ok' as const,
    reason: null, method: 'mean_diff_avg_sample_variance_v1', valid_n: { 'SYN-A': 4, 'SYN-B': 4 }, positive_level: null };
  const p = { metric_id: 'table1/AGE/p/SYN-A_vs_SYN-B', value: .3153335962012296, status: 'ok' as const,
    reason: null, method: 'welch_t', valid_n: { 'SYN-A': 4, 'SYN-B': 4 }, positive_level: null };
  return { schema_version: 'icde.analysis-result.v1', kind: 'table1', method_spec_version: 'f08-r1-candidate',
    result_id: marker, source: { project_id: 'SYN-P', dataset_id: 'SYN-D', file_id: 'SYN-F', raw_sha256: 'SYN-SHA',
      codebook_revision: 'SYN-CODEBOOK', analysis_set_digest: 'SYN-SET' },
    configuration: { study_design: 'RWS', group_column: 'ARM', group_order: ['SYN-A', 'SYN-B'],
      missing_policy: 'codebook-v1', display_policy: 'rws-smd-p-off', confirmed_methods: { AGE: 'welch_t' },
      variable_options: [{ column_name: 'AGE', show_smd: true, p_enabled: true, p_method: 'welch_t', method_confirmed: true }] },
    subject_key: 'SUBJID', total_n: 8, groups: [{ value: 'SYN-A', label: null, n: 4 }, { value: 'SYN-B', label: null, n: 4 }],
    variables: [{ column_name: 'AGE', label: null, unit: null, data_type: 'numeric',
      statistics: [stat(null, 8, 14), stat('SYN-A', 4, 13), stat('SYN-B', 4, 15)],
      available_p_methods: ['welch_t', 'mann_whitney_u'], expected_counts: null, smd, p }],
    metrics: [smd, p], engine: { python: '3.11.11', scipy: '1.15.3', pandas: '2.2.3' },
    governance_notice: 'SYN only',
  };
}

function rctResult(confirmed = false): Table1ResultV1 {
  const body = result(confirmed ? 'SYN-RCT-P' : 'SYN-RCT');
  body.configuration.study_design = 'RCT';
  body.configuration.display_policy = 'rct-descriptive-p-off';
  body.configuration.confirmed_methods = confirmed ? { AGE: 'welch_t' } : {};
  body.configuration.variable_options[0] = {
    column_name: 'AGE', show_smd: false, p_enabled: confirmed,
    p_method: confirmed ? 'welch_t' : null, method_confirmed: confirmed,
  };
  body.variables[0].smd = { ...body.variables[0].smd, value: null, status: 'not_requested', reason: 'display_off' };
  if (!confirmed) body.variables[0].p = { ...body.variables[0].p, value: null,
    status: 'not_requested', reason: 'method_unconfirmed', method: null };
  body.metrics = [body.variables[0].smd, body.variables[0].p];
  return body;
}

function binaryResult(selected = false): Table1ResultV1 {
  const body = result(selected ? 'SYN-BINARY-SELECTED' : 'SYN-BINARY-UNSELECTED');
  body.configuration.variable_options[0] = {
    column_name: 'ECOG', show_smd: true, positive_level: selected ? '1' : null,
    p_enabled: false, p_method: null, method_confirmed: false,
  };
  const category = (value: string, n: number, percent: number) => ({ value, label: null, n, percent });
  body.variables[0] = {
    column_name: 'ECOG', label: null, unit: null, data_type: 'categorical',
    statistics: [
      { group_value: null, n: 8, valid_n: 8, missing_n: 0, missing_percent: 0,
        mean: null, sd: null, median: null, q1: null, q3: null,
        categories: [category('0', 5, 62.5), category('1', 3, 37.5)] },
      { group_value: 'SYN-A', n: 4, valid_n: 4, missing_n: 0, missing_percent: 0,
        mean: null, sd: null, median: null, q1: null, q3: null,
        categories: [category('0', 2, 50), category('1', 2, 50)] },
      { group_value: 'SYN-B', n: 4, valid_n: 4, missing_n: 0, missing_percent: 0,
        mean: null, sd: null, median: null, q1: null, q3: null,
        categories: [category('0', 3, 75), category('1', 1, 25)] },
    ],
    available_p_methods: ['fisher_2x2'], expected_counts: [[2.5, 1.5], [2.5, 1.5]],
    smd: { metric_id: 'table1/ECOG/smd/SYN-A_vs_SYN-B', value: selected ? .5345224838248488 : null,
      status: selected ? 'ok' : 'not_estimable', reason: selected ? null : 'positive_level_required',
      method: 'positive_level_avg_bernoulli_variance_v1', valid_n: { 'SYN-A': 4, 'SYN-B': 4 },
      positive_level: selected ? '1' : null },
    p: { metric_id: 'table1/ECOG/p/SYN-A_vs_SYN-B', value: null, status: 'not_requested',
      reason: 'method_unconfirmed', method: null, valid_n: { 'SYN-A': 4, 'SYN-B': 4 }, positive_level: null },
  };
  body.metrics = [body.variables[0].smd, body.variables[0].p];
  return body;
}

function multiVarResult(
  studyDesign: 'RCT' | 'RWS' = 'RCT',
  groupColumn = 'ARM',
): Table1ResultV1 {
  const base = studyDesign === 'RWS' ? result('SYN-MULTI-RWS') : rctResult(false);
  const category = (value: string, n: number, percent: number) => ({ value, label: null, n, percent });
  const sexSmd = {
    metric_id: 'table1/SEX/smd/SYN-A_vs_SYN-B', value: null,
    status: 'not_requested' as const, reason: 'display_off',
    method: 'positive_level_avg_bernoulli_variance_v1', valid_n: { 'SYN-A': 4, 'SYN-B': 4 }, positive_level: null,
  };
  const sexP = {
    metric_id: 'table1/SEX/p/SYN-A_vs_SYN-B', value: null,
    status: 'not_requested' as const, reason: 'method_unconfirmed',
    method: null, valid_n: { 'SYN-A': 4, 'SYN-B': 4 }, positive_level: null,
  };
  const sexVariable = {
    column_name: 'SEX', label: null, unit: null, data_type: 'categorical',
    statistics: [
      { group_value: null, n: 8, valid_n: 8, missing_n: 0, missing_percent: 0,
        mean: null, sd: null, median: null, q1: null, q3: null,
        categories: [category('F', 4, 50), category('M', 4, 50)] },
      { group_value: 'SYN-A', n: 4, valid_n: 4, missing_n: 0, missing_percent: 0,
        mean: null, sd: null, median: null, q1: null, q3: null,
        categories: [category('F', 2, 50), category('M', 2, 50)] },
      { group_value: 'SYN-B', n: 4, valid_n: 4, missing_n: 0, missing_percent: 0,
        mean: null, sd: null, median: null, q1: null, q3: null,
        categories: [category('F', 2, 50), category('M', 2, 50)] },
    ],
    available_p_methods: ['fisher_2x2', 'pearson_chi2'] as Table1ResultV1['variables'][number]['available_p_methods'],
    expected_counts: [[2, 2], [2, 2]],
    smd: sexSmd,
    p: sexP,
  };
  return {
    ...base,
    configuration: {
      ...base.configuration,
      study_design: studyDesign,
      group_column: groupColumn,
      variable_options: [
        { column_name: 'AGE', show_smd: studyDesign === 'RWS', p_enabled: false, p_method: null, method_confirmed: false },
        { column_name: 'SEX', show_smd: studyDesign === 'RWS', p_enabled: false, p_method: null, method_confirmed: false },
      ],
    },
    variables: [base.variables[0], sexVariable],
    metrics: [base.variables[0].smd, base.variables[0].p, sexSmd, sexP],
  };
}

afterEach(() => { document.body.innerHTML = ''; calls.requests.length = 0; reportCalls.sources.mockReset(); reportCalls.create.mockReset(); });

describe('F08-R1 SYN panel and copy', () => {
  it('renders RCT default columns and blocks P confirmation before the first descriptive result', async () => {
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<Table1Panel projectId="SYN-P" datasetId="SYN-D" fileId="SYN-F" variables={variables} />));
    expect(host.querySelector<HTMLSelectElement>('select[aria-label="研究设计"]')?.value).toBe('RCT');
    await act(async () => { const group = host.querySelector<HTMLSelectElement>('select[aria-label="Table 1 分组列"]')!;
      group.value = 'ARM'; group.dispatchEvent(new Event('change', { bubbles: true })); });
    await act(async () => { [...host.querySelectorAll('label')].find(x => x.textContent?.includes('AGE (numeric)'))!
      .querySelector('input')!.click(); });
    await act(async () => { [...host.querySelectorAll('label')].find(x => x.textContent?.includes('开启 P'))!
      .querySelector('input')!.click(); });
    expect(host.querySelector<HTMLSelectElement>('select[aria-label="AGE P 方法"]')?.disabled).toBe(true);
    expect(host.textContent).not.toContain('我确认本变量');
    await act(async () => { [...host.querySelectorAll('label')].find(x => x.textContent?.includes('开启 P'))!
      .querySelector('input')!.click(); });
    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent?.includes('生成 Table 1'))!.click(); });
    expect((calls.requests[0].payload as Table1Request).study_design).toBe('RCT');
    expect((calls.requests[0].payload as Table1Request).variables[0]).toMatchObject({ show_smd: false, p_enabled: false, method_confirmed: false });
    await act(async () => { calls.requests[0].resolve(rctResult()); });
    expect(host.querySelector('[aria-label="CDISC ARS v1.0"]')).toBeNull();
    const headers = [...host.querySelectorAll('table thead th')].map(th => th.textContent);
    expect(headers).toEqual(['变量 / 统计量', 'Total (N=8)', 'SYN-A (N=4)', 'SYN-B (N=4)']);
    expect(host.textContent).toContain('Mean (SD)');
    await act(async () => { [...host.querySelectorAll('label')].find(x => x.textContent?.includes('开启 P'))!
      .querySelector('input')!.click(); });
    const method = host.querySelector<HTMLSelectElement>('select[aria-label="AGE P 方法"]')!;
    expect(method.disabled).toBe(false);
    await act(async () => { method.value = 'welch_t'; method.dispatchEvent(new Event('change', { bubbles: true })); });
    await act(async () => { [...host.querySelectorAll('label')].find(x => x.textContent?.includes('我确认本变量'))!
      .querySelector('input')!.click(); });
    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent?.includes('生成 Table 1'))!.click(); });
    expect((calls.requests[1].payload as Table1Request).variables[0]).toMatchObject({ p_enabled: true, p_method: 'welch_t', method_confirmed: true });
    await act(async () => { calls.requests[1].resolve(rctResult(true), {
      draftId: 'SYN-DRAFT', snapshotId: 'sha256:SYN-F06',
    }); });
    expect([...host.querySelectorAll('table thead th')].map(th => th.textContent)).toContain('P');
    expect(host.querySelector('[aria-label="CDISC ARS v1.0"]')).not.toBeNull();
    await act(async () => { method.value = 'mann_whitney_u'; method.dispatchEvent(new Event('change', { bubbles: true })); });
    expect(host.querySelector('[aria-label="CDISC ARS v1.0"]')).toBeNull();
    await act(async () => root.unmount());
  });

  it('keeps RWS SMD visible as N/A until a binary positive level is selected', async () => {
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<Table1Panel projectId="SYN-P" datasetId="SYN-D" fileId="SYN-F" variables={binaryVariables} />));
    await act(async () => { const design = host.querySelector<HTMLSelectElement>('select[aria-label="研究设计"]')!;
      design.value = 'RWS'; design.dispatchEvent(new Event('change', { bubbles: true })); });
    await act(async () => { const group = host.querySelector<HTMLSelectElement>('select[aria-label="Table 1 分组列"]')!;
      group.value = 'ARM'; group.dispatchEvent(new Event('change', { bubbles: true })); });
    await act(async () => { [...host.querySelectorAll('label')].find(x => x.textContent?.includes('ECOG (categorical)'))!
      .querySelector('input')!.click(); });
    expect(host.querySelector<HTMLSelectElement>('select[aria-label="ECOG 阳性等级"]')?.disabled).toBe(true);
    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent?.includes('生成 Table 1'))!.click(); });
    expect((calls.requests[0].payload as Table1Request).variables[0].positive_level).toBeNull();
    await act(async () => { calls.requests[0].resolve(binaryResult()); });
    expect([...host.querySelectorAll('table thead th')].map(th => th.textContent)).toContain('SMD');
    expect(host.textContent).toContain('未显式选择阳性等级');
    expect(host.querySelector<HTMLSelectElement>('select[aria-label="ECOG 阳性等级"]')?.value).toBe('');
    expect(host.querySelector<HTMLSelectElement>('select[aria-label="ECOG 阳性等级"]')?.disabled).toBe(false);
    await act(async () => { const level = host.querySelector<HTMLSelectElement>('select[aria-label="ECOG 阳性等级"]')!;
      level.value = '1'; level.dispatchEvent(new Event('change', { bubbles: true })); });
    expect(host.querySelector('table')).toBeNull();
    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent?.includes('生成 Table 1'))!.click(); });
    expect((calls.requests[1].payload as Table1Request).variables[0].positive_level).toBe('1');
    await act(async () => { calls.requests[1].resolve(binaryResult(true)); });
    expect(host.textContent).toContain('0.534522');
    expect(host.textContent).toContain('SMD 阳性等级：1');
    await act(async () => root.unmount());
  });

  it('requires per-variable manual P confirmation and discards a stale file response', async () => {
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    const render = async (fileId: string) => act(async () => root.render(
      <Table1Panel projectId="SYN-P" datasetId="SYN-D" fileId={fileId} variables={variables} />));
    await render('SYN-F');
    const select = async (label: string, value: string) => act(async () => {
      const element = host.querySelector<HTMLSelectElement>(`select[aria-label="${label}"]`)!;
      element.value = value; element.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await select('研究设计', 'RWS');
    await select('Table 1 分组列', 'ARM');
    await act(async () => { const age = [...host.querySelectorAll('label')].find(x => x.textContent?.includes('AGE (numeric)'))!;
      age.querySelector('input')!.click(); });
    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent?.includes('生成 Table 1'))!.click(); });
    expect(calls.requests).toHaveLength(1);
    expect((calls.requests[0].payload as Table1Request).variables[0].method_confirmed).toBe(false);
    await act(async () => { calls.requests[0].resolve(result()); });
    expect(host.textContent).toContain('Mean (SD)');
    await act(async () => { const p = [...host.querySelectorAll('label')].find(x => x.textContent?.includes('开启 P'))!;
      p.querySelector('input')!.click(); });
    expect(host.textContent).not.toContain('Mean (SD)');
    await select('AGE P 方法', 'welch_t');
    await act(async () => { const confirm = [...host.querySelectorAll('label')].find(x => x.textContent?.includes('我确认本变量'))!;
      confirm.querySelector('input')!.click(); });
    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent?.includes('生成 Table 1'))!.click(); });
    expect((calls.requests[1].payload as Table1Request).variables[0]).toMatchObject({
      p_enabled: true, p_method: 'welch_t', method_confirmed: true,
    });
    await render('SYN-NEW-F');
    await act(async () => { calls.requests[1].resolve(result('STALE')); });
    expect(host.textContent).not.toContain('STALE');
    expect(host.textContent).not.toContain('Mean (SD)');
    await act(async () => root.unmount());
  });

  it('uses the same cells for visible display, HTML and TSV with reasons in notes', () => {
    const display = buildTable1Display(result());
    const tsv = table1ToTsv(display);
    const html = table1ToHtml(display);
    expect(display.headers).toEqual(['变量 / 统计量', 'Total (N=8)', 'SYN-A (N=4)', 'SYN-B (N=4)', 'SMD', 'P']);
    expect(display.rows.find(row => row.label === 'Mean (SD)')?.cells).toEqual([
      '14.00 (1.00)', '13.00 (1.00)', '15.00 (1.00)', '-0.774597', '0.315334',
    ]);
    expect(tsv).toContain('Mean (SD)\t14.00 (1.00)\t13.00 (1.00)\t15.00 (1.00)\t-0.774597\t0.315334');
    expect(html).toContain('<thead style="border-bottom:1px solid #111">');
    expect(html).toContain('<td>0.315334</td>');
    expect(tsv).toContain('未经多重校正');
    expect(html).toContain('SYN only');
    const hostile = { ...display, rows: [{ label: '=1+1', cells: ['<script>', '-3+4'] }] };
    expect(table1ToTsv(hostile)).toContain("'=1+1\t<script>\t'-3+4");
    expect(table1ToHtml(hostile)).toContain('&lt;script&gt;');
  });

  it('creates F10 draft from the exact F08 request and a confirmed F06 source', async () => {
    reportCalls.sources.mockResolvedValue([{ draft_id: 'SYN-F06', name: 'Confirmed cohort',
      confirmed_dataset_id: 'SYN-D', confirmed_at: '2026-12-25' }]);
    reportCalls.create.mockResolvedValue({ id: 'SYN-F10' });
    const onReportCreated = vi.fn();
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<Table1Panel projectId="SYN-P" datasetId="SYN-D" fileId="SYN-F"
      variables={variables} onReportCreated={onReportCreated} />));
    await act(async () => { const group = host.querySelector<HTMLSelectElement>('select[aria-label="Table 1 分组列"]')!;
      group.value = 'ARM'; group.dispatchEvent(new Event('change', { bubbles: true })); });
    await act(async () => { [...host.querySelectorAll('label')].find(x => x.textContent?.includes('AGE (numeric)'))!
      .querySelector('input')!.click(); });
    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent === '生成 Table 1')!.click(); });
    const request = calls.requests[0].payload;
    await act(async () => calls.requests[0].resolve(rctResult()));
    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent === '创建溯源报告')!.click(); });
    expect(host.textContent).toContain('Confirmed cohort');
    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent === '生成报告草稿')!.click(); });
    expect(reportCalls.create).toHaveBeenCalledWith('SYN-P', 'SYN-F06', request, 'zh', 'Cohort and baseline table');
    expect(onReportCreated).toHaveBeenCalledOnce();
    await act(async () => root.unmount());
  });

  it('SYN-P0-2-MULTI-CONFIRM: preserves independent method_confirmed across multiple variables and submits both', async () => {
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(
      <Table1Panel projectId="SYN-P" datasetId="SYN-D" fileId="SYN-F" variables={multiVariables} />,
    ));
    const select = async (label: string, value: string) => act(async () => {
      const element = host.querySelector<HTMLSelectElement>(`select[aria-label="${label}"]`)!;
      element.value = value; element.dispatchEvent(new Event('change', { bubbles: true }));
    });
    const varCard = (name: string) =>
      [...host.querySelectorAll('fieldset > div')].find(div => div.textContent?.includes(`${name} (`))!;
    const clickCheckboxIn = async (container: Element, text: string) => act(async () => {
      const label = [...container.querySelectorAll('label')].find(x => x.textContent?.includes(text))!;
      label.querySelector<HTMLInputElement>('input[type="checkbox"]')!.click();
    });
    const checkboxIn = (container: Element, text: string) =>
      [...container.querySelectorAll('label')].find(x => x.textContent?.includes(text))
        ?.querySelector<HTMLInputElement>('input[type="checkbox"]') ?? null;

    await select('Table 1 分组列', 'ARM');
    await clickCheckboxIn(varCard('AGE'), 'AGE (numeric)');
    await clickCheckboxIn(varCard('SEX'), 'SEX (categorical)');
    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent === '生成 Table 1')!.click(); });
    await act(async () => { calls.requests[0].resolve(multiVarResult('RCT', 'ARM')); });

    await clickCheckboxIn(varCard('AGE'), '开启 P');
    await select('AGE P 方法', 'welch_t');
    await clickCheckboxIn(varCard('AGE'), '我确认本变量使用');
    expect(checkboxIn(varCard('AGE'), '我确认本变量使用')?.checked).toBe(true);

    await clickCheckboxIn(varCard('SEX'), '开启 P');
    await select('SEX P 方法', 'fisher_2x2');
    await clickCheckboxIn(varCard('SEX'), '我确认本变量使用');

    expect(checkboxIn(varCard('AGE'), '我确认本变量使用')?.checked).toBe(true);
    expect(checkboxIn(varCard('SEX'), '我确认本变量使用')?.checked).toBe(true);

    // Unchecking SEX confirmation must not clear AGE confirmation
    await clickCheckboxIn(varCard('SEX'), '我确认本变量使用');
    expect(checkboxIn(varCard('AGE'), '我确认本变量使用')?.checked).toBe(true);
    expect(checkboxIn(varCard('SEX'), '我确认本变量使用')?.checked).toBe(false);
    await clickCheckboxIn(varCard('SEX'), '我确认本变量使用');
    expect(checkboxIn(varCard('AGE'), '我确认本变量使用')?.checked).toBe(true);
    expect(checkboxIn(varCard('SEX'), '我确认本变量使用')?.checked).toBe(true);

    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent === '生成 Table 1')!.click(); });
    const submitted = calls.requests[1].payload as Table1Request;
    expect(submitted.variables).toEqual([
      expect.objectContaining({ column_name: 'AGE', p_enabled: true, p_method: 'welch_t', method_confirmed: true }),
      expect.objectContaining({ column_name: 'SEX', p_enabled: true, p_method: 'fisher_2x2', method_confirmed: true }),
    ]);
    await act(async () => root.unmount());
  });

  it('SYN-P0-2-ISOLATED-EDIT: editing one variable resets only its own method_confirmed', async () => {
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(
      <Table1Panel projectId="SYN-P" datasetId="SYN-D" fileId="SYN-F" variables={multiVariables} />,
    ));
    const select = async (label: string, value: string) => act(async () => {
      const element = host.querySelector<HTMLSelectElement>(`select[aria-label="${label}"]`)!;
      element.value = value; element.dispatchEvent(new Event('change', { bubbles: true }));
    });
    const varCard = (name: string) =>
      [...host.querySelectorAll('fieldset > div')].find(div => div.textContent?.includes(`${name} (`))!;
    const clickCheckboxIn = async (container: Element, text: string) => act(async () => {
      const label = [...container.querySelectorAll('label')].find(x => x.textContent?.includes(text))!;
      label.querySelector<HTMLInputElement>('input[type="checkbox"]')!.click();
    });
    const checkboxIn = (container: Element, text: string) =>
      [...container.querySelectorAll('label')].find(x => x.textContent?.includes(text))
        ?.querySelector<HTMLInputElement>('input[type="checkbox"]') ?? null;

    await select('Table 1 分组列', 'ARM');
    await clickCheckboxIn(varCard('AGE'), 'AGE (numeric)');
    await clickCheckboxIn(varCard('SEX'), 'SEX (categorical)');
    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent === '生成 Table 1')!.click(); });
    await act(async () => { calls.requests[0].resolve(multiVarResult('RCT', 'ARM')); });

    await clickCheckboxIn(varCard('AGE'), '开启 P');
    await select('AGE P 方法', 'welch_t');
    await clickCheckboxIn(varCard('AGE'), '我确认本变量使用');
    await clickCheckboxIn(varCard('SEX'), '开启 P');
    await select('SEX P 方法', 'fisher_2x2');
    await clickCheckboxIn(varCard('SEX'), '我确认本变量使用');
    expect(checkboxIn(varCard('AGE'), '我确认本变量使用')?.checked).toBe(true);
    expect(checkboxIn(varCard('SEX'), '我确认本变量使用')?.checked).toBe(true);

    // Change SEX method: only SEX method_confirmed resets; AGE stays confirmed
    await select('SEX P 方法', 'pearson_chi2');
    expect(checkboxIn(varCard('SEX'), '我确认本变量使用')?.checked).toBe(false);
    expect(checkboxIn(varCard('AGE'), '我确认本变量使用')?.checked).toBe(true);

    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent === '生成 Table 1')!.click(); });
    const submitted = calls.requests[1].payload as Table1Request;
    expect(submitted.variables).toEqual([
      expect.objectContaining({ column_name: 'AGE', p_enabled: true, p_method: 'welch_t', method_confirmed: true }),
      expect.objectContaining({ column_name: 'SEX', p_enabled: true, p_method: 'pearson_chi2', method_confirmed: false }),
    ]);
    await act(async () => root.unmount());
  });

  it('SYN-P0-2-GLOBAL-RESET: switching studyDesign or groupColumn clears stale confirmations and results', async () => {
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(
      <Table1Panel projectId="SYN-P" datasetId="SYN-D" fileId="SYN-F" variables={multiVariables} />,
    ));
    const select = async (label: string, value: string) => act(async () => {
      const element = host.querySelector<HTMLSelectElement>(`select[aria-label="${label}"]`)!;
      element.value = value; element.dispatchEvent(new Event('change', { bubbles: true }));
    });
    const varCard = (name: string) =>
      [...host.querySelectorAll('fieldset > div')].find(div => div.textContent?.includes(`${name} (`))!;
    const clickCheckboxIn = async (container: Element, text: string) => act(async () => {
      const label = [...container.querySelectorAll('label')].find(x => x.textContent?.includes(text))!;
      label.querySelector<HTMLInputElement>('input[type="checkbox"]')!.click();
    });
    const checkboxIn = (container: Element, text: string) =>
      [...container.querySelectorAll('label')].find(x => x.textContent?.includes(text))
        ?.querySelector<HTMLInputElement>('input[type="checkbox"]') ?? null;

    await select('Table 1 分组列', 'ARM');
    await clickCheckboxIn(varCard('AGE'), 'AGE (numeric)');
    await clickCheckboxIn(varCard('SEX'), 'SEX (categorical)');
    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent === '生成 Table 1')!.click(); });
    await act(async () => { calls.requests[0].resolve(multiVarResult('RCT', 'ARM')); });

    await clickCheckboxIn(varCard('AGE'), '开启 P');
    await select('AGE P 方法', 'welch_t');
    await clickCheckboxIn(varCard('AGE'), '我确认本变量使用');
    await clickCheckboxIn(varCard('SEX'), '开启 P');
    await select('SEX P 方法', 'fisher_2x2');
    await clickCheckboxIn(varCard('SEX'), '我确认本变量使用');
    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent === '生成 Table 1')!.click(); });
    await act(async () => { calls.requests[1].resolve(multiVarResult('RCT', 'ARM')); });
    expect(host.querySelector('table')).not.toBeNull();

    // Global reset 1: switching studyDesign clears result and all confirmations
    await select('研究设计', 'RWS');
    expect(host.querySelector('table')).toBeNull();
    expect(host.textContent).not.toContain('我确认本变量使用');
    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent === '生成 Table 1')!.click(); });
    const afterDesignSwitch = calls.requests[2].payload as Table1Request;
    expect(afterDesignSwitch.study_design).toBe('RWS');
    expect(afterDesignSwitch.variables.every(v => !v.method_confirmed && !v.p_enabled && v.p_method === null)).toBe(true);
    await act(async () => { calls.requests[2].resolve(multiVarResult('RWS', 'ARM')); });

    // Re-confirm both variables under RWS + ARM
    await clickCheckboxIn(varCard('AGE'), '开启 P');
    await select('AGE P 方法', 'welch_t');
    await clickCheckboxIn(varCard('AGE'), '我确认本变量使用');
    await clickCheckboxIn(varCard('SEX'), '开启 P');
    await select('SEX P 方法', 'fisher_2x2');
    await clickCheckboxIn(varCard('SEX'), '我确认本变量使用');
    expect(checkboxIn(varCard('AGE'), '我确认本变量使用')?.checked).toBe(true);
    expect(checkboxIn(varCard('SEX'), '我确认本变量使用')?.checked).toBe(true);

    // Global reset 2: switching groupColumn clears diagnostics, result, p_method and all confirmations
    await select('Table 1 分组列', 'STRATA');
    expect(host.querySelector('table')).toBeNull();
    expect(host.textContent).not.toContain('我确认本变量使用');
    expect(host.querySelector<HTMLSelectElement>('select[aria-label="AGE P 方法"]')?.disabled).toBe(true);
    expect(host.querySelector<HTMLSelectElement>('select[aria-label="SEX P 方法"]')?.disabled).toBe(true);

    await act(async () => { [...host.querySelectorAll('button')].find(x => x.textContent === '生成 Table 1')!.click(); });
    const afterGroupSwitch = calls.requests[3].payload as Table1Request;
    expect(afterGroupSwitch.group_column).toBe('STRATA');
    expect(afterGroupSwitch.variables).toEqual([
      expect.objectContaining({ column_name: 'AGE', p_method: null, method_confirmed: false }),
      expect.objectContaining({ column_name: 'SEX', p_method: null, method_confirmed: false }),
    ]);
    await act(async () => root.unmount());
  });
});
