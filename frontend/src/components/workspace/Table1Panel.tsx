import { useEffect, useMemo, useRef, useState } from 'react';
import type { DatasetVariableProfile } from '../../types';
import type { Table1Method, Table1Request, Table1ResultV1, Table1VariableOption } from '../../types/table1Result';
import { getTable1Result, type ArsCohortContext } from '../../services/table1Api';
import { reportApi, type ReportSource } from '../../services/reportApi';
import { buildTable1Display, table1ToHtml, table1ToTsv } from '../../utils/table1Presentation';
import { ArsSpecPanel } from './ArsSpecPanel';

interface Props {
  projectId: string;
  datasetId: string;
  fileId: string;
  variables: DatasetVariableProfile[];
  onReportCreated?: () => void;
}

const methodLabels: Record<Table1Method, string> = {
  welch_t: 'Welch t（双侧）', mann_whitney_u: 'Mann–Whitney U（双侧，渐近）',
  fisher_2x2: 'Fisher 2×2（双侧）', pearson_chi2: 'Pearson χ²（无 Yates 校正）',
};

export function Table1Panel({ projectId, datasetId, fileId, variables, onReportCreated }: Props) {
  const [studyDesign, setStudyDesign] = useState<'RCT' | 'RWS'>('RCT');
  const [groupColumn, setGroupColumn] = useState('');
  const [selected, setSelected] = useState<string[]>([]);
  const [options, setOptions] = useState<Record<string, Table1VariableOption>>({});
  const [result, setResult] = useState<Table1ResultV1 | null>(null);
  const [diagnostics, setDiagnostics] = useState<Record<string, {
    validN: string; expected: string; available: Table1Method[];
    levels: Array<{ value: string; label: string | null }>;
  }>>({});
  const [error, setError] = useState('');
  const [copyNotice, setCopyNotice] = useState('');
  const [loading, setLoading] = useState(false);
  const [resultRequest, setResultRequest] = useState<Table1Request | null>(null);
  const [arsCohort, setArsCohort] = useState<ArsCohortContext | null>(null);
  const [reportSources, setReportSources] = useState<ReportSource[] | null>(null);
  const [reportDraftId, setReportDraftId] = useState('');
  const [reportLocale, setReportLocale] = useState<'zh' | 'en'>('zh');
  const [reportTitle, setReportTitle] = useState('Cohort and baseline table');
  const [reportBusy, setReportBusy] = useState(false);
  const [reportError, setReportError] = useState('');
  const active = useRef<{ controller: AbortController; ticket: number } | null>(null);
  const ticketRef = useRef(0);
  const sourceKey = JSON.stringify([projectId, datasetId, fileId, variables]);
  const eligibleGroups = variables.filter(v =>
    ['categorical', 'ordinal'].includes(v.effective_data_type) && v.clinical_role !== 'primary_key' &&
    v.unique_count >= 1 && v.unique_count <= 10);
  const eligibleVariables = variables.filter(v =>
    ['numeric', 'categorical', 'ordinal'].includes(v.effective_data_type) &&
    v.clinical_role !== 'primary_key' && v.column_name !== groupColumn);

  const invalidate = (clearConfirmation = true, clearDiagnostics = false) => {
    ticketRef.current += 1;
    active.current?.controller.abort();
    active.current = null;
    setResult(null);
    setResultRequest(null);
    setArsCohort(null);
    setReportSources(null);
    setReportDraftId('');
    if (clearDiagnostics) setDiagnostics({});
    setError('');
    setCopyNotice('');
    setLoading(false);
    if (clearConfirmation) setOptions(previous => Object.fromEntries(Object.entries(previous).map(([name, value]) =>
      [name, { ...value, method_confirmed: false }])));
  };

  useEffect(() => {
    ticketRef.current += 1;
    active.current?.controller.abort();
    active.current = null;
    setResult(null);
    setResultRequest(null);
    setArsCohort(null);
    setReportSources(null);
    setReportDraftId('');
    setDiagnostics({});
    setError('');
    setCopyNotice('');
    setLoading(false);
    setGroupColumn('');
    setSelected([]);
    setOptions({});
  }, [sourceKey]);
  useEffect(() => () => { ticketRef.current += 1; active.current?.controller.abort(); }, []);

  const defaultOption = (name: string): Table1VariableOption => ({
    column_name: name, show_smd: studyDesign === 'RWS', positive_level: null,
    p_enabled: false, p_method: null, method_confirmed: false,
  });
  const updateOption = (name: string, change: Partial<Table1VariableOption>) => {
    invalidate(false);
    setOptions(previous => {
      const before = previous[name] || defaultOption(name);
      return { ...previous, [name]: { ...before, ...change, method_confirmed: false } };
    });
  };
  const setMethodConfirmed = (name: string, confirmed: boolean) => {
    invalidate(false);
    setOptions(previous => {
      const before = previous[name] || defaultOption(name);
      return { ...previous, [name]: { ...before, method_confirmed: confirmed && Boolean(before.p_method) } };
    });
  };
  const optionFor = (name: string): Table1VariableOption => options[name] || defaultOption(name);
  const run = async () => {
    invalidate(false);
    if (!groupColumn || selected.length === 0) return;
    const controller = new AbortController();
    const ticket = ticketRef.current;
    active.current = { controller, ticket };
    setLoading(true);
    try {
      const request: Table1Request = { project_id: projectId, dataset_id: datasetId,
        file_id: fileId, study_design: studyDesign, group_column: groupColumn,
        variables: selected.map(name => optionFor(name)) };
      const response = await getTable1Result(request, controller.signal, context => {
        if (active.current?.ticket === ticket && !controller.signal.aborted) setArsCohort(context);
      });
      if (active.current?.ticket === ticket && !controller.signal.aborted) {
        setResult(response);
        setResultRequest(request);
        setDiagnostics(Object.fromEntries(response.variables.map(variable => [variable.column_name, {
          validN: response.groups.map(group => `${group.label || group.value}=${variable.statistics.find(s =>
            s.group_value === group.value)?.valid_n}`).join(' / '),
          expected: variable.expected_counts ? variable.expected_counts.map(row => row.map(x => x.toFixed(2)).join(', ')).join(' / ') : '不可得',
          available: variable.available_p_methods,
          levels: [...new Map(variable.statistics.flatMap(stat => stat.categories || [])
            .map(category => [category.value, { value: category.value, label: category.label }] as const)).values()]
            .sort((a, b) => a.value < b.value ? -1 : a.value > b.value ? 1 : 0),
        }])));
      }
    } catch (cause) {
      if (active.current?.ticket === ticket && !controller.signal.aborted)
        setError(cause instanceof Error ? cause.message : 'Table 1 计算失败');
    } finally {
      if (active.current?.ticket === ticket) { active.current = null; setLoading(false); }
    }
  };
  const display = useMemo(() => result ? buildTable1Display(result) : null, [result]);
  const openReportForm = async () => {
    const ticket = ticketRef.current;
    setReportError('');
    setReportBusy(true);
    try {
      const sources = await reportApi.sources(projectId, datasetId);
      if (ticket === ticketRef.current) {
        setReportSources(sources);
        setReportDraftId(sources[0]?.draft_id || '');
      }
    } catch (cause) {
      if (ticket === ticketRef.current) setReportError(cause instanceof Error ? cause.message : '无法读取已确认队列');
    } finally { if (ticket === ticketRef.current) setReportBusy(false); }
  };
  const createReport = async () => {
    if (!resultRequest || !reportDraftId) return;
    const ticket = ticketRef.current;
    setReportBusy(true);
    setReportError('');
    try {
      await reportApi.create(projectId, reportDraftId, resultRequest, reportLocale, reportTitle);
      if (ticket === ticketRef.current) onReportCreated?.();
    } catch (cause) {
      if (ticket === ticketRef.current) setReportError(cause instanceof Error ? cause.message : '报告创建失败');
    } finally { if (ticket === ticketRef.current) setReportBusy(false); }
  };
  const copy = async (format: 'HTML' | 'TSV') => {
    if (!display) return;
    try {
      if (format === 'HTML' && typeof ClipboardItem !== 'undefined' && navigator.clipboard?.write) {
        await navigator.clipboard.write([new ClipboardItem({ 'text/html': new Blob([table1ToHtml(display)], { type: 'text/html' }),
          'text/plain': new Blob([table1ToTsv(display)], { type: 'text/plain' }) })]);
      } else {
        await navigator.clipboard.writeText(format === 'HTML' ? table1ToHtml(display) : table1ToTsv(display));
      }
      setCopyNotice(`已复制 ${format}`);
    } catch {
      setCopyNotice('复制失败，请检查剪贴板权限');
    }
  };
  return <section className="overflow-auto p-5 space-y-4" aria-label="Table 1 分组基线表">
    <div>
      <h2 className="font-semibold text-lg">Table 1 分组基线表 · F08-R1</h2>
      <p className="text-sm text-muted">选择研究设计与分组；P 仅在逐变量选定方法并确认后计算。仅 SYN-* 合成数据验收，不做自动方法推荐。</p>
    </div>
    <label className="block text-sm">研究设计
      <select aria-label="研究设计" className="block mt-1 border border-border rounded p-2 bg-background" value={studyDesign}
        onChange={event => { invalidate(); setStudyDesign(event.target.value as 'RCT' | 'RWS'); setOptions({}); }}>
        <option value="RCT">RCT · 默认只描述</option><option value="RWS">RWS · 默认显示 SMD 列</option>
      </select>
    </label>
    <label className="block text-sm">分组列
      <select aria-label="Table 1 分组列" className="block mt-1 border border-border rounded p-2 bg-background" value={groupColumn}
        onChange={event => {
          const nextGroup = event.target.value;
          invalidate(true, true);
          setGroupColumn(nextGroup);
          setSelected(previous => previous.filter(v => v !== nextGroup));
          setOptions(previous => Object.fromEntries(
            Object.entries(previous)
              .filter(([name]) => name !== nextGroup)
              .map(([name, value]) => [name, { ...value, p_method: null, method_confirmed: false }]),
          ));
        }}>
        <option value="">选择分组列</option>{eligibleGroups.map(v =>
          <option key={v.column_name} value={v.column_name}>{v.label || v.column_name}</option>)}
      </select>
    </label>
    <fieldset className="space-y-2"><legend className="text-sm font-medium">分析变量（1–30）</legend>
      {eligibleVariables.map(variable => {
        const name = variable.column_name;
        const chosen = selected.includes(name);
        const option = optionFor(name);
        const numeric = variable.effective_data_type === 'numeric';
        const methods: Table1Method[] = numeric ? ['welch_t', 'mann_whitney_u'] : ['fisher_2x2', 'pearson_chi2'];
        const diagnostic = diagnostics[name];
        return <div key={name} className="border border-border rounded p-2 space-y-1">
          <label className="block text-sm"><input type="checkbox" checked={chosen} onChange={event => {
            invalidate(true, true); setSelected(previous => event.target.checked ? [...previous, name] : previous.filter(v => v !== name));
          }} /> {variable.label || name} ({variable.effective_data_type})</label>
          {chosen && <div className="pl-4 space-y-1 text-xs">
            <label className="block"><input type="checkbox" checked={option.show_smd ?? studyDesign === 'RWS'}
              onChange={event => updateOption(name, { show_smd: event.target.checked })} /> 显示 SMD（仅两臂可估计）</label>
            {!numeric && <label className="block">二分类 SMD 阳性等级（须显式选择） <select aria-label={`${name} 阳性等级`}
              className="border border-border rounded p-1" value={option.positive_level || ''}
              disabled={!diagnostic || diagnostic.levels.length !== 2}
              onChange={event => updateOption(name, { positive_level: event.target.value || null })}>
              <option value="">请选择阳性等级</option>{diagnostic?.levels.length === 2 && diagnostic.levels.map(level =>
                <option key={level.value} value={level.value}>{level.label || level.value} ({level.value})</option>)}
            </select></label>}
            {!numeric && diagnostic?.levels.length === 2 && !option.positive_level && option.show_smd &&
              <p>未选阳性等级，二分类 SMD 将显示 N/A；描述统计仍可生成。</p>}
            {!numeric && diagnostic && diagnostic.levels.length > 2 && <p>多类别 SMD 待下一版。</p>}
            <label className="block"><input type="checkbox" checked={option.p_enabled}
              onChange={event => updateOption(name, { p_enabled: event.target.checked })} /> 开启 P</label>
            {option.p_enabled && <>
              <label className="block">人工选择方法 <select aria-label={`${name} P 方法`} value={option.p_method || ''} disabled={!diagnostic}
                className="border border-border rounded p-1" onChange={event => updateOption(name, { p_method: (event.target.value || null) as Table1Method | null })}>
                <option value="">未选择</option>{methods.map(method => <option key={method} value={method}
                  disabled={!diagnostic?.available.includes(method)}>{methodLabels[method]}</option>)}
              </select></label>
              {!diagnostic && <p>请先生成描述表，查看有效 n 与期望频数后再选方法。</p>}
              {diagnostic && option.p_method && <label className="block"><input type="checkbox" checked={option.method_confirmed}
                onChange={event => setMethodConfirmed(name, event.target.checked)} /> 我确认本变量使用 {methodLabels[option.p_method]}</label>}
            </>}
            {diagnostic && <p>各组有效 n：{diagnostic.validN}；2×K 期望数：{diagnostic.expected}；
              当前可用方法：{diagnostic.available.map(m => methodLabels[m]).join('、') || '无'}</p>}
          </div>}
        </div>;
      })}
    </fieldset>
    <button type="button" disabled={!groupColumn || selected.length === 0 || selected.length > 30 || loading}
      onClick={() => void run()} className="rounded bg-primary text-white px-3 py-2 disabled:opacity-50">
      {loading ? '计算中…' : '生成 Table 1'}</button>
    {error && <p role="alert" className="text-red-700">{error}</p>}
    {display && result && <div className="space-y-3">
      <p className="text-sm">受试者 N={result.total_n} · 主键 {result.subject_key} · {result.groups.map(g =>
        `${g.label || g.value}: ${g.n}`).join(' / ')}</p>
      {result.groups.length > 2 && <p className="text-sm">多臂推断待下一版；当前仅提供描述统计。</p>}
      {result.groups.length === 1 && <p className="text-sm">单臂仅描述，P/SMD 不可估计。</p>}
      <div className="overflow-x-auto"><table className="min-w-full text-sm border-collapse border-y-2 border-foreground">
        <thead className="border-b border-foreground"><tr>{display.headers.map((header, i) =>
          <th key={i} className="p-2 text-left" scope="col">{header}</th>)}</tr></thead>
        <tbody>{display.rows.map((row, i) => <tr key={i}><th scope="row" className="p-2 text-left font-normal">{row.label}</th>
          {row.cells.map((cell, j) => <td key={j} className="p-2 text-center">{cell}</td>)}</tr>)}</tbody>
      </table></div>
      <div className="flex gap-2"><button type="button" onClick={() => void copy('HTML')} className="border rounded px-2 py-1">复制 HTML</button>
        <button type="button" onClick={() => void copy('TSV')} className="border rounded px-2 py-1">复制 TSV</button>
        <button type="button" onClick={() => void openReportForm()} disabled={reportBusy} className="border rounded px-2 py-1">创建溯源报告</button></div>
      {reportSources && <div className="border border-border rounded p-3 space-y-2" aria-label="创建 F10 报告">
        {reportSources.length === 0 ? <p>此分析数据集没有已确认 F06 队列。</p> : <>
          <label className="block">已确认队列 <select value={reportDraftId} onChange={event => setReportDraftId(event.target.value)}>
            {reportSources.map(source => <option key={source.draft_id} value={source.draft_id}>{source.name}</option>)}
          </select></label>
          <label className="block">报告语言 <select value={reportLocale} onChange={event => setReportLocale(event.target.value as 'zh' | 'en')}>
            <option value="zh">中文</option><option value="en">English</option></select></label>
          <label className="block">标题 <input value={reportTitle} onChange={event => setReportTitle(event.target.value)} className="border rounded p-1" /></label>
          <button type="button" onClick={() => void createReport()} disabled={reportBusy || !reportTitle.trim()} className="rounded bg-primary text-white px-3 py-1">生成报告草稿</button>
        </>}
      </div>}
      {reportError && <p role="alert" className="text-red-700">{reportError}</p>}
      {arsCohort && resultRequest && resultRequest.project_id === projectId
        && resultRequest.dataset_id === datasetId && resultRequest.file_id === fileId &&
        <ArsSpecPanel key={`${result.result_id}:${arsCohort.snapshotId}`} projectId={projectId} source={{
          source_kind: 'table1_result', cohort_draft_id: arsCohort.draftId,
          cohort_snapshot_id: arsCohort.snapshotId, table1_request: resultRequest, result_id: result.result_id,
        }} />}
      {copyNotice && <p role="status">{copyNotice}</p>}
      <div className="text-xs text-muted space-y-1">{display.notes.map((note, i) => <p key={i}>{note}</p>)}</div>
    </div>}
  </section>;
}
