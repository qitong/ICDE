import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SurvivalPanel } from '../src/components/workspace/SurvivalPanel';
import type { DatasetVariableProfile } from '../src/types';
import type { SurvivalRequestV1, SurvivalResultV1 } from '../src/types/survivalResult';
import { buildForestSvg, buildKmRiskSvg, defaultSurvivalStyle } from '../src/utils/survivalPresentation';
import { reportApi } from '../src/services/reportApi';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const calls = vi.hoisted(() => ({
  requests: [] as Array<{ payload: SurvivalRequestV1; signal?: AbortSignal; resolve: (r: SurvivalResultV1) => void; reject: (e: unknown) => void }>,
}));

vi.mock('../src/services/survivalApi', () => ({
  getSurvivalResult: (payload: SurvivalRequestV1, signal?: AbortSignal) =>
    new Promise<SurvivalResultV1>((resolve, reject) => {
      calls.requests.push({ payload, signal, resolve, reject });
    }),
}));

const makeVar = (name: string, type: DatasetVariableProfile['effective_data_type'], role: DatasetVariableProfile['clinical_role'] = 'general'): DatasetVariableProfile => ({
  id: name,
  dataset_id: 'SYN-D',
  file_id: 'SYN-F',
  column_name: name,
  column_order: 0,
  inferred_data_type: type,
  effective_data_type: type,
  is_type_overridden: false,
  label: null,
  unit: null,
  clinical_role: role,
  value_labels: null,
  missing_codes: [],
  description: null,
  total_count: 16,
  non_null_count: 16,
  missing_count: 0,
  null_missing_count: 0,
  sentinel_missing_count: 0,
  missing_rate: 0,
  unique_count: 4,
  unparseable_count: 0,
  quantiles: null,
  frequencies: null,
  other_count: 0,
});

const synVars: DatasetVariableProfile[] = [
  makeVar('USUBJID', 'identifier', 'primary_key'),
  makeVar('ARM', 'categorical', 'treatment_arm'),
  makeVar('AVAL', 'numeric', 'endpoint'),
  makeVar('CNSR', 'categorical', 'censoring'),
  makeVar('X', 'numeric', 'baseline_covariate'),
  makeVar('NOTE', 'text', 'general'),
];

