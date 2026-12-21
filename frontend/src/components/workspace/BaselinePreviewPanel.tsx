import { useEffect, useRef, useState } from 'react';
import { api } from '../../services/api';
import type { BaselinePreviewResponse, DatasetVariableProfile } from '../../types';

interface Props {
  datasetId: string;
  projectId: string;
  fileId: string;
  variables: DatasetVariableProfile[];
}

const display = (value: number | null): string => value === null ? '—' : value.toLocaleString();

export function BaselinePreviewPanel({ datasetId, projectId, fileId, variables }: Props) {
  const [groupColumn, setGroupColumn] = useState('');
  const [selected, setSelected] = useState<string[]>([]);
  const [preview, setPreview] = useState<BaselinePreviewResponse | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const activeRequest = useRef<AbortController | null>(null);
  const eligibleGroups = variables.filter(v =>
    (v.effective_data_type === 'categorical' || v.effective_data_type === 'ordinal') &&
    v.clinical_role !== 'primary_key' && v.unique_count >= 2 && v.unique_count <= 10
  );
  const eligibleAnalyses = variables.filter(v =>
    ['numeric', 'categorical', 'ordinal'].includes(v.effective_data_type) &&
    v.clinical_role !== 'primary_key' && v.column_name !== groupColumn
  );

  useEffect(() => () => activeRequest.current?.abort(), []);

  const invalidate = () => {
    activeRequest.current?.abort();
    activeRequest.current = null;
    setPreview(null);
    setLoading(false);
    setError('');
  };

  const run = async () => {
    invalidate();
    if (!groupColumn || selected.length === 0) return;
    const controller = new AbortController();
    activeRequest.current = controller;
    setLoading(true);
    try {
      const result = await api.getBaselinePreview(datasetId, projectId, {
        group_column: groupColumn, analysis_columns: selected, file_id: fileId,
      }, controller.signal);
      if (activeRequest.current === controller) setPreview(result);
    } catch (cause) {
      if (activeRequest.current === controller && !controller.signal.aborted) {
        setError(cause instanceof Error ? cause.message : '基线预览读取失败');
      }
    } finally {
      if (activeRequest.current === controller) {
        activeRequest.current = null;
        setLoading(false);
      }
    }
  };

  return <section className="overflow-auto p-5 space-y-4" aria-label="分组描述性基线预览">
    <div>
      <h2 className="font-semibold text-lg">分组描述性基线预览</h2>
      <p className="text-sm text-muted">单表、一人一行；仅描述事实，不计算组间检验。分组缺失或受试者键重复/空值会阻止预览。</p>
    </div>
    <label className="block text-sm">分组列
      <select aria-label="分组列" className="block mt-1 border border-border rounded p-2 bg-background" value={groupColumn} onChange={e => {
        invalidate(); setGroupColumn(e.target.value); setSelected(s => s.filter(c => c !== e.target.value));
      }}>
        <option value="">选择分组列</option>
        {eligibleGroups.map(v => <option key={v.column_name} value={v.column_name}>{v.label || v.column_name}</option>)}
      </select>
    </label>
    <fieldset className="space-y-1"><legend className="text-sm font-medium">分析列</legend>
      {eligibleAnalyses.map(v => <label key={v.column_name} className="block text-sm">
        <input type="checkbox" checked={selected.includes(v.column_name)} onChange={e => {
          invalidate(); setSelected(s => e.target.checked ? [...s, v.column_name] : s.filter(c => c !== v.column_name));
        }} /> <span>{v.label || v.column_name} ({v.effective_data_type})</span>
      </label>)}
    </fieldset>
    <button type="button" onClick={() => void run()} disabled={!groupColumn || selected.length === 0 || loading} className="rounded bg-primary text-white px-3 py-2 disabled:opacity-50">{loading ? '计算中…' : '只读预览'}</button>
    {error && <p role="alert" className="text-red-700">{error}</p>}
    {preview && <div className="space-y-3">
      <p className="text-sm">受试者 N={preview.total_n} · 主键 {preview.subject_key} · {preview.groups.map(g => `${g.label || g.value}: ${g.n}`).join(' / ')}</p>
      <p className="text-xs text-muted">{preview.governance_notice} 分类百分比以该组该字段有效人数为分母。数值有效人数不足 2 时仅显示有效人数。</p>
      <div className="overflow-x-auto"><table className="min-w-full text-sm border-collapse">
        <thead><tr><th className="border p-2 text-left">字段 / 描述量</th><th className="border p-2">Total (N={preview.total_n})</th>{preview.groups.map(g => <th key={g.value} className="border p-2">{g.label || g.value} (N={g.n})</th>)}</tr></thead>
        <tbody>{preview.variables.flatMap(variable => {
          const stats = variable.statistics;
          const rows = [
            <tr key={`${variable.column_name}:missing`}><th className="border p-2 text-left">{variable.label || variable.column_name}{variable.unit ? ` (${variable.unit})` : ''} · Missing n (%)</th>{stats.map((s, i) => <td key={i} className="border p-2 text-center">{s.missing_n} ({display(s.missing_percent)}%)</td>)}</tr>,
            <tr key={`${variable.column_name}:valid`}><th className="border p-2 text-left">有效分母 n</th>{stats.map((s, i) => <td key={i} className="border p-2 text-center">{s.valid_n}</td>)}</tr>,
          ];
          if (variable.data_type === 'numeric') {
            rows.push(<tr key={`${variable.column_name}:mean`}><th className="border p-2 text-left">Mean (SD)</th>{stats.map((s, i) => <td key={i} className="border p-2 text-center">{s.mean === null ? '—' : `${display(s.mean)} (${display(s.sd)})`}</td>)}</tr>);
            rows.push(<tr key={`${variable.column_name}:median`}><th className="border p-2 text-left">Median [Q1, Q3] / Min–Max</th>{stats.map((s, i) => <td key={i} className="border p-2 text-center">{s.median === null ? '—' : `${display(s.median)} [${display(s.q1)}, ${display(s.q3)}] / ${display(s.min)}–${display(s.max)}`}</td>)}</tr>);
          } else {
            const categories = [...new Set(stats.flatMap(s => (s.categories || []).map(c => c.value)))].sort();
            for (const value of categories) rows.push(<tr key={`${variable.column_name}:${value}`}><th className="border p-2 text-left">{stats.flatMap(s => s.categories || []).find(c => c.value === value)?.label || value} n (%)</th>{stats.map((s, i) => {
              const c = s.categories?.find(item => item.value === value);
              return <td key={i} className="border p-2 text-center">{c ? `${c.n} (${display(c.percent)}%)` : `0 (${s.valid_n ? '0' : '—'}%)`}</td>;
            })}</tr>);
          }
          return rows;
        })}</tbody>
      </table></div>
    </div>}
  </section>;
}
