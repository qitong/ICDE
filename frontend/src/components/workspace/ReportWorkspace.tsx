import { useEffect, useRef, useState } from 'react';
import { reportApi, type ReportChartStyle, type ReportChartTitles, type ReportDetail, type ReportSummary } from '../../services/reportApi';
import { ArsSpecPanel } from './ArsSpecPanel';

const tokenPattern = /(\{\{[a-z][a-z0-9_]*\}\})/g;
const defaultChartTitles = (locale: 'zh' | 'en'): ReportChartTitles => locale === 'zh'
  ? { km_risk: 'Kaplan–Meier 曲线与在险表', cox_coefficients: '调整 Cox 系数森林图' }
  : { km_risk: 'Kaplan–Meier / N(t-), N(t+)', cox_coefficients: 'Adjusted Cox coefficients' };

function BoundText({ text, report, onToken }: {
  text: string; report: ReportDetail; onToken: (id: string) => void;
}) {
  return <>{text.split(tokenPattern).map((part, index) => {
    const match = /^\{\{([a-z][a-z0-9_]*)\}\}$/.exec(part);
    if (!match) return <span key={index}>{part}</span>;
    const token = report.catalog[match[1]];
    return token ? <button type="button" key={index} onClick={() => onToken(match[1])}
      title={`${token.source} · ${token.method || token.status} · n=${token.denominator ?? '—'} · numerator ${token.source_cell_set_digest} · denominator ${token.denominator_cell_set_digest || '—'} · ${token.source.startsWith('cohort/') ? report.cohort.source_sha256 : report.cohort.derived_sha256}`}
      className="underline decoration-dotted text-primary">{token.display}</button>
      : <span key={index} className="text-red-700">{part}</span>;
  })}</>;
}