function makeResult(options?: {
  resultId?: string;
  coxStatus?: 'ok' | 'not_estimable';
  coxReason?: string | null;
  phWarning?: boolean;
}): SurvivalResultV1 {
  const resultId = options?.resultId ?? 'sha256:syn-f09-result-001';
  const coxStatus = options?.coxStatus ?? 'ok';
  const coxReason = options?.coxReason ?? null;
  const phWarning = options?.phWarning ?? false;

  return {
    schema_version: 'icde.analysis-result.v1',
    kind: 'survival',
    method_spec_version: 'f09-r1-frozen',
    result_id: resultId,
    source: {
      project_id: 'SYN-P',
      dataset_id: 'SYN-D',
      file_id: 'SYN-F',
      raw_sha256: 'e7799efcfe2340da6229ee92652f2e7f97d5984e76442cfcba0c08bb3381c53a',
      codebook_revision: 'sha256:cb-rev',
      cohort_id: null,
      analysis_set_digest: 'sha256:d245b9ef',
      endpoint_config_digest: 'sha256:ep-cfg',
      model_set_digest: coxStatus === 'ok' ? 'sha256:d245b9ef' : null,
    },
    configuration: {
      analysis_population: 'SYN FAS',
      endpoint_name: 'SYN-OS',
      time_origin: 'Randomization',
      time_unit: 'days',
      observation_cutoff: '2026-12-01',
      subject_id_column: 'USUBJID',
      arm_column: 'ARM',
      reference_arm: 'A',
      comparison_arm: 'B',
      time_column: 'AVAL',
      status_column: 'CNSR',
      event_code: '0',
      censor_code: '1',
      zero_time_valid: false,
      covariates: [{ column_name: 'X', kind: 'numeric', reference_level: null }],
      risk_table_times: [0, 2, 4, 8],
      missing_policy: 'codebook-v1',
      km_ci_method: 'greenwood_log_log_95',
      median_plateau_rule: 'midpoint',
      logrank_method: 'two_sided_unweighted_rho0',
      cox_ties_method: 'efron',
      cox_ci_method: 'wald_95',
      ph_method: 'cox_zph_rank_efron_score',
      ph_alpha: 0.05,
    },
    subject_key: 'USUBJID',
    total_n: 16,
    total_events: 9,
    total_censored: 7,
    arms: [
      {
        arm: 'A',
        label: 'Control A',
        role: 'reference',
        n: 8,
        events: 5,
        censored: 3,
        median: {
          metric_id: 'survival/km/A/median',
          value: 5,
          ci_lower: 1,
          ci_upper: 8,
          status: 'reached',
          ci_lower_status: 'reached',
          ci_upper_status: 'reached',
        },
        curve: [
          { time: 0, n_at_risk: 8, n_events: 0, n_censored: 0, n_at_risk_after: 8, survival: 1, se: 0, ci_lower: 1, ci_upper: 1 },
          { time: 2, n_at_risk: 7, n_events: 1, n_censored: 1, n_at_risk_after: 5, survival: 0.75, se: 0.15, ci_lower: 0.3148, ci_upper: 0.9309 },
          { time: 5, n_at_risk: 3, n_events: 1, n_censored: 0, n_at_risk_after: 2, survival: 0.375, se: 0.18, ci_lower: 0.08, ci_upper: 0.72 },
          { time: 8, n_at_risk: 1, n_events: 1, n_censored: 0, n_at_risk_after: 0, survival: 0, se: 0, ci_lower: 0, ci_upper: 0 },
        ],
      },
      {
        arm: 'B',
        label: 'Treatment B',
        role: 'comparison',
        n: 8,
        events: 4,
        censored: 4,
        median: {
          metric_id: 'survival/km/B/median',
          value: 6,
          ci_lower: 2,
          ci_upper: null,
          status: 'reached',
          ci_lower_status: 'reached',
          ci_upper_status: 'not_reached',
        },
        curve: [
          { time: 0, n_at_risk: 8, n_events: 0, n_censored: 0, n_at_risk_after: 8, survival: 1, se: 0, ci_lower: 1, ci_upper: 1 },
          { time: 4, n_at_risk: 5, n_events: 1, n_censored: 1, n_at_risk_after: 3, survival: 0.6857, se: 0.17, ci_lower: 0.2128, ci_upper: 0.9121 },
          { time: 6, n_at_risk: 3, n_events: 1, n_censored: 0, n_at_risk_after: 2, survival: 0.4571, se: 0.21, ci_lower: 0.1, ci_upper: 0.79 },
          { time: 8, n_at_risk: 1, n_events: 0, n_censored: 1, n_at_risk_after: 0, survival: 0.2286, se: 0.18, ci_lower: 0.02, ci_upper: 0.61 },
        ],
      },
    ],
    risk_table: {
      times: [0, 2, 4, 8],
      arms: [
        {
          arm: 'A',
          label: 'Control A',
          role: 'reference',
          entries: [
            { time: 0, n_at_risk: 8, n_at_risk_after: 8, n_events_at_time: 0, n_censored_at_time: 0, cumulative_events: 0, cumulative_censored: 0, interval_events: 0, interval_censored: 0 },
            { time: 2, n_at_risk: 7, n_at_risk_after: 5, n_events_at_time: 1, n_censored_at_time: 1, cumulative_events: 2, cumulative_censored: 1, interval_events: 2, interval_censored: 1 },
            { time: 4, n_at_risk: 4, n_at_risk_after: 3, n_events_at_time: 0, n_censored_at_time: 1, cumulative_events: 3, cumulative_censored: 2, interval_events: 1, interval_censored: 1 },
            { time: 8, n_at_risk: 1, n_at_risk_after: 0, n_events_at_time: 1, n_censored_at_time: 0, cumulative_events: 5, cumulative_censored: 3, interval_events: 2, interval_censored: 1 },
          ],
        },
        {
          arm: 'B',
          label: 'Treatment B',
          role: 'comparison',
          entries: [
            { time: 0, n_at_risk: 8, n_at_risk_after: 8, n_events_at_time: 0, n_censored_at_time: 0, cumulative_events: 0, cumulative_censored: 0, interval_events: 0, interval_censored: 0 },
            { time: 2, n_at_risk: 7, n_at_risk_after: 6, n_events_at_time: 1, n_censored_at_time: 0, cumulative_events: 1, cumulative_censored: 1, interval_events: 1, interval_censored: 1 },
            { time: 4, n_at_risk: 5, n_at_risk_after: 3, n_events_at_time: 1, n_censored_at_time: 1, cumulative_events: 2, cumulative_censored: 3, interval_events: 1, interval_censored: 2 },
            { time: 8, n_at_risk: 1, n_at_risk_after: 0, n_events_at_time: 0, n_censored_at_time: 1, cumulative_events: 4, cumulative_censored: 4, interval_events: 2, interval_censored: 1 },
          ],
        },
      ],
    },
    logrank: {
      metric_id: 'survival/logrank/B_vs_A',
      status: 'ok',
      reason: null,
      method: 'two_sided_unweighted_rho0',
      df: 1,
      chi2: 0.347164,
      p_value: 0.555723,
      o_minus_e_comparison: -0.867677,
      variance: 2.168608,
      observed_events: { A: 5, B: 4 },
      expected_events: { A: 4.132, B: 4.868 },
    },
    cox: {
      status: coxStatus,
      reason: coxReason,
      ties_method: 'efron',
      ci_method: 'wald_95',
      analysis_set_n: 16,
      model_set_n: coxStatus === 'ok' ? 16 : 15,
      missing_covariate_count: coxStatus === 'ok' ? 0 : 1,
      missing_covariate_columns: coxStatus === 'ok' ? [] : ['X'],
      events_in_model: 9,
      max_abs_gradient: coxStatus === 'ok' ? 1e-15 : null,
      iterations: coxStatus === 'ok' ? 4 : null,
      coefficients: [
        {
          metric_id: 'survival/cox/coef/ARM[B_vs_A]',
          term: 'ARM',
          coefficient: 'ARM[B_vs_A]',
          label: 'ARM: B vs A',
          is_arm_effect: true,
          reference_level: 'A',
          comparison_level: 'B',
          beta: coxStatus === 'ok' ? -0.4435 : null,
          se: coxStatus === 'ok' ? 0.6836 : null,
          hr: coxStatus === 'ok' ? 0.6418 : null,
          ci_lower: coxStatus === 'ok' ? 0.1681 : null,
          ci_upper: coxStatus === 'ok' ? 2.4505 : null,
          z_value: coxStatus === 'ok' ? -0.6487 : null,
          p_value: coxStatus === 'ok' ? 0.5165 : null,
          status: coxStatus,
          reason: coxReason,
        },
      ],
    },
    ph_test: {
      status: coxStatus,
      reason: coxStatus === 'ok' ? null : `cox_not_estimable:${coxReason}`,
      transform: 'rank',
      method: 'cox_zph_rank_efron_score',
      alpha: 0.05,
      warning: phWarning,
      warning_message: phWarning
        ? '比例风险 (PH) 假设检验存在 P < 0.05 信号；F09-R1 不自动切换 RMST。'
        : null,
      rmst_auto_switch: false,
      coefficients: [
        {
          metric_id: 'survival/ph/coef/ARM[B_vs_A]',
          scope: 'coefficient',
          term: 'ARM',
          coefficient: 'ARM[B_vs_A]',
          label: 'ARM: B vs A',
          df: 1,
          chi2: coxStatus === 'ok' ? (phWarning ? 56.2485 : 0.1816) : null,
          p_value: coxStatus === 'ok' ? (phWarning ? 6.3867e-14 : 0.67) : null,
          warning: phWarning,
          status: coxStatus,
          reason: coxStatus === 'ok' ? null : `cox_not_estimable:${coxReason}`,
        },
      ],
      terms: [
        {
          metric_id: 'survival/ph/term/ARM',
          scope: 'term',
          term: 'ARM',
          coefficient: null,
          label: 'ARM',
          df: 1,
          chi2: coxStatus === 'ok' ? (phWarning ? 56.2485 : 0.1816) : null,
          p_value: coxStatus === 'ok' ? (phWarning ? 6.3867e-14 : 0.67) : null,
          warning: phWarning,
          status: coxStatus,
          reason: coxStatus === 'ok' ? null : `cox_not_estimable:${coxReason}`,
        },
      ],
      global_test: {
        metric_id: 'survival/ph/global',
        scope: 'global',
        term: 'GLOBAL',
        coefficient: null,
        label: 'GLOBAL',
        df: 1,
        chi2: coxStatus === 'ok' ? (phWarning ? 56.2485 : 2.1937) : null,
        p_value: coxStatus === 'ok' ? (phWarning ? 6.3867e-14 : 0.3339) : null,
        warning: phWarning,
        status: coxStatus,
        reason: coxStatus === 'ok' ? null : `cox_not_estimable:${coxReason}`,
      },
    },
    metrics: [],
    engine: { python: '3.11.11', numpy: '2.4.6', scipy: '1.15.3', pandas: '3.1.2' },
    governance_notice: 'SYN-ONLY F09-R1',
  };
}

