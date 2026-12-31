import { useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, Download, Plus, Trash2 } from 'lucide-react';
import type { DatasetVariableProfile } from '../../types';
import type {
  CovariateKind,
  SurvivalChartStyle,
  SurvivalCovariateSpec,
  SurvivalPaletteId,
  SurvivalRequestV1,
  SurvivalResultV1,
} from '../../types/survivalResult';
import { getSurvivalResult } from '../../services/survivalApi';
import { reportApi, type ReportSource } from '../../services/reportApi';
import {
  buildForestSvg,
  buildKmRiskSvg,
  defaultSurvivalStyle,
  exportPngFromSvg,
  exportSvgMarkup,
  formatAxisTime,
  formatMedianSummary,
  formatNum,
  formatPValue,
  SURVIVAL_PALETTES,
  translateReason,
} from '../../utils/survivalPresentation';

interface Props {
  projectId: string;
  datasetId: string;
  fileId: string;
  variables: DatasetVariableProfile[];
  onReportCreated?: () => void;
}

interface CovariateDraft {
  id: number;
  column_name: string;
  kind: CovariateKind;
  reference_level: string;
}

export function SurvivalPanel({ projectId, datasetId, fileId, variables, onReportCreated }: Props) {
  // Explicit SAP endpoint configuration (never auto-guessed from AVAL/CNSR/TIME column names)
  const [endpointName, setEndpointName] = useState('');
  const [analysisPopulation, setAnalysisPopulation] = useState('');
  const [timeOrigin, setTimeOrigin] = useState('');
  const [timeUnit, setTimeUnit] = useState('');
  const [observationCutoff, setObservationCutoff] = useState('');
  const [subjectIdColumn, setSubjectIdColumn] = useState('');
  const [armColumn, setArmColumn] = useState('');
  const [referenceArm, setReferenceArm] = useState('');
  const [comparisonArm, setComparisonArm] = useState('');
  const [timeColumn, setTimeColumn] = useState('');
  const [statusColumn, setStatusColumn] = useState('');
  const [eventCode, setEventCode] = useState('');
  const [censorCode, setCensorCode] = useState('');
  const [zeroTimeValid, setZeroTimeValid] = useState(false);
  const [riskTimesText, setRiskTimesText] = useState('');
  const [covariateDrafts, setCovariateDrafts] = useState<CovariateDraft[]>([]);
  const [cohortSources, setCohortSources] = useState<ReportSource[] | null>(null);
  const [cohortDraftId, setCohortDraftId] = useState('');
  const [cohortBusy, setCohortBusy] = useState(false);

  const [result, setResult] = useState<SurvivalResultV1 | null>(null);
  const [lastRequest, setLastRequest] = useState<SurvivalRequestV1 | null>(null);
  const [baseReports, setBaseReports] = useState<Array<{ id: string; title: string }>>([]);
  const [baseReportsLoaded, setBaseReportsLoaded] = useState(false);
  const [baseReportId, setBaseReportId] = useState('');
  const [reportLocale, setReportLocale] = useState<'zh' | 'en'>('zh');
  const [reportTitle, setReportTitle] = useState('SYN survival report');
  const [reportBusy, setReportBusy] = useState(false);
  const [chartStyle, setChartStyle] = useState<SurvivalChartStyle | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [exportNotice, setExportNotice] = useState('');

  const activeReqRef = useRef<{ controller: AbortController; ticket: number } | null>(null);
  const ticketRef = useRef(0);
  const covIdRef = useRef(1);

  const sourceKey = JSON.stringify([projectId, datasetId, fileId, variables]);

  const disallowedColumns = useMemo(
    () =>
      variables
        .filter((v) => v.effective_data_type === 'text' || v.effective_data_type === 'date')
        .map((v) => v.column_name),
    [variables],
  );

  const structuredNonPkVariables = useMemo(
    () =>
      variables.filter(
        (v) =>
          v.clinical_role !== 'primary_key' &&
          v.effective_data_type !== 'text' &&
          v.effective_data_type !== 'date',
      ),
    [variables],
  );

  const timeCandidateVariables = useMemo(
    () => structuredNonPkVariables.filter((v) => v.effective_data_type !== 'identifier'),
    [structuredNonPkVariables],
  );

  const covariateCandidateVariables = useMemo(
    () =>
      structuredNonPkVariables.filter(
        (v) =>
          v.effective_data_type !== 'identifier' &&
          ![subjectIdColumn, armColumn, timeColumn, statusColumn].includes(v.column_name),
      ),
    [structuredNonPkVariables, subjectIdColumn, armColumn, timeColumn, statusColumn],
  );

  const invalidateResult = () => {
    ticketRef.current += 1;
    activeReqRef.current?.controller.abort();
    activeReqRef.current = null;
    setResult(null);
    setLastRequest(null);
    setBaseReports([]);
    setBaseReportsLoaded(false);
    setBaseReportId('');
    setChartStyle(null);
    setError('');
    setExportNotice('');
    setLoading(false);
  };

  // Full reset when project / dataset / file / codebook changes (prevents cross-project / stale backfill)
  useEffect(() => {
    ticketRef.current += 1;
    activeReqRef.current?.controller.abort();
    activeReqRef.current = null;
    setResult(null);
    setLastRequest(null);
    setBaseReports([]);
    setBaseReportsLoaded(false);
    setBaseReportId('');
    setChartStyle(null);
    setError('');
    setExportNotice('');
    setLoading(false);
    setCohortSources(null);
    setCohortDraftId('');
    setEndpointName('');
    setAnalysisPopulation('');
    setTimeOrigin('');
    setTimeUnit('');
    setObservationCutoff('');
    setSubjectIdColumn('');
    setArmColumn('');
    setReferenceArm('');
    setComparisonArm('');
    setTimeColumn('');
    setStatusColumn('');
    setEventCode('');
    setCensorCode('');
    setZeroTimeValid(false);
    setRiskTimesText('');
    setCovariateDrafts([]);
  }, [sourceKey]);

  useEffect(
    () => () => {
      ticketRef.current += 1;
      activeReqRef.current?.controller.abort();
    },
    [],
  );

  const loadConfirmedCohorts = async () => {
    const ticket = ticketRef.current;
    setCohortBusy(true);
    setError('');
    try {
      const list = await reportApi.sources(projectId, datasetId);
      if (ticket === ticketRef.current) {
        setCohortSources(list);
      }
    } catch (cause) {
      if (ticket === ticketRef.current) {
        setError(cause instanceof Error ? cause.message : '无法加载已确认 F06 队列');
      }
    } finally {
      if (ticket === ticketRef.current) setCohortBusy(false);
    }
  };

  const addCovariate = () => {
    invalidateResult();
    const id = covIdRef.current++;
    setCovariateDrafts((prev) => [...prev, { id, column_name: '', kind: 'numeric', reference_level: '' }]);
  };

  const updateCovariate = (id: number, patch: Partial<CovariateDraft>) => {
    invalidateResult();
    setCovariateDrafts((prev) => prev.map((row) => (row.id === id ? { ...row, ...patch } : row)));
  };

  const removeCovariate = (id: number) => {
    invalidateResult();
    setCovariateDrafts((prev) => prev.filter((row) => row.id !== id));
  };

  const handleRun = async () => {
    invalidateResult();

    // Explicit SAP completeness check
    const missingFields: string[] = [];
    if (!endpointName.trim()) missingFields.push('终点标识');
    if (!analysisPopulation.trim()) missingFields.push('分析人群');
    if (!timeOrigin.trim()) missingFields.push('起算点说明');
    if (!timeUnit.trim()) missingFields.push('时间单位');
    if (!observationCutoff.trim()) missingFields.push('观察截止说明');
    if (!subjectIdColumn.trim()) missingFields.push('受试者唯一键列');
    if (!armColumn.trim()) missingFields.push('分组列');
    if (!referenceArm.trim()) missingFields.push('参照臂值');
    if (!comparisonArm.trim()) missingFields.push('比较臂值');
    if (!timeColumn.trim()) missingFields.push('时长列');
    if (!statusColumn.trim()) missingFields.push('事件/删失状态列');
    if (!eventCode.trim()) missingFields.push('事件编码');
    if (!censorCode.trim()) missingFields.push('删失编码');

    if (missingFields.length > 0) {
      setError(`请完整填写显式 SAP 端点参数：${missingFields.join('、')}`);
      return;
    }
    if (referenceArm.trim() === comparisonArm.trim()) {
      setError('参照臂与比较臂取值不能相同');
      return;
    }
    if (eventCode.trim() === censorCode.trim()) {
      setError('事件编码与删失编码必须互斥');
      return;
    }

    const covariates: SurvivalCovariateSpec[] = [];
    for (const draft of covariateDrafts) {
      if (!draft.column_name.trim()) {
        setError('请为所有已添加的协变量选择列名，或删除空白协变量行');
        return;
      }
      if (draft.kind === 'categorical' && !draft.reference_level.trim()) {
        setError(`分类协变量 ${draft.column_name} 必须显式指定参照水平`);
        return;
      }
      covariates.push({
        column_name: draft.column_name.trim(),
        kind: draft.kind,
        reference_level: draft.kind === 'categorical' ? draft.reference_level.trim() : null,
      });
    }

    let riskTableTimes: number[] | null = null;
    if (riskTimesText.trim()) {
      const parsed = riskTimesText
        .split(/[,，\s]+/)
        .map((s) => s.trim())
        .filter(Boolean)
        .map((s) => Number(s));
      if (parsed.length === 0 || parsed.some((v) => !Number.isFinite(v) || v < 0)) {
        setError('风险表展示时点必须为非负有限数字（逗号分隔）');
        return;
      }
      riskTableTimes = parsed;
    }

    const payload: SurvivalRequestV1 = {
      project_id: projectId,
      dataset_id: datasetId,
      file_id: fileId,
      cohort_draft_id: cohortDraftId.trim() || null,
      analysis_population: analysisPopulation.trim(),
      endpoint_name: endpointName.trim(),
      time_origin: timeOrigin.trim(),
      time_unit: timeUnit.trim(),
      observation_cutoff: observationCutoff.trim(),
      subject_id_column: subjectIdColumn.trim(),
      arm_column: armColumn.trim(),
      reference_arm: referenceArm.trim(),
      comparison_arm: comparisonArm.trim(),
      time_column: timeColumn.trim(),
      status_column: statusColumn.trim(),
      event_code: eventCode.trim(),
      censor_code: censorCode.trim(),
      zero_time_valid: zeroTimeValid,
      covariates,
      risk_table_times: riskTableTimes,
    };

    const controller = new AbortController();
    const ticket = ticketRef.current;
    activeReqRef.current = { controller, ticket };
    setLoading(true);
    try {
      const response = await getSurvivalResult(payload, controller.signal);
      if (activeReqRef.current?.ticket === ticket && !controller.signal.aborted) {
        setResult(response);
        setLastRequest(payload);
        setChartStyle(defaultSurvivalStyle(response));
      }
    } catch (cause) {
      if (activeReqRef.current?.ticket === ticket && !controller.signal.aborted) {
        setError(cause instanceof Error ? cause.message : '生存分析计算失败');
      }
    } finally {
      if (activeReqRef.current?.ticket === ticket) {
        activeReqRef.current = null;
        setLoading(false);
      }
    }
  };

  // Pure client-side SVG generation — NEVER triggers backend recalculation!
  const kmSvgMarkup = useMemo(
    () => (result && chartStyle ? buildKmRiskSvg(result, chartStyle) : ''),
    [result, chartStyle],
  );
  const forestSvgMarkup = useMemo(
    () => (result && chartStyle && result.cox.status === 'ok' ? buildForestSvg(result, chartStyle) : ''),
    [result, chartStyle],
  );

  const updateStyle = (patch: Partial<SurvivalChartStyle>) => {
    setExportNotice('');
    setChartStyle((prev) => (prev ? { ...prev, ...patch } : prev));
  };

  const loadBaseReports = async () => {
    if (!lastRequest?.cohort_draft_id) {
      setError('生存报告必须先绑定已确认 F06 队列。');
      return;
    }
    const ticket = ticketRef.current;
    setReportBusy(true); setError('');
    try {
      const reports = await reportApi.list(projectId);
      if (ticket !== ticketRef.current) return;
      const matches = reports.filter(item => item.report_type === 'table1' &&
        item.dataset_id === datasetId && item.file_id === fileId &&
        item.cohort_draft_id === lastRequest.cohort_draft_id && item.status !== 'stale');
      setBaseReports(matches);
      setBaseReportsLoaded(true);
      setBaseReportId(matches[0]?.id || '');
    } catch (cause) {
      if (ticket === ticketRef.current) setError(String(cause));
    } finally { if (ticket === ticketRef.current) setReportBusy(false); }
  };

  const createSurvivalReport = async () => {
    if (!lastRequest || !baseReportId) return;
    const ticket = ticketRef.current;
    setReportBusy(true); setError('');
    try {
      await reportApi.createSurvivalExtension(projectId, baseReportId, lastRequest,
        reportLocale, reportTitle);
      if (ticket === ticketRef.current) onReportCreated?.();
    } catch (cause) {
      if (ticket === ticketRef.current) setError(String(cause));
    } finally { if (ticket === ticketRef.current) setReportBusy(false); }
  };

  const handleExportSvg = (kind: 'km' | 'forest') => {
    if (!result) return;
    const svg = kind === 'km' ? kmSvgMarkup : forestSvgMarkup;
    if (!svg) return;
    const shortId = result.result_id.replace('sha256:', '').slice(0, 12);
    const filename = `icde-f09-${kind}-${shortId}.svg`;
    exportSvgMarkup(svg, filename);
    setExportNotice(`已导出 ${filename}（绑定 ${result.result_id}）`);
  };

  const handleExportPng = async (kind: 'km' | 'forest') => {
    if (!result) return;
    const svg = kind === 'km' ? kmSvgMarkup : forestSvgMarkup;
    if (!svg) return;
    const shortId = result.result_id.replace('sha256:', '').slice(0, 12);
    const filename = `icde-f09-${kind}-${shortId}.png`;
    try {
      await exportPngFromSvg(svg, filename, 2);
      setExportNotice(`已导出高分辨率 ${filename}（绑定 ${result.result_id}）`);
    } catch (cause) {
      setExportNotice(cause instanceof Error ? cause.message : 'PNG 导出失败');
    }
  };

  return (
    <section className="overflow-auto p-5 space-y-5 bg-background text-foreground" aria-label="F09 生存分析工作区">
      <header className="border-b border-border pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-lg font-semibold tracking-tight text-foreground">
              生存分析 · F09-R1（两臂单终点）
            </h2>
            <p className="text-xs text-muted mt-0.5">
              显式 SAP 端点门禁（绝不自动推测 AVAL/CNSR/TIME）；Greenwood log-log 95% CI、0.5 平台中点、rho=0 Log-rank、无惩罚 Efron Cox 与 R survival 3.8-12 精确 rank PH 检验。
            </p>
          </div>
          <span className="text-[11px] font-mono px-2 py-0.5 rounded border border-[#E42313]/30 bg-[#E42313]/5 text-[#E42313]">
            SYN-ONLY · f09-r1-frozen
          </span>
        </div>
      </header>

      {disallowedColumns.length > 0 && (
        <div className="text-xs px-3 py-2 rounded border border-border bg-surface text-muted">
          已依据 #17 变量字典屏蔽不适用于生存端点/协变量的自由文本或日期列：{disallowedColumns.join(', ')}
        </div>
      )}

      {/* Explicit SAP Endpoint Configuration Form */}
      <div className="border border-border rounded-lg p-4 bg-surface/40 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-foreground">1. 显式 SAP 端点与编码声明（全部必填）</h3>
          <button
            type="button"
            onClick={() => void loadConfirmedCohorts()}
            disabled={cohortBusy}
            className="text-xs px-2.5 py-1 rounded border border-border bg-background hover:bg-gray-50"
          >
            {cohortBusy ? '加载队列中…' : '关联已确认 F06 队列（可选）'}
          </button>
        </div>

        {cohortSources && (
          <div className="text-xs bg-background border border-border rounded p-2.5">
            {cohortSources.length === 0 ? (
              <span className="text-muted">当前分析数据集无已确认 F06 队列，将使用全表分析集。</span>
            ) : (
              <label className="block">
                绑定已确认 F06 队列（可选）
                <select
                  aria-label="绑定已确认 F06 队列"
                  value={cohortDraftId}
                  onChange={(e) => {
                    invalidateResult();
                    setCohortDraftId(e.target.value);
                  }}
                  className="block mt-1 w-full max-w-md border border-border rounded px-2 py-1 bg-background"
                >
                  <option value="">不绑定（全表分析集）</option>
                  {cohortSources.map((src) => (
                    <option key={src.draft_id} value={src.draft_id}>
                      {src.name} ({src.draft_id})
                    </option>
                  ))}
                </select>
              </label>
            )}
          </div>
        )}

        <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
          <label className="block space-y-1">
            <span className="font-medium">终点标识 *</span>
            <input
              aria-label="终点标识"
              type="text"
              value={endpointName}
              onChange={(e) => {
                invalidateResult();
                setEndpointName(e.target.value);
              }}
              placeholder="如: SYN-OS / SYN-PFS"
              className="w-full px-2.5 py-1.5 rounded border border-border bg-background"
            />
          </label>
          <label className="block space-y-1">
            <span className="font-medium">分析人群 *</span>
            <input
              aria-label="分析人群"
              type="text"
              value={analysisPopulation}
              onChange={(e) => {
                invalidateResult();
                setAnalysisPopulation(e.target.value);
              }}
              placeholder="如: FAS 全分析集"
              className="w-full px-2.5 py-1.5 rounded border border-border bg-background"
            />
          </label>
          <label className="block space-y-1">
            <span className="font-medium">起算点说明 *</span>
            <input
              aria-label="起算点说明"
              type="text"
              value={timeOrigin}
              onChange={(e) => {
                invalidateResult();
                setTimeOrigin(e.target.value);
              }}
              placeholder="如: 随机日期 / 首次给药日期"
              className="w-full px-2.5 py-1.5 rounded border border-border bg-background"
            />
          </label>
          <label className="block space-y-1">
            <span className="font-medium">时间单位 *</span>
            <input
              aria-label="时间单位"
              type="text"
              value={timeUnit}
              onChange={(e) => {
                invalidateResult();
                setTimeUnit(e.target.value);
              }}
              placeholder="如: days / months"
              className="w-full px-2.5 py-1.5 rounded border border-border bg-background"
            />
          </label>
          <label className="block space-y-1">
            <span className="font-medium">观察截止说明 *</span>
            <input
              aria-label="观察截止说明"
              type="text"
              value={observationCutoff}
              onChange={(e) => {
                invalidateResult();
                setObservationCutoff(e.target.value);
              }}
              placeholder="如: 2026-12-01 数据截止"
              className="w-full px-2.5 py-1.5 rounded border border-border bg-background"
            />
          </label>
          <label className="block space-y-1">
            <span className="font-medium">风险表展示时点（可选，逗号分隔）</span>
            <input
              aria-label="风险表展示时点"
              type="text"
              value={riskTimesText}
              onChange={(e) => {
                invalidateResult();
                setRiskTimesText(e.target.value);
              }}
              placeholder="留空自动生成，如: 0, 5, 10, 20"
              className="w-full px-2.5 py-1.5 rounded border border-border bg-background"
            />
          </label>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs border-t border-border pt-3">
          <label className="block space-y-1">
            <span className="font-medium">受试者唯一键列 *</span>
            <select
              aria-label="受试者唯一键列"
              value={subjectIdColumn}
              onChange={(e) => {
                invalidateResult();
                setSubjectIdColumn(e.target.value);
              }}
              className="w-full px-2.5 py-1.5 rounded border border-border bg-background"
            >
              <option value="">请选择受试者键列</option>
              {variables.map((v) => (
                <option key={v.column_name} value={v.column_name}>
                  {v.column_name} {v.label ? `(${v.label})` : ''}
                </option>
              ))}
            </select>
          </label>

          <label className="block space-y-1">
            <span className="font-medium">分组列（两臂） *</span>
            <select
              aria-label="分组列"
              value={armColumn}
              onChange={(e) => {
                invalidateResult();
                setArmColumn(e.target.value);
              }}
              className="w-full px-2.5 py-1.5 rounded border border-border bg-background"
            >
              <option value="">请选择分组列</option>
              {structuredNonPkVariables.map((v) => (
                <option key={v.column_name} value={v.column_name}>
                  {v.column_name} {v.label ? `(${v.label})` : ''}
                </option>
              ))}
            </select>
          </label>

          <div className="grid grid-cols-2 gap-2">
            <label className="block space-y-1">
              <span className="font-medium">参照臂值 *</span>
              <input
                aria-label="参照臂值"
                type="text"
                value={referenceArm}
                onChange={(e) => {
                  invalidateResult();
                  setReferenceArm(e.target.value);
                }}
                placeholder="如: A"
                className="w-full px-2 py-1.5 rounded border border-border bg-background"
              />
            </label>
            <label className="block space-y-1">
              <span className="font-medium">比较臂值 *</span>
              <input
                aria-label="比较臂值"
                type="text"
                value={comparisonArm}
                onChange={(e) => {
                  invalidateResult();
                  setComparisonArm(e.target.value);
                }}
                placeholder="如: B"
                className="w-full px-2 py-1.5 rounded border border-border bg-background"
              />
            </label>
          </div>

          <label className="block space-y-1">
            <span className="font-medium">时长列 *</span>
            <select
              aria-label="时长列"
              value={timeColumn}
              onChange={(e) => {
                invalidateResult();
                setTimeColumn(e.target.value);
              }}
              className="w-full px-2.5 py-1.5 rounded border border-border bg-background"
            >
              <option value="">请选择时长列</option>
              {timeCandidateVariables.map((v) => (
                <option key={v.column_name} value={v.column_name}>
                  {v.column_name} ({v.effective_data_type})
                </option>
              ))}
            </select>
          </label>

          <label className="block space-y-1">
            <span className="font-medium">事件/删失状态列 *</span>
            <select
              aria-label="事件/删失状态列"
              value={statusColumn}
              onChange={(e) => {
                invalidateResult();
                setStatusColumn(e.target.value);
              }}
              className="w-full px-2.5 py-1.5 rounded border border-border bg-background"
            >
              <option value="">请选择状态列</option>
              {structuredNonPkVariables.map((v) => (
                <option key={v.column_name} value={v.column_name}>
                  {v.column_name} ({v.effective_data_type})
                </option>
              ))}
            </select>
          </label>

          <div className="grid grid-cols-2 gap-2">
            <label className="block space-y-1">
              <span className="font-medium">事件编码 *</span>
              <input
                aria-label="事件编码"
                type="text"
                value={eventCode}
                onChange={(e) => {
                  invalidateResult();
                  setEventCode(e.target.value);
                }}
                placeholder="如: 0 (CDISC)"
                className="w-full px-2 py-1.5 rounded border border-border bg-background"
              />
            </label>
            <label className="block space-y-1">
              <span className="font-medium">删失编码 *</span>
              <input
                aria-label="删失编码"
                type="text"
                value={censorCode}
                onChange={(e) => {
                  invalidateResult();
                  setCensorCode(e.target.value);
                }}
                placeholder="如: 1 (CDISC)"
                className="w-full px-2 py-1.5 rounded border border-border bg-background"
              />
            </label>
          </div>
        </div>

        <label className="inline-flex items-center gap-2 text-xs font-medium text-foreground">
          <input
            aria-label="SAP 明确定义零时长有效"
            type="checkbox"
            checked={zeroTimeValid}
            onChange={(e) => {
              invalidateResult();
              setZeroTimeValid(e.target.checked);
            }}
          />
          SAP 明确定义零时长 (time = 0) 有效（默认关闭；未勾选时遇到 time = 0 将 422 阻断）
        </label>

        {/* Pre-specified Cox covariates */}
        <div className="border-t border-border pt-3 space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-foreground">
              预指定 Cox 调整协变量（可选；不自动筛选）
            </span>
            <button
              type="button"
              onClick={addCovariate}
              className="inline-flex items-center gap-1 text-xs px-2 py-1 rounded border border-border bg-background hover:bg-gray-50"
            >
              <Plus size={12} />
              添加协变量
            </button>
          </div>
          {covariateDrafts.map((cov, idx) => (
            <div key={cov.id} className="flex flex-wrap items-center gap-2 text-xs">
              <select
                aria-label={`协变量 ${idx + 1} 列名`}
                value={cov.column_name}
                onChange={(e) => updateCovariate(cov.id, { column_name: e.target.value })}
                className="border border-border rounded px-2 py-1 bg-background"
              >
                <option value="">选择协变量列</option>
                {covariateCandidateVariables.map((v) => (
                  <option key={v.column_name} value={v.column_name}>
                    {v.column_name} ({v.effective_data_type})
                  </option>
                ))}
              </select>
              <select
                aria-label={`协变量 ${idx + 1} 类型`}
                value={cov.kind}
                onChange={(e) =>
                  updateCovariate(cov.id, {
                    kind: e.target.value as CovariateKind,
                    reference_level: e.target.value === 'numeric' ? '' : cov.reference_level,
                  })
                }
                className="border border-border rounded px-2 py-1 bg-background"
              >
                <option value="numeric">数值型 (numeric)</option>
                <option value="categorical">分类/多水平 (categorical)</option>
              </select>
              {cov.kind === 'categorical' && (
                <input
                  aria-label={`协变量 ${idx + 1} 参照水平`}
                  type="text"
                  value={cov.reference_level}
                  onChange={(e) => updateCovariate(cov.id, { reference_level: e.target.value })}
                  placeholder="参照水平 (如: 0 / I)"
                  className="border border-border rounded px-2 py-1 bg-background w-36"
                />
              )}
              <button
                type="button"
                onClick={() => removeCovariate(cov.id)}
                className="p-1 text-muted hover:text-[#E42313]"
                title="移除协变量"
              >
                <Trash2 size={13} />
              </button>
            </div>
          ))}
        </div>

        <div className="flex items-center gap-3 pt-1">
          <button
            type="button"
            onClick={() => void handleRun()}
            disabled={loading}
            className="px-4 py-2 text-xs font-semibold rounded bg-[#E42313] text-white hover:bg-[#c81e10] disabled:opacity-50"
          >
            {loading ? '正在计算生存分析…' : '运行生存分析'}
          </button>
          <span className="text-[11px] text-muted">只读计算，不修改 RAW 文件或数据库。</span>
        </div>
      </div>

      {error && (
        <div role="alert" className="px-3 py-2.5 rounded border border-[#E42313] bg-red-50 text-xs text-[#E42313]">
          {error}
        </div>
      )}

      {/* Results Area */}
      {result && chartStyle && (
        <div className="space-y-5" data-result-id={result.result_id}>
          {/* Provenance summary */}
          <div className="rounded-lg border border-border bg-surface/50 px-3.5 py-2.5 text-[11px] font-mono text-muted space-y-1">
            <div className="flex flex-wrap gap-x-4 gap-y-1 text-foreground font-semibold">
              <span>N = {result.total_n}</span>
              <span>事件 = {result.total_events}</span>
              <span>删失 = {result.total_censored}</span>
              <span>主键 = {result.subject_key}</span>
              {result.source.cohort_id && <span>已确认队列 = {result.source.cohort_id}</span>}
            </div>
            <div>result_id: {result.result_id}</div>
            <div>
              raw_sha256: {result.source.raw_sha256} · analysis_set: {result.source.analysis_set_digest}
            </div>
            <div>
              endpoint_config: {result.source.endpoint_config_digest} · model_set:{' '}
              {result.source.model_set_digest || 'not_fitted'}
            </div>
          </div>

          <div className="border border-border rounded-lg p-3 space-y-2 text-xs" aria-label="创建 F10 生存报告">
            <div className="font-semibold">F10-R1b 生存报告 · 复用已确认 Table 1 报告</div>
            <p>仅从同项目、同 DERIVED 文件及同一已确认 F06 队列的 Table 1 报告创建；服务端重新计算 F06/F08/F09 与 300 DPI 图。</p>
            <button type="button" className="border rounded px-2 py-1" disabled={reportBusy || !lastRequest?.cohort_draft_id}
              onClick={() => void loadBaseReports()}>选择同源 Table 1 报告</button>
            {baseReportsLoaded && baseReports.length === 0 && <p>暂无同源 Table 1 报告；请先从 Table 1 页面创建报告。</p>}
            {baseReports.length > 0 && <div className="flex flex-wrap items-end gap-2">
              <label>Table 1 报告 <select className="block border rounded p-1 bg-background" value={baseReportId}
                onChange={event => setBaseReportId(event.target.value)}>
                {baseReports.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
              </select></label>
              <label>语言 <select className="block border rounded p-1 bg-background" value={reportLocale}
                onChange={event => setReportLocale(event.target.value as 'zh' | 'en')}>
                <option value="zh">中文</option><option value="en">English</option>
              </select></label>
              <label>标题 <input className="block border rounded p-1 bg-background" value={reportTitle}
                onChange={event => setReportTitle(event.target.value)} /></label>
              <button type="button" className="rounded bg-primary text-white px-3 py-1"
                disabled={reportBusy || !baseReportId || !reportTitle.trim()}
                onClick={() => void createSurvivalReport()}>生成生存报告草稿</button>
            </div>}
          </div>

          {/* PH Violation Warning Banner (Strict P < 0.05; never auto-switches to RMST) */}
          {result.ph_test.warning && (
            <div
              role="alert"
              className="flex items-start gap-2.5 p-3.5 rounded-lg border-2 border-[#E42313] bg-red-50 text-xs text-[#0D0D0D]"
            >
              <AlertTriangle size={18} className="text-[#E42313] flex-shrink-0 mt-0.5" />
              <div className="space-y-1">
                <div className="font-semibold text-[#E42313]">
                  比例风险 (PH) 假设违背警示（P &lt; 0.05）
                </div>
                <p>{result.ph_test.warning_message}</p>
              </div>
            </div>
          )}

          {/* Client-side zero-recompute Style & Export Controls */}
          <div
            className="border border-border rounded-lg p-3.5 bg-surface/40 space-y-3"
            aria-label="免重算样式与导出"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-xs font-semibold text-foreground">
                免重算图形样式与导出（严格绑定当前 result_id，纯前端实时重绘）
              </h3>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={() => handleExportSvg('km')}
                  className="inline-flex items-center gap-1 text-xs px-2.5 py-1 rounded border border-border bg-background hover:bg-gray-50"
                >
                  <Download size={12} />
                  导出 KM SVG
                </button>
                <button
                  type="button"
                  onClick={() => void handleExportPng('km')}
                  className="inline-flex items-center gap-1 text-xs px-2.5 py-1 rounded border border-border bg-background hover:bg-gray-50"
                >
                  <Download size={12} />
                  导出 KM PNG
                </button>
                {result.cox.status === 'ok' && (
                  <>
                    <button
                      type="button"
                      onClick={() => handleExportSvg('forest')}
                      className="inline-flex items-center gap-1 text-xs px-2.5 py-1 rounded border border-border bg-background hover:bg-gray-50"
                    >
                      <Download size={12} />
                      导出森林图 SVG
                    </button>
                    <button
                      type="button"
                      onClick={() => void handleExportPng('forest')}
                      className="inline-flex items-center gap-1 text-xs px-2.5 py-1 rounded border border-border bg-background hover:bg-gray-50"
                    >
                      <Download size={12} />
                      导出森林图 PNG
                    </button>
                  </>
                )}
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-4 gap-2.5 text-xs">
              <label className="block space-y-1">
                <span>图标题</span>
                <input
                  aria-label="图标题"
                  type="text"
                  value={chartStyle.title}
                  onChange={(e) => updateStyle({ title: e.target.value })}
                  className="w-full px-2 py-1 rounded border border-border bg-background"
                />
              </label>
              <label className="block space-y-1">
                <span>双臂配色</span>
                <select
                  aria-label="双臂配色"
                  value={chartStyle.palette}
                  onChange={(e) => updateStyle({ palette: e.target.value as SurvivalPaletteId })}
                  className="w-full px-2 py-1 rounded border border-border bg-background"
                >
                  {(Object.keys(SURVIVAL_PALETTES) as SurvivalPaletteId[]).map((key) => (
                    <option key={key} value={key}>
                      {SURVIVAL_PALETTES[key].name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="block space-y-1">
                <span>参照臂图例</span>
                <input
                  aria-label="参照臂图例"
                  type="text"
                  value={chartStyle.referenceLegend}
                  onChange={(e) => updateStyle({ referenceLegend: e.target.value })}
                  className="w-full px-2 py-1 rounded border border-border bg-background"
                />
              </label>
              <label className="block space-y-1">
                <span>比较臂图例</span>
                <input
                  aria-label="比较臂图例"
                  type="text"
                  value={chartStyle.comparisonLegend}
                  onChange={(e) => updateStyle({ comparisonLegend: e.target.value })}
                  className="w-full px-2 py-1 rounded border border-border bg-background"
                />
              </label>
            </div>

            <div className="flex flex-wrap items-center gap-4 text-xs">
              <label className="inline-flex items-center gap-1.5">
                <span>图例位置</span>
                <select
                  aria-label="图例位置"
                  value={chartStyle.legendPosition}
                  onChange={(e) =>
                    updateStyle({ legendPosition: e.target.value as 'top-right' | 'bottom-left' })
                  }
                  className="border border-border rounded px-1.5 py-0.5 bg-background"
                >
                  <option value="top-right">右上</option>
                  <option value="bottom-left">左下</option>
                </select>
              </label>
              <label className="inline-flex items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={chartStyle.showCiBand}
                  onChange={(e) => updateStyle({ showCiBand: e.target.checked })}
                />
                95% CI 阴影带
              </label>
              <label className="inline-flex items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={chartStyle.showCensorTicks}
                  onChange={(e) => updateStyle({ showCensorTicks: e.target.checked })}
                />
                删失刻度
              </label>
              <label className="inline-flex items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={chartStyle.showMedianLines}
                  onChange={(e) => updateStyle({ showMedianLines: e.target.checked })}
                />
                中位生存线
              </label>
              <label className="inline-flex items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={chartStyle.showGrid}
                  onChange={(e) => updateStyle({ showGrid: e.target.checked })}
                />
                网格线
              </label>
            </div>
            {exportNotice && (
              <p role="status" className="text-xs text-emerald-700">
                {exportNotice}
              </p>
            )}
          </div>

          {/* KM Survival Curve SVG */}
          <div className="border border-border rounded-lg p-3 bg-white overflow-x-auto">
            <div
              data-testid="km-svg-container"
              dangerouslySetInnerHTML={{ __html: kmSvgMarkup }}
            />
          </div>

          {/* Arm Median Summary + Log-rank Cards */}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
            {result.arms.map((arm) => (
              <div key={arm.arm} className="border border-border rounded-lg p-3 bg-background space-y-1">
                <div className="font-semibold text-foreground">
                  {arm.label || arm.arm} ({arm.role === 'reference' ? '参照臂' : '比较臂'})
                </div>
                <div className="text-muted">
                  样本量 n={arm.n} · 事件 {arm.events} · 删失 {arm.censored}
                </div>
                <div className="font-mono text-foreground">
                  中位生存: {formatMedianSummary(arm.median, result.configuration.time_unit)}
                </div>
              </div>
            ))}
            <div className="border border-border rounded-lg p-3 bg-background space-y-1">
              <div className="font-semibold text-foreground">双侧 Log-rank 检验 (rho=0)</div>
              {result.logrank.status === 'ok' ? (
                <>
                  <div className="font-mono text-foreground">
                    χ² = {formatNum(result.logrank.chi2, 4)} (df={result.logrank.df})
                  </div>
                  <div className="font-mono text-foreground">
                    P = {formatPValue(result.logrank.p_value)}
                  </div>
                </>
              ) : (
                <div className="text-amber-700">
                  不可估计：{translateReason(result.logrank.reason)}
                </div>
              )}
            </div>
          </div>

          {/* Synchronized Auditable Risk Table */}
          <div className="border border-border rounded-lg overflow-x-auto">
            <table
              className="min-w-full text-xs border-collapse"
              aria-label="在险人数表"
              data-result-id={result.result_id}
            >
              <caption className="px-2.5 py-1.5 text-left text-[11px] text-muted bg-surface/60 border-b border-border">
                在险人数与同刻事件/删失审计表（与 KM SVG 共享时点刻度 · {result.result_id}）
              </caption>
              <thead className="bg-surface border-b border-border">
                <tr>
                  <th className="p-2 text-left">组别 / 审计项 ({result.configuration.time_unit})</th>
                  {result.risk_table.times.map((t) => (
                    <th key={t} className="p-2 text-center font-mono">
                      t = {formatAxisTime(t)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {result.risk_table.arms.map((armRow) => (
                  <tr key={armRow.arm} data-risk-arm={armRow.arm}>
                    <th scope="row" className="p-2 text-left font-medium align-top">
                      <div>{armRow.label || armRow.arm}</div>
                      <div className="text-[10px] text-muted font-normal">
                        N(t-) → N(t+) · 同刻事件/删失 · 累计
                      </div>
                    </th>
                    {armRow.entries.map((entry) => (
                      <td
                        key={entry.time}
                        data-risk-time={String(entry.time)}
                        className="p-2 text-center font-mono align-top space-y-0.5"
                      >
                        <div className="font-semibold text-foreground">
                          N(t-)={entry.n_at_risk} → N(t+)={entry.n_at_risk_after}
                        </div>
                        <div className="text-[10px] text-foreground">
                          事件 {entry.n_events_at_time} / 删失 {entry.n_censored_at_time}
                        </div>
                        <div className="text-[10px] text-muted">
                          累计 [{entry.cumulative_events}/{entry.cumulative_censored}]
                        </div>
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Adjusted Efron Cox Regression + Forest Plot */}
          <div className="border border-border rounded-lg p-4 space-y-3 bg-background">
            <h3 className="text-sm font-semibold text-foreground">
              调整 Cox 比例风险回归（无惩罚 Efron ties · Wald 95% CI）
            </h3>
            {result.cox.status === 'not_estimable' ? (
              <div
                role="status"
                className="rounded border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900 space-y-1"
              >
                <div className="font-semibold">
                  Cox 模型不可估计：{translateReason(result.cox.reason)}
                </div>
                <div>
                  分析集总人数 n={result.cox.analysis_set_n} · 协变量完整人数 n={result.cox.model_set_n} · 协变量缺失人数={result.cox.missing_covariate_count}
                  {result.cox.missing_covariate_columns.length > 0
                    ? `（缺失列: ${result.cox.missing_covariate_columns.join(', ')}）`
                    : ''}
                </div>
                <div className="text-muted">
                  KM 生存曲线与在险人数表已按完整分析集保留；未静默执行 complete-case 删行或生成伪 HR。
                </div>
              </div>
            ) : (
              <>
                <div className="overflow-x-auto">
                  <table className="min-w-full text-xs border-collapse border-y border-foreground">
                    <thead className="border-b border-foreground bg-surface">
                      <tr>
                        <th className="p-2 text-left">项 / 对比</th>
                        <th className="p-2 text-right">HR</th>
                        <th className="p-2 text-right">95% CI</th>
                        <th className="p-2 text-right">Wald P</th>
                        <th className="p-2 text-right">β (SE)</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border">
                      {result.cox.coefficients.map((coef) => (
                        <tr key={coef.metric_id}>
                          <td className="p-2 font-medium">{coef.label}</td>
                          <td className="p-2 text-right font-mono">{formatNum(coef.hr, 4)}</td>
                          <td className="p-2 text-right font-mono">
                            [{formatNum(coef.ci_lower, 4)}, {formatNum(coef.ci_upper, 4)}]
                          </td>
                          <td className="p-2 text-right font-mono">{formatPValue(coef.p_value)}</td>
                          <td className="p-2 text-right font-mono">
                            {formatNum(coef.beta, 4)} ({formatNum(coef.se, 4)})
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div className="border border-border rounded p-2 bg-white overflow-x-auto">
                  <div
                    data-testid="forest-svg-container"
                    dangerouslySetInnerHTML={{ __html: forestSvgMarkup }}
                  />
                </div>
              </>
            )}
          </div>

          {/* Rank-transform PH Diagnostics Table */}
          <div className="border border-border rounded-lg p-4 space-y-2.5 bg-background">
            <h3 className="text-sm font-semibold text-foreground">
              比例风险 (PH) 假设检验（rank 时间变换 · 精确 Schoenfeld Score Test）
            </h3>
            {result.ph_test.status === 'not_estimable' ? (
              <p className="text-xs text-amber-800">
                PH 检验不可估计：{translateReason(result.ph_test.reason)}
              </p>
            ) : (
              <div className="overflow-x-auto">
                <table className="min-w-full text-xs border-collapse border-y border-foreground">
                  <thead className="border-b border-foreground bg-surface">
                    <tr>
                      <th className="p-2 text-left">检验项</th>
                      <th className="p-2 text-left">层级</th>
                      <th className="p-2 text-right">χ²</th>
                      <th className="p-2 text-right">df</th>
                      <th className="p-2 text-right">P</th>
                      <th className="p-2 text-center">判定 (P &lt; 0.05)</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {[
                      ...result.ph_test.coefficients,
                      ...result.ph_test.terms.filter((t) => t.df > 1),
                      result.ph_test.global_test,
                    ].map((row) => (
                      <tr
                        key={row.metric_id}
                        className={row.scope === 'global' ? 'font-semibold bg-surface/60' : ''}
                      >
                        <td className="p-2">{row.label}</td>
                        <td className="p-2 font-mono text-muted">{row.scope}</td>
                        <td className="p-2 text-right font-mono">{formatNum(row.chi2, 4)}</td>
                        <td className="p-2 text-right font-mono">{row.df}</td>
                        <td className="p-2 text-right font-mono">{formatPValue(row.p_value)}</td>
                        <td className="p-2 text-center">
                          {row.status !== 'ok' ? (
                            <span className="text-amber-700">不可估计</span>
                          ) : row.warning ? (
                            <span className="px-1.5 py-0.5 rounded bg-[#E42313]/10 text-[#E42313] font-semibold">
                              警示 (P &lt; 0.05)
                            </span>
                          ) : (
                            <span className="text-emerald-700">未见违背</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <footer className="text-[11px] text-muted border-t border-border pt-2">
            {result.governance_notice}
          </footer>
        </div>
      )}
    </section>
  );
}
