import { useEffect, useState, type FormEvent } from 'react';
import { runDataQualityGate, type QualityGateResponse, type QualityGateRequest } from '../../services/dataQualityApi';

const labels = {
  conformance: 'Conformance · 格式合规',
  completeness: 'Completeness · 完整度',
  plausibility: 'User-Declared Plausibility · 显式合理性',
};
const ruleLabels: Record<string, string> = {
  declared_code_list: '声明码表外值', iso_date_distribution: '日期分布', numeric_parse: '数值不可解析',
  key_completeness: '关键列缺失', date_order: '日期先后', numeric_range: '数值范围',
};

export function DataQualityGatePanel({ projectId, datasetId, fileId }: {
  projectId: string; datasetId: string; fileId?: string;
}) {
  const [keyColumns, setKeyColumns] = useState('');
  const [startCol, setStartCol] = useState('');
  const [endCol, setEndCol] = useState('');
  const [rangeCol, setRangeCol] = useState('');
  const [min, setMin] = useState('');
  const [max, setMax] = useState('');
  const [formError, setFormError] = useState('');
  const [run, setRun] = useState(0);
  const [view, setView] = useState<{ key: string; result?: QualityGateResponse; error?: string } | null>(null);
  const requestKey = `${projectId}::${datasetId}::${fileId ?? ''}::${run}`;

  useEffect(() => {
    const controller = new AbortController();
    const payload: QualityGateRequest = {
      ...(fileId ? { file_id: fileId } : {}),
      key_columns: keyColumns.split(',').map((item) => item.trim()).filter(Boolean),
      date_order_rules: startCol.trim() && endCol.trim() ? [{ start_col: startCol.trim(), end_col: endCol.trim() }] : [],
      numeric_range_rules: rangeCol.trim() && (min || max) ? [{
        column: rangeCol.trim(),
        ...(min ? { min: Number(min) } : {}),
        ...(max ? { max: Number(max) } : {}),
      }] : [],
    };
    void runDataQualityGate(datasetId, projectId, payload, controller.signal)
      .then((result) => { if (!controller.signal.aborted) setView({ key: requestKey, result }); })
      .catch((error: unknown) => {
        if (!controller.signal.aborted && !(error instanceof DOMException && error.name === 'AbortError')) {
          setView({ key: requestKey, error: error instanceof Error ? error.message : '质检失败' });
        }
      });
    return () => controller.abort();
    // The form is submitted explicitly. Editing fields alone never runs a request.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [requestKey]);

  const current = view?.key === requestKey ? view : null;
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (Boolean(startCol.trim()) !== Boolean(endCol.trim())) {
      setFormError('日期先后规则必须同时填写开始日期列和结束日期列。');
      return;
    }
    if (Boolean(rangeCol.trim()) !== Boolean(min || max)) {
      setFormError('数值范围规则必须填写数值列和至少一个上下界。');
      return;
    }
    setFormError('');
    setRun((value) => value + 1);
  };
  return <section className="flex-1 overflow-y-auto bg-surface p-5" data-testid="data-quality-gate">
    <div className="mx-auto max-w-5xl space-y-5">
      <header><h2 className="text-xl font-semibold text-foreground">数据质量门控</h2>
        <p className="text-sm text-muted">纯本地、只读、按数据集运行；合理性规则仅在显式声明后执行。</p></header>
      <form className="rounded-lg border border-border bg-white p-4 space-y-3" onSubmit={submit}>
        <h3 className="font-medium">显式规则配置</h3>
        <label className="block text-sm">关键列（逗号分隔）<input className="mt-1 w-full rounded border border-border p-2" value={keyColumns} onChange={(event) => setKeyColumns(event.target.value)} placeholder="SUBJID, ARM" /></label>
        <div className="grid grid-cols-2 gap-3">
          <label className="text-sm">开始日期列<input className="mt-1 w-full rounded border border-border p-2" value={startCol} onChange={(event) => setStartCol(event.target.value)} placeholder="AESTDTC" /></label>
          <label className="text-sm">结束日期列<input className="mt-1 w-full rounded border border-border p-2" value={endCol} onChange={(event) => setEndCol(event.target.value)} placeholder="AEENDTC" /></label>
        </div>
        <div className="grid grid-cols-3 gap-3">
          <label className="text-sm">数值列<input className="mt-1 w-full rounded border border-border p-2" value={rangeCol} onChange={(event) => setRangeCol(event.target.value)} placeholder="AGE" /></label>
          <label className="text-sm">最小值（含）<input type="number" step="any" className="mt-1 w-full rounded border border-border p-2" value={min} onChange={(event) => setMin(event.target.value)} /></label>
          <label className="text-sm">最大值（含）<input type="number" step="any" className="mt-1 w-full rounded border border-border p-2" value={max} onChange={(event) => setMax(event.target.value)} /></label>
        </div>
        {formError && <p role="alert" className="text-sm text-red-800">{formError}</p>}
        <button type="submit" className="rounded bg-primary px-4 py-2 text-sm text-white">运行只读质检</button>
      </form>
      {!current && <p role="status" className="text-sm text-muted">正在读取质检计数…</p>}
      {current?.error && <p role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-800">{current.error}</p>}
      {current?.result && <>
        <p className="text-sm text-muted">{current.result.row_count} 行 · {current.result.columns.length} 列 · {current.result.governance_notice}</p>
        {(['conformance', 'completeness', 'plausibility'] as const).map((dimension) => <div key={dimension} className="rounded-lg border border-border bg-white p-4">
          <h3 className="font-semibold">{labels[dimension]}</h3>
          <p className="mt-1 text-xs text-muted" data-testid={`quality-summary-${dimension}`}>
            通过 {current.result?.checks.filter((check) => check.dimension === dimension && check.status === 'passed').length ?? 0}
            {' · '}告警 {current.result?.checks.filter((check) => check.dimension === dimension && check.status === 'warning').length ?? 0}
            {' · '}失败 {current.result?.checks.filter((check) => check.dimension === dimension && check.status === 'failed').length ?? 0}
          </p>
          <ul className="mt-3 space-y-2">{current.result?.checks.filter((check) => check.dimension === dimension).map((check, index) =>
            <li key={`${check.rule_id}-${check.column}-${index}`} className="rounded border border-border p-3 text-sm" data-testid={`quality-check-${check.rule_id}`}>
              <span className="font-medium">{ruleLabels[check.rule_id]}{check.column ? ` · ${check.column}` : ''}{check.related_column ? ` → ${check.related_column}` : ''}</span>
              <span className="ml-3 text-muted">{check.status === 'not_configured' ? '未配置' : `${check.status === 'passed' ? '通过' : check.status === 'failed' ? '失败' : '告警'} · 违背 ${check.violation_count} / 可检查 ${check.checked_count}`}</span>
              {check.rule_id === 'iso_date_distribution' && <p className="mt-1 text-muted">完整 {check.valid_date_count} · 部分 {check.partial_date_count} · 非法 {check.invalid_date_count} · 缺失 {check.missing_count}</p>}
              {check.rule_id === 'key_completeness' && <p className="mt-1 text-muted">空值 {check.null_count} · 声明缺失码 {check.declared_missing_count} · 缺失率 {((check.missing_rate ?? 0) * 100).toFixed(2)}%</p>}
              {dimension === 'plausibility' && check.status !== 'not_configured' && <p className="mt-1 text-muted">未参与比较 {check.skipped_count}</p>}
            </li>)}</ul>
        </div>)}
      </>}
    </div>
  </section>;
}