function setInput(host: HTMLElement, label: string, value: string) {
  const el = host.querySelector<HTMLInputElement | HTMLSelectElement>(`[aria-label="${label}"]`);
  if (!el) throw new Error(`Missing control: ${label}`);
  const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, 'value')?.set?.call(el, value);
  el.dispatchEvent(new Event('input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
}

async function fillRequiredSap(host: HTMLElement) {
  await act(async () => {
    setInput(host, '终点标识', 'SYN-OS');
    setInput(host, '分析人群', 'SYN FAS');
    setInput(host, '起算点说明', 'Randomization');
    setInput(host, '时间单位', 'days');
    setInput(host, '观察截止说明', '2026-12-01');
    setInput(host, '受试者唯一键列', 'USUBJID');
    setInput(host, '分组列', 'ARM');
    setInput(host, '参照臂值', 'A');
    setInput(host, '比较臂值', 'B');
    setInput(host, '时长列', 'AVAL');
    setInput(host, '事件/删失状态列', 'CNSR');
    setInput(host, '事件编码', '0');
    setInput(host, '删失编码', '1');
  });
}

afterEach(() => {
  document.body.innerHTML = '';
  calls.requests.length = 0;
  vi.restoreAllMocks();
});

describe('F09-R1 SurvivalPanel UI, zero-recompute styling, exports, and race protection', () => {
  it('creates an R1b draft only from a matched confirmed F06 and Table 1 report', async () => {
    const sources = vi.spyOn(reportApi, 'sources').mockResolvedValue([{ draft_id: 'SYN-COHORT',
      name: 'SYN cohort', confirmed_dataset_id: 'SYN-D', confirmed_at: '2026-12-31' }]);
    const list = vi.spyOn(reportApi, 'list').mockResolvedValue([{ id: 'SYN-R1A', title: 'SYN baseline',
      locale: 'zh', status: 'verified', revision: 1, dataset_id: 'SYN-D', file_id: 'SYN-F',
      cohort_draft_id: 'SYN-COHORT', report_type: 'table1', created_at: '2026-12-31' },
    { id: 'FOREIGN', title: 'Other', locale: 'zh', status: 'verified', revision: 1,
      dataset_id: 'OTHER', file_id: 'SYN-F', cohort_draft_id: 'SYN-COHORT',
      report_type: 'table1', created_at: '2026-12-31' },
    { id: 'WRONG-FILE', title: 'Wrong file', locale: 'zh', status: 'verified', revision: 1,
      dataset_id: 'SYN-D', file_id: 'OTHER', cohort_draft_id: 'SYN-COHORT',
      report_type: 'table1', created_at: '2026-12-31' }]);
    const create = vi.spyOn(reportApi, 'createSurvivalExtension').mockResolvedValue({} as never);
    const onCreated = vi.fn();
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<SurvivalPanel projectId="SYN-P" datasetId="SYN-D"
      fileId="SYN-F" variables={synVars} onReportCreated={onCreated} />));
    await fillRequiredSap(host);
    await act(async () => { [...host.querySelectorAll('button')].find(button =>
      button.textContent?.includes('关联已确认 F06 队列'))!.click(); });
    expect(sources).toHaveBeenCalledWith('SYN-P', 'SYN-D');
    await act(async () => setInput(host, '绑定已确认 F06 队列', 'SYN-COHORT'));
    await act(async () => { [...host.querySelectorAll('button')].find(button =>
      button.textContent?.includes('运行生存分析'))!.click(); });
    await act(async () => calls.requests[0].resolve(makeResult()));
    await act(async () => { [...host.querySelectorAll('button')].find(button =>
      button.textContent?.includes('选择同源 Table 1 报告'))!.click(); });
    expect(list).toHaveBeenCalledWith('SYN-P');
    expect(host.textContent).toContain('SYN baseline');
    expect(host.textContent).not.toContain('Other');
    expect(host.textContent).not.toContain('Wrong file');
    await act(async () => { [...host.querySelectorAll('button')].find(button =>
      button.textContent?.includes('生成生存报告草稿'))!.click(); });
    expect(create).toHaveBeenCalledWith('SYN-P', 'SYN-R1A',
      expect.objectContaining({ cohort_draft_id: 'SYN-COHORT', event_code: '0', censor_code: '1' }),
      'zh', 'SYN survival report');
    expect(onCreated).toHaveBeenCalledOnce();
    await act(async () => root.unmount());
  });
  it('validates explicit SAP fields, masks free-text columns, and defaults zero_time_valid to false', async () => {
    const host = document.createElement('div');
    document.body.append(host);
    const root = createRoot(host);
    await act(async () =>
      root.render(<SurvivalPanel projectId="SYN-P" datasetId="SYN-D" fileId="SYN-F" variables={synVars} />),
    );

    // Free-text NOTE is excluded from structured selectors and explicitly noted
    expect(host.textContent).toContain('NOTE');
    const timeSelect = host.querySelector<HTMLSelectElement>('select[aria-label="时长列"]')!;
    expect([...timeSelect.options].some((o) => o.value === 'NOTE')).toBe(false);

    // zero_time_valid explicitly starts unchecked
    const zeroCheckbox = host.querySelector<HTMLInputElement>('input[aria-label="SAP 明确定义零时长有效"]')!;
    expect(zeroCheckbox.checked).toBe(false);

    // Submitting without SAP fields fails client-side with 0 API calls
    await act(async () => {
      [...host.querySelectorAll('button')].find((b) => b.textContent?.includes('运行生存分析'))!.click();
    });
    expect(calls.requests).toHaveLength(0);
    expect(host.querySelector('[role="alert"]')?.textContent).toContain('请完整填写显式 SAP 端点参数');

    await act(async () => root.unmount());
  });

  it('renders KM + risk table + Cox forest + PH warning and restyles with ZERO extra backend calls', async () => {
    const createObjectURL = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:syn-svg');
    const revokeObjectURL = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => undefined);

    const host = document.createElement('div');
    document.body.append(host);
    const root = createRoot(host);
    await act(async () =>
      root.render(<SurvivalPanel projectId="SYN-P" datasetId="SYN-D" fileId="SYN-F" variables={synVars} />),
    );
    await fillRequiredSap(host);
    await act(async () => {
      [...host.querySelectorAll('button')].find((b) => b.textContent?.includes('运行生存分析'))!.click();
    });
    expect(calls.requests).toHaveLength(1);
    expect(calls.requests[0].payload.zero_time_valid).toBe(false);

    await act(async () => {
      calls.requests[0].resolve(makeResult({ phWarning: true }));
    });

    // KM SVG, NR median bound, auditable risk table (P2-2: SYN-16 Arm A t=2 -> N(t-)=7, N(t+)=5, 1 event, 1 censor), Cox forest SVG, and PH warning rendered
    expect(host.querySelector('[data-testid="km-svg-container"] svg')?.getAttribute('data-result-id')).toBe(
      'sha256:syn-f09-result-001',
    );
    expect(host.querySelector('[data-testid="forest-svg-container"] svg')?.getAttribute('data-result-id')).toBe(
      'sha256:syn-f09-result-001',
    );
    const riskTable = host.querySelector('table[aria-label="在险人数表"]')!;
    expect(riskTable.getAttribute('data-result-id')).toBe('sha256:syn-f09-result-001');
    const armAT2Cell = riskTable.querySelector('tr[data-risk-arm="A"] td[data-risk-time="2"]')!;
    expect(armAT2Cell.textContent).toContain('N(t-)=7');
    expect(armAT2Cell.textContent).toContain('N(t+)=5');
    expect(armAT2Cell.textContent).toContain('事件 1 / 删失 1');
    expect(armAT2Cell.textContent).toContain('累计 [2/1]');
    expect(host.textContent).toContain('NR');
    expect(host.textContent).toContain('比例风险 (PH) 假设违背警示');
    expect(host.textContent).toContain('不自动切换 RMST');

    // Modify title, palette, legend, and toggles -> 0 extra backend calls!
    await act(async () => {
      setInput(host, '图标题', '定制生存图标题');
      setInput(host, '双臂配色', 'clinical_blue');
      setInput(host, '比较臂图例', '新方案组');
      setInput(host, '图例位置', 'bottom-left');
    });
    expect(calls.requests).toHaveLength(1);
    const updatedSvg = host.querySelector('[data-testid="km-svg-container"]')?.innerHTML ?? '';
    expect(updatedSvg).toContain('定制生存图标题');
    expect(updatedSvg).toContain('新方案组');
    expect(updatedSvg).toContain('#1D4ED8');

    // Export KM SVG bound to result_id
    await act(async () => {
      [...host.querySelectorAll('button')].find((b) => b.textContent?.includes('导出 KM SVG'))!.click();
    });
    expect(createObjectURL).toHaveBeenCalledOnce();
    expect(revokeObjectURL).toHaveBeenCalledOnce();
    expect(host.textContent).toContain('sha256:syn-f09-result-001');
    expect(calls.requests).toHaveLength(1);

    await act(async () => root.unmount());
  });

  it('keeps KM curve and risk table visible when Cox is not_estimable', async () => {
    const host = document.createElement('div');
    document.body.append(host);
    const root = createRoot(host);
    await act(async () =>
      root.render(<SurvivalPanel projectId="SYN-P" datasetId="SYN-D" fileId="SYN-F" variables={synVars} />),
    );
    await fillRequiredSap(host);
    await act(async () => {
      [...host.querySelectorAll('button')].find((b) => b.textContent?.includes('运行生存分析'))!.click();
    });
    await act(async () => {
      calls.requests[0].resolve(
        makeResult({ coxStatus: 'not_estimable', coxReason: 'missing_covariate_values' }),
      );
    });

    expect(host.querySelector('[data-testid="km-svg-container"] svg')).toBeTruthy();
    expect(host.querySelector('table[aria-label="在险人数表"]')).toBeTruthy();
    expect(host.querySelector('[data-testid="forest-svg-container"]')).toBeNull();
    expect(host.textContent).toContain('Cox 模型不可估计');
    expect(host.textContent).toContain('协变量存在缺失值');

    await act(async () => root.unmount());
  });

  it('aborts and discards a late response after project/file switch', async () => {
    const host = document.createElement('div');
    document.body.append(host);
    const root = createRoot(host);
    await act(async () =>
      root.render(<SurvivalPanel projectId="SYN-P1" datasetId="SYN-D" fileId="SYN-F1" variables={synVars} />),
    );
    await fillRequiredSap(host);
    await act(async () => {
      [...host.querySelectorAll('button')].find((b) => b.textContent?.includes('运行生存分析'))!.click();
    });
    expect(calls.requests).toHaveLength(1);
    expect(calls.requests[0].signal?.aborted).toBe(false);

    // Switch project before response arrives
    await act(async () =>
      root.render(<SurvivalPanel projectId="SYN-P2" datasetId="SYN-D" fileId="SYN-F2" variables={synVars} />),
    );
    expect(calls.requests[0].signal?.aborted).toBe(true);

    // Late response resolves -> must NOT render into new project!
    await act(async () => {
      calls.requests[0].resolve(makeResult({ resultId: 'sha256:STALE-OLD-PROJECT' }));
    });
    expect(host.textContent).not.toContain('STALE-OLD-PROJECT');
    expect(host.querySelector('[data-testid="km-svg-container"]')).toBeNull();

    await act(async () => root.unmount());
  });

  it('builds valid self-contained KM and Forest SVG strings bound to result_id', () => {
    const res = makeResult();
    const style = defaultSurvivalStyle(res);
    const kmSvg = buildKmRiskSvg(res, style);
    const forestSvg = buildForestSvg(res, style);
    expect(kmSvg).toContain('data-result-id="sha256:syn-f09-result-001"');
    expect(kmSvg).toContain('在险人数 N(t-)');
    expect(kmSvg).toContain('#E42313');
    expect(forestSvg).toContain('data-result-id="sha256:syn-f09-result-001"');
    expect(forestSvg).toContain('ARM: B vs A');
  });

  it('exports high-resolution PNG bound to result_id without triggering backend recomputation', async () => {
    const createObjectURL = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:syn-png');
    const revokeObjectURL = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => undefined);
    const origImage = globalThis.Image;
    class MockImage {
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      set src(_val: string) {
        queueMicrotask(() => this.onload?.());
      }
    }
    vi.stubGlobal('Image', MockImage);
    const fakeCtx = { fillStyle: '', fillRect: vi.fn(), scale: vi.fn(), drawImage: vi.fn() };
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(fakeCtx as unknown as CanvasRenderingContext2D);
    vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation((cb) => {
      cb(new Blob([new Uint8Array([137, 80, 78, 71])], { type: 'image/png' }));
    });

    try {
      const host = document.createElement('div');
      document.body.append(host);
      const root = createRoot(host);
      await act(async () =>
        root.render(<SurvivalPanel projectId="SYN-P" datasetId="SYN-D" fileId="SYN-F" variables={synVars} />),
      );
      await fillRequiredSap(host);
      await act(async () => {
        [...host.querySelectorAll('button')].find((b) => b.textContent?.includes('运行生存分析'))!.click();
      });
      await act(async () => {
        calls.requests[0].resolve(makeResult());
      });
      await act(async () => {
        [...host.querySelectorAll('button')].find((b) => b.textContent?.includes('导出 KM PNG'))!.click();
      });
      expect(calls.requests).toHaveLength(1);
      expect(fakeCtx.scale).toHaveBeenCalledWith(2, 2);
      expect(createObjectURL).toHaveBeenCalledTimes(2);
      expect(revokeObjectURL).toHaveBeenCalledTimes(2);
      expect(host.textContent).toContain('高分辨率');
      expect(host.textContent).toContain('sha256:syn-f09-result-001');
      await act(async () => root.unmount());
    } finally {
      vi.stubGlobal('Image', origImage);
    }
  });
});