export function ReportWorkspace({ projectId }: { projectId: string }) {
  const [items, setItems] = useState<ReportSummary[]>([]);
  const [report, setReport] = useState<ReportDetail | null>(null);
  const [body, setBody] = useState('');
  const [chartStyle, setChartStyle] = useState<ReportChartStyle>('standard');
  const [chartTitles, setChartTitles] = useState<ReportChartTitles>(defaultChartTitles('zh'));
  const [chartUrls, setChartUrls] = useState<string[]>([]);
  const [selectedToken, setSelectedToken] = useState('');
  const [cellInfo, setCellInfo] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const selectTicket = useRef(0);
  const commitDetail = (detail: ReportDetail) => {
    setReport(detail);
    setChartStyle(detail.chart_style || 'standard');
    setChartTitles(detail.chart_titles || defaultChartTitles(detail.locale));
    setItems(previous => previous.map(item => item.id === detail.id
      ? { ...item, status: detail.status, revision: detail.revision } : item));
  };
  const refreshAfterFailure = async (reportId: string, ticket: number) => {
    try {
      const detail = await reportApi.get(projectId, reportId);
      if (ticket === selectTicket.current) commitDetail(detail);
    } catch {
      if (ticket === selectTicket.current) setReport(previous => previous
        ? { ...previous, status: 'invalid', verified_revision: null } : previous);
    }
  };

  useEffect(() => {
    const ticket = ++selectTicket.current;
    setItems([]); setReport(null); setBody(''); setSelectedToken('');
    setChartUrls([]); setChartStyle('standard');
    setChartTitles(defaultChartTitles('zh'));
    setCellInfo(''); setError(''); setNotice(''); setBusy(false);
    const controller = new AbortController();
    reportApi.list(projectId, controller.signal).then(async rows => {
      if (controller.signal.aborted || ticket !== selectTicket.current) return;
      setItems(rows);
      if (rows[0]) {
        const detail = await reportApi.get(projectId, rows[0].id, controller.signal);
        if (!controller.signal.aborted && ticket === selectTicket.current) {
          commitDetail(detail); setBody(detail.body);
        }
      }
    }).catch(cause => {
      if (!controller.signal.aborted && ticket === selectTicket.current) setError(String(cause));
    });
    return () => { selectTicket.current += 1; controller.abort(); };
  }, [projectId]);

  const chartReportId = report?.id;
  const chartReportType = report?.report_type;
  const chartReportStatus = report?.status;
  const chartRevision = report?.revision;
  const chartDigest = report?.chart_spec?.digest;
  useEffect(() => {
    setChartUrls([]);
    if (!chartReportId || chartReportType !== 'survival' || chartReportStatus === 'stale') return;
    const controller = new AbortController();
    let urls: string[] = [];
    Promise.all(['km-risk', 'cox-coefficients'].map(kind =>
      reportApi.chart(projectId, chartReportId, kind as 'km-risk' | 'cox-coefficients', controller.signal)))
      .then(blobs => {
        if (controller.signal.aborted) return;
        urls = blobs.map(blob => URL.createObjectURL(blob));
        setChartUrls(urls);
      }).catch(cause => {
        if (!controller.signal.aborted) setError(String(cause));
      });
    return () => { controller.abort(); urls.forEach(url => URL.revokeObjectURL(url)); };
  }, [projectId, chartReportId, chartReportType, chartReportStatus, chartRevision, chartDigest]);

  const select = async (id: string) => {
    const ticket = ++selectTicket.current;
    setError(''); setNotice(''); setSelectedToken(''); setCellInfo('');
    try {
      const detail = await reportApi.get(projectId, id);
      if (ticket === selectTicket.current) { commitDetail(detail); setBody(detail.body); }
    } catch (cause) { if (ticket === selectTicket.current) setError(String(cause)); }
  };
  const save = async () => {
    if (!report) return;
    const ticket = selectTicket.current;
    setBusy(true); setError(''); setNotice('');
    try {
      const changed = await reportApi.save(projectId, report.id, report.revision, body,
        report.report_type === 'survival' ? chartStyle : undefined,
        report.report_type === 'survival' ? chartTitles : undefined);
      if (ticket === selectTicket.current) { commitDetail(changed); setNotice('已保存草稿；请核验数字与来源。'); }
    } catch (cause) { if (ticket === selectTicket.current) setError(String(cause)); }
    finally { if (ticket === selectTicket.current) setBusy(false); }
  };
  const insertToken = async () => {
    if (!report || !selectedToken) return;
    if (chartDraftChanged) { setError('请先保存图样式再插入绑定。'); return; }
    const ticket = selectTicket.current;
    setBusy(true); setError(''); setNotice('');
    try {
      const inserted = `${body}\n{{${selectedToken}}}`;
      const changed = await reportApi.save(projectId, report.id, report.revision, inserted);
      if (ticket !== selectTicket.current) return;
      const bound = await reportApi.bind(projectId, report.id, changed.revision, selectedToken);
      if (ticket === selectTicket.current) {
        setBody(inserted); commitDetail(bound); setNotice('已插入并绑定来源数字。');
      }
    } catch (cause) { if (ticket === selectTicket.current) setError(String(cause)); }
    finally { if (ticket === selectTicket.current) setBusy(false); }
  };
  const verify = async () => {
    if (!report) return;
    const ticket = selectTicket.current;
    setBusy(true); setError(''); setNotice('');
    try {
      if (body !== report.body || chartDraftChanged) throw new Error('请先保存正文与图样式再核验。');
      const verified = await reportApi.verify(projectId, report.id);
      if (ticket === selectTicket.current) { commitDetail(verified); setNotice('来源与数字核验通过，可下载当前修订。'); }
    } catch (cause) {
      if (ticket === selectTicket.current) { setError(String(cause)); await refreshAfterFailure(report.id, ticket); }
    } finally { if (ticket === selectTicket.current) setBusy(false); }
  };
  const inspect = async (id: string) => {
    if (!report) return;
    const ticket = selectTicket.current;
    setSelectedToken(id); setCellInfo('加载参与单元格…');
    try {
      const detail = await reportApi.cells(projectId, report.id, id);
      if (ticket === selectTicket.current) setCellInfo(`Numerator ${detail.source_cell_set_digest}\n${detail.cells.map(cell => `${cell.subject_id} / ${cell.column_name}`).join('\n')}` +
        (detail.denominator_cell_set_digest ? `\nDenominator ${detail.denominator_cell_set_digest}\n${detail.denominator_cells.map(cell => `${cell.subject_id} / ${cell.column_name}`).join('\n')}` : ''));
    } catch (cause) {
      if (ticket === selectTicket.current) { setCellInfo(String(cause)); await refreshAfterFailure(report.id, ticket); }
    }
  };
  const download = async (format: 'docx' | 'pdf') => {
    if (!report) return;
    if (body !== report.body || chartDraftChanged) { setError('请先保存正文与图样式再下载。'); return; }
    const ticket = selectTicket.current;
    setBusy(true); setError('');
    try {
      const data = await reportApi.export(projectId, report.id, format);
      if (ticket !== selectTicket.current) return;
      const url = URL.createObjectURL(data);
      const link = document.createElement('a');
      link.href = url; link.download = `icde-report-${report.id}.${format}`;
      document.body.appendChild(link); link.click(); link.remove(); URL.revokeObjectURL(url);
    } catch (cause) {
      if (ticket === selectTicket.current) { setError(String(cause)); await refreshAfterFailure(report.id, ticket); }
    } finally { if (ticket === selectTicket.current) setBusy(false); }
  };

  const chartTitlesChanged = report?.report_type === 'survival' &&
    (chartTitles.km_risk !== report.chart_titles?.km_risk ||
     chartTitles.cox_coefficients !== report.chart_titles?.cox_coefficients);
  const chartDraftChanged = chartStyle !== (report?.chart_style || 'standard') || chartTitlesChanged;
  const table1Options = report?.table1.configuration?.variable_options;
  const arsMethodsConfirmed = Boolean(table1Options?.length && table1Options.every(option => option.method_confirmed));

  return <section className="flex-1 overflow-auto p-5 space-y-4" aria-label="溯源报告工作区">
    <header><h2 className="text-lg font-semibold">F06 队列 + F08 Table 1 + F09 生存溯源报告</h2>
      <p className="text-sm text-muted">仅 SYN 合成数据。正文可编辑；统计数字须由来源 token 插入。生存图由服务端复算生成。</p></header>
    <label className="block text-sm">项目报告
      <select className="block border rounded p-2 bg-background" value={report?.id || ''}
        onChange={event => void select(event.target.value)}>
        {items.length === 0 && <option value="">暂无报告；请从 Table 1 结果创建</option>}
        {items.map(item => <option key={item.id} value={item.id}>{item.title} · {item.locale} · {item.status}</option>)}
      </select></label>
    {error && <p role="alert" className="text-red-700">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {report && <>
      {report.status === 'stale' && <p role="alert" className="border border-red-700 rounded p-2 text-red-700">
        报告来源已变化；先前核验已失效，下载已关闭。请重新检查 F06/F08/F09 来源。
      </p>}
      <div className="text-xs text-muted space-y-1"><p>状态：{report.status} · 修订 {report.revision} · {report.template_version} · {report.format_version}</p>
        <p>F06 {report.cohort.snapshot_id} · F08 {report.table1.result_id}</p>
        {report.survival && <p>F09 {report.survival.result_id} · 图源 {report.chart_spec?.digest}</p>}
        <p>源 SHA {report.cohort.source_sha256} · 派生 SHA {report.cohort.derived_sha256}</p></div>
      <label className="block text-sm">正文草稿（使用 {'{{token}}'} 保留数字绑定）
        <textarea className="block border rounded p-2 w-full min-h-48 font-mono text-sm bg-background"
          value={body} onChange={event => setBody(event.target.value)} /></label>
      {report.report_type === 'survival' && <label className="block text-sm">图形色板
        <select className="block border rounded p-1 bg-background" value={chartStyle}
          onChange={event => setChartStyle(event.target.value as ReportChartStyle)}>
          <option value="standard">标准</option><option value="accessible">高对比</option>
          <option value="monochrome">黑白</option>
        </select></label>}
      {report.report_type === 'survival' && <div className="grid gap-2 md:grid-cols-2 text-sm">
        <label>KM 图标题<input className="block border rounded p-1 w-full bg-background" value={chartTitles.km_risk}
          onChange={event => setChartTitles(previous => ({ ...previous, km_risk: event.target.value }))} /></label>
        <label>Cox 图标题<input className="block border rounded p-1 w-full bg-background" value={chartTitles.cox_coefficients}
          onChange={event => setChartTitles(previous => ({ ...previous, cox_coefficients: event.target.value }))} /></label>
      </div>}
      {chartDraftChanged && <p role="status" className="text-sm text-amber-700">图样式尚未保存；当前预览仍是已保存版本。</p>}
      <div className="flex gap-2 flex-wrap">
        <button type="button" className="border rounded px-3 py-1" disabled={busy || (body === report.body && !chartDraftChanged)} onClick={() => void save()}>保存修订</button>
        <select aria-label="插入来源数字" value={selectedToken} onChange={event => setSelectedToken(event.target.value)} className="border rounded p-1 bg-background">
          <option value="">选择来源数字</option>{Object.entries(report.catalog).filter(([, token]) => token.kind !== 'label').map(([id, token]) =>
            <option key={id} value={id}>{token.display} · {token.source}</option>)}</select>
        <button type="button" className="border rounded px-3 py-1" disabled={busy || !selectedToken || body !== report.body || chartDraftChanged} onClick={() => void insertToken()}>插入并绑定</button>
        <button type="button" className="border rounded px-3 py-1" disabled={busy || body !== report.body || chartDraftChanged} onClick={() => void verify()}>核验来源与数字</button>
        <button type="button" className="border rounded px-3 py-1" disabled={busy || report.status !== 'verified' || body !== report.body || chartDraftChanged} onClick={() => void download('docx')}>下载 DOCX</button>
        <button type="button" className="border rounded px-3 py-1" disabled={busy || report.status !== 'verified' || body !== report.body || chartDraftChanged} onClick={() => void download('pdf')}>下载 PDF</button>
      </div>
      {report.project_id === projectId && report.report_type === 'table1' && report.status === 'verified'
        && report.verified_revision === report.revision && body === report.body &&
        (arsMethodsConfirmed ? <ArsSpecPanel key={`${projectId}:${report.id}:${report.revision}`} projectId={projectId} source={{
          source_kind: 'verified_report', report_id: report.id, revision: report.revision,
        }} /> : <p aria-label="ARS 可用性" className="text-sm text-muted">
          ARS 暂不可用。Table 1 检验方法尚未全部确认，请确认所有变量的方法，再重新生成报告并核验。
        </p>)}
      <div className="space-y-2"><h3 className="font-semibold">正文预览</h3>
        {report.body.split('\n').map((line, index) => <p key={index}><BoundText text={line} report={report} onToken={id => void inspect(id)} /></p>)}
      </div>
      <div className="overflow-x-auto"><table className="min-w-full border-y-2 border-foreground text-sm">
        <caption className="text-left font-semibold py-2">{report.table.caption}</caption>
        <thead className="border-b border-foreground"><tr>{report.table.headers.map((cell, index) =>
          <th key={index} className="p-2 text-left"><BoundText text={cell} report={report} onToken={id => void inspect(id)} /></th>)}</tr></thead>
        <tbody>{report.table.rows.map((row, index) => <tr key={index}><th className="p-2 text-left font-normal"><BoundText text={row.label} report={report} onToken={id => void inspect(id)} /></th>
          {row.cells.map((cell, cellIndex) => <td key={cellIndex} className="p-2 text-center"><BoundText text={cell} report={report} onToken={id => void inspect(id)} /></td>)}</tr>)}</tbody>
      </table></div>
      {report.report_type === 'survival' && <div className="space-y-3" aria-label="F09 生存图">
        {chartUrls.map((url, index) => <figure key={index} className="border rounded p-2">
          <figcaption className="text-sm font-semibold">{report.locale === 'zh'
            ? (index === 0 ? 'KM 曲线与 N(t-)/N(t+) 在险表' : '调整 Cox 系数森林图')
            : (index === 0 ? 'KM curve and N(t-)/N(t+) risk table' : 'Adjusted Cox coefficient forest plot')}</figcaption>
          <img src={url} alt={report.locale === 'zh'
            ? (index === 0 ? 'KM 曲线、置信区间与两侧在险人数' : '调整 Cox 系数及 Wald 区间')
            : (index === 0 ? 'KM curve, confidence intervals, and risk counts' : 'Adjusted Cox coefficients and Wald intervals')} className="max-w-full" />
        </figure>)}
      </div>}
      {selectedToken && <aside className="border rounded p-3 text-xs whitespace-pre-wrap"><h3 className="font-semibold">{selectedToken} · {report.catalog[selectedToken]?.source}</h3>{cellInfo}</aside>}
    </>}
  </section>;
}
