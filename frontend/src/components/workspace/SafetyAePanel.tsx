import { Fragment, useEffect, useRef, useState } from 'react';
import type { Dataset } from '../../types';
import type { SafetyAeMode, SafetyAeRequest, SafetyAeSubset, SafetyAeSummary } from '../../types/safetyAe';
import { getSafetyAeColumns, getSafetyAeSummary } from '../../services/safetyAeApi';
import { triggerBrowserBlobDownload } from '../../utils/datasetPreviewPagination';
import { safetyAeSummaryCsv, safetyAeSummaryJson } from '../../utils/safetyAeExport';

interface Source {
  datasetId: string;
  fileId: string;
}

interface FileOption extends Source {
  label: string;
}

type MappingField = 'adsl_subject' | 'adae_subject' | 'arm' | 'soc' | 'pt' | 'grade'
  | 'teae_flag' | 'sae_flag' | 'exposure' | 'start' | 'censor' | 'onset';

const columnsAdsl = [['adsl_subject', '受试者键 (ADSL)'], ['arm', '治疗组']] as const;
const columnsAdae = [
  ['adae_subject', '受试者键 (ADAE)'], ['soc', '编码系统器官分类 (SOC)'], ['pt', '编码首选术语 (PT)'],
  ['grade', 'CTCAE 等级'], ['teae_flag', 'TEAE 标志'], ['sae_flag', 'SAE 标志'],
] as const;
const subsets: { id: SafetyAeSubset; label: string }[] = [
  { id: 'All', label: 'All TEAE' }, { id: 'Grade>=3', label: 'Grade ≥3' }, { id: 'SAE', label: 'SAE' },
];
const modeLabels = {
  A: '总暴露人年近似 EAIR（非首事件删失）',
  B: '按汇总层级计算的首事件删失风险人年 EAIR',
};
const selectStyle = 'w-full min-w-0 rounded border border-border bg-background px-2 py-1.5 text-sm';

function useColumns(projectId: string, source: Source | undefined) {
  const datasetId = source?.datasetId;
  const fileId = source?.fileId;
  const key = JSON.stringify([projectId, datasetId, fileId]);
  const [state, setState] = useState<{ key: string; columns: string[]; error?: string }>();
  useEffect(() => {
    if (!datasetId || !fileId) return;
    const controller = new AbortController();
    void getSafetyAeColumns(projectId, datasetId, fileId, controller.signal).then(
      (columns) => {
        if (!controller.signal.aborted) setState({ key, columns });
      },
      (error: unknown) => {
        if (!controller.signal.aborted) setState({ key, columns: [], error: String(error) });
      },
    );
    return () => controller.abort();
  }, [projectId, datasetId, fileId, key]);
  return state?.key === key ? state : undefined;
}

function SummaryTable({ result, subset }: { result: SafetyAeSummary; subset: SafetyAeSubset }) {
  return (
    <div className="min-w-0 overflow-x-auto">
      <table className="w-full min-w-[1080px] border-collapse border-y-2 border-foreground/60 text-left text-xs tabular-nums">
        <caption className="sr-only">Safety AE 受试者、事件及 EAIR 汇总</caption>
        <thead className="border-b border-foreground/50">
          <tr>
            {['层级 / 术语', '治疗组', 'n/N (%)', '事件数 E', '最高等级 · 人数', '分母 PY',
              'EAIR /100 PY (95% Garwood CI)', '风险差 · 百分点 (95% Newcombe–Wilson CI)', 'Fisher 双侧 P']
              .map((name) => <th key={name} scope="col" className="whitespace-nowrap p-2">{name}</th>)}
          </tr>
        </thead>
        <tbody>
          {result.rows.filter((row) => row.subset === subset).map((row) => {
            const rd = row.comparison.risk_difference;
            const sides = result.arm_order.length;
            return (
              <Fragment key={JSON.stringify([row.level, row.SOC, row.PT])}>
                {result.arm_order.map((arm, index) => {
                  const cell = row.arms[arm];
                  const rate = cell.eair;
                  const grades = Object.entries(cell.subject_max_grade_counts)
                    .map(([grade, count]) => `G${grade} · ${count}`).join(' / ');
                  return (
                    <tr key={arm} className={row.level === 'PT' ? '' : 'bg-surface'}>
                      {index === 0 && <th rowSpan={sides} scope="row" className={`p-2 ${row.level === 'PT' ? 'pl-6' : ''}`}>
                        {row.level === 'Overall' ? 'Overall' : `${row.level} · ${row.PT || row.SOC}`}
                      </th>}
                      <td className="p-2">{arm}</td>
                      <td className="p-2 whitespace-nowrap">{cell.n}/{cell.N} ({cell.percent.toFixed(2)}%)</td>
                      <td className="p-2">{cell.E}</td>
                      <td className="whitespace-nowrap p-2">{grades || '—'}</td>
                      <td className="p-2 whitespace-nowrap">
                        {cell.denominator_py.toFixed(4)}
                        {cell.risk_days_B !== null && <div className="text-muted">{cell.risk_days_B} 天</div>}
                      </td>
                      <td className="p-2 whitespace-nowrap">
                        {rate.rate_per_100_py === null ? '不可估计（人年 ≤ 0）' :
                          `${rate.rate_per_100_py.toFixed(4)} [${rate.lower?.toFixed(4)}, ${rate.upper?.toFixed(4)}]`}
                      </td>
                      {index === 0 && <>
                        <td rowSpan={sides} className="p-2">
                          {rd ? <>{row.comparison.direction}<br />
                            {(100 * rd.risk_difference).toFixed(2)} [{(100 * rd.lower).toFixed(2)}, {(100 * rd.upper).toFixed(2)}]</>
                            : '不可估计（需要两臂）'}
                        </td>
                        <td rowSpan={sides} className="p-2">{row.comparison.fisher_two_sided_p?.toFixed(6) ?? '—'}</td>
                      </>}
                    </tr>
                  );
                })}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function SafetyAePanel({ projectId, datasets }: { projectId: string; datasets: Dataset[] }) {
  const files: FileOption[] = datasets.filter((dataset) => dataset.project_id === projectId)
    .flatMap((dataset) => (dataset.files ?? [])
      .filter((file) => file.parse_status === 'parsed' && /\.(csv|xlsx?|xpt|sas7bdat|parquet|json|ndjson)$/i.test(file.file_name))
      .map((file) => ({ datasetId: dataset.id, fileId: file.id, label: `${dataset.name} / ${file.original_name || file.file_name}` })));
  const [adslId, setAdslId] = useState('');
  const [adaeId, setAdaeId] = useState('');
  const [mode, setMode] = useState<SafetyAeMode>('A');
  const [mapping, setMapping] = useState<Partial<Record<MappingField, string>>>({});
  const [teae, setTeae] = useState('');
  const [sae, setSae] = useState('');
  const [subset, setSubset] = useState<SafetyAeSubset>('All');
  const [result, setResult] = useState<SafetyAeSummary>();
  const [error, setError] = useState('');
  const [working, setWorking] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  const adsl = files.find((file) => file.fileId === adslId);
  const adae = files.find((file) => file.fileId === adaeId);
  const adslColumns = useColumns(projectId, adsl);
  const adaeColumns = useColumns(projectId, adae);
  const shownResult = adsl && adae ? result : undefined;

  function resetResult() {
    request.current?.abort();
    setResult(undefined);
    setWorking(false);
    setError('');
  }

  function chooseFile(table: 'adsl' | 'adae', value: string) {
    resetResult();
    if (table === 'adsl') {
      setAdslId(value);
      setMapping(({ adae_subject, soc, pt, grade, teae_flag, sae_flag, onset }) =>
        ({ adae_subject, soc, pt, grade, teae_flag, sae_flag, onset }));
    } else {
      setAdaeId(value);
      setMapping(({ adsl_subject, arm, exposure, start, censor }) =>
        ({ adsl_subject, arm, exposure, start, censor }));
      setTeae('');
      setSae('');
    }
  }

  function column(field: MappingField, label: string, columns: string[] | undefined) {
    return <label key={field} className="grid min-w-0 gap-1 text-sm">
      {label}
      <select aria-label={label} className={selectStyle} disabled={!columns?.length} required
        value={mapping[field] ?? ''} onChange={(event) => {
          resetResult();
          setMapping({ ...mapping, [field]: event.target.value });
        }}>
        <option value="">选择列</option>
        {columns?.map((name) => <option key={name} value={name}>{name}</option>)}
      </select>
    </label>;
  }

  async function run() {
    if (!adsl || !adae) return;
    resetResult();
    const trueValues = (value: string) => Array.from(new Set(value.split('\n').filter((line) => line.trim())));
    const payload: SafetyAeRequest = {
      adsl_file_id: adsl.fileId, adae_file_id: adae.fileId, adae_dataset_id: adae.datasetId,
      adsl_subject: mapping.adsl_subject ?? '', adae_subject: mapping.adae_subject ?? '', arm: mapping.arm ?? '',
      soc: mapping.soc ?? '', pt: mapping.pt ?? '', grade: mapping.grade ?? '',
      teae_flag: mapping.teae_flag ?? '', sae_flag: mapping.sae_flag ?? '',
      teae_true_values: trueValues(teae), sae_true_values: trueValues(sae), eair_mode: mode,
      ...(mode === 'A' ? { exposure: mapping.exposure } : { start: mapping.start, censor: mapping.censor, onset: mapping.onset }),
    };
    if (!payload.teae_true_values.length || !payload.sae_true_values.length) {
      setError('请指定 TEAE 和 SAE 真值。');
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setWorking(true);
    try {
      const summary = await getSafetyAeSummary(projectId, adsl.datasetId, payload, controller.signal);
      if (!controller.signal.aborted) {
        setSubset('All');
        setResult(summary);
      }
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (!controller.signal.aborted) setWorking(false);
    }
  }

  function download(format: 'csv' | 'json') {
    if (!shownResult) return;
    const content = format === 'csv' ? safetyAeSummaryCsv(shownResult) : safetyAeSummaryJson(shownResult);
    const mime = format === 'csv' ? 'text/csv;charset=utf-8' : 'application/json';
    triggerBrowserBlobDownload(new Blob([content], { type: mime }), `safety-ae-mode-${shownResult.mode}.${format}`);
  }

  return (
    <section className="@container flex-1 min-h-0 min-w-0 space-y-4 overflow-auto bg-background p-4 text-foreground">
      <h2 className="text-lg font-semibold">Safety AE (TEAE)</h2>
      <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); void run(); }}>
        <label className="grid max-w-xl gap-1 text-sm">EAIR 分母
          <select aria-label="EAIR 分母" className={selectStyle} value={mode} onChange={(event) => {
            resetResult();
            setMode(event.target.value as SafetyAeMode);
          }}>
            <option value="A">A · {modeLabels.A}</option>
            <option value="B">B · {modeLabels.B}</option>
          </select>
        </label>
        <p className="rounded bg-surface px-3 py-2 text-sm">
          {modeLabels[mode]}。分子为本层级首次达标的唯一受试者人数，事件次数另计。
          {mode === 'B' && ' 起点与事件日或截止日均计入，365.25 天折算为一年。'}
        </p>
        {!files.length && <p className="text-sm text-muted">请先在当前项目上传并解析两张表。</p>}
        <div className="grid gap-3 @3xl:grid-cols-2">
          {(['adsl', 'adae'] as const).map((table) => {
            const isAdsl = table === 'adsl';
            const id = isAdsl ? adslId : adaeId;
            const otherId = isAdsl ? adaeId : adslId;
            const info = isAdsl ? adslColumns : adaeColumns;
            const fields = isAdsl ? columnsAdsl : columnsAdae;
            return <fieldset key={table} className="min-w-0 space-y-3 rounded border border-border p-3">
              <legend className="px-1 text-sm font-semibold">{isAdsl ? 'ADSL 安全集' : 'ADAE 事件表'}</legend>
              <label className="grid gap-1 text-sm">{isAdsl ? 'ADSL 文件' : 'ADAE 文件'}
                <select aria-label={isAdsl ? 'ADSL 文件' : 'ADAE 文件'} required
                  className={selectStyle} value={id} onChange={(event) => chooseFile(table, event.target.value)}>
                  <option value="">选择当前项目文件</option>
                  {files.filter((file) => file.fileId !== otherId)
                    .map((file) => <option key={file.fileId} value={file.fileId}>{file.label}</option>)}
                </select>
              </label>
              {id && !info && <p role="status" className="text-sm text-muted">正在读取列名…</p>}
              {info?.error && <p role="alert" className="text-sm text-red-700">{info.error}</p>}
              <div className="grid grid-cols-1 gap-2 @sm:grid-cols-2">
                {fields.map(([field, label]) => column(field, label, info?.columns))}
                {isAdsl && mode === 'A' && column('exposure', '总暴露人年', info?.columns)}
                {isAdsl && mode === 'B' && column('start', '风险起点日期', info?.columns)}
                {isAdsl && mode === 'B' && column('censor', '观察截止日期', info?.columns)}
                {!isAdsl && mode === 'B' && column('onset', '事件起病日期', info?.columns)}
                {!isAdsl && <>{([
                  ['TEAE 真值（每行一项）', teae, setTeae], ['SAE 真值（每行一项）', sae, setSae],
                ] as const).map(([label, value, setter]) => <label key={label} className="grid gap-1 text-sm">
                  {label}
                  <textarea required rows={2} className={selectStyle} value={value}
                    onChange={(event) => { resetResult(); setter(event.target.value); }} />
                </label>)}</>}
              </div>
              {!isAdsl && <p className="text-xs text-muted">标志值按原文匹配，其他非缺失值按假值处理。</p>}
            </fieldset>;
          })}
        </div>
        <button type="submit" className="rounded bg-primary px-3 py-2 text-sm text-white disabled:opacity-50"
          disabled={working || !adslColumns?.columns.length || !adaeColumns?.columns.length}>
          {working ? '计算中…' : '计算 Safety AE 汇总'}
        </button>
        {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      </form>
      {shownResult && <section className="space-y-3" aria-label="Safety AE 汇总结果">
        <div className="flex flex-wrap items-center gap-2">
          {subsets.map((item) => <button key={item.id} type="button" aria-pressed={subset === item.id}
            className="rounded border border-border px-3 py-1 text-sm aria-pressed:bg-primary aria-pressed:text-white"
            onClick={() => setSubset(item.id)}>{item.label}</button>)}
          <button type="button" className="rounded border border-border px-3 py-1 text-sm"
            onClick={() => download('csv')}>下载全子集汇总 CSV</button>
          <button type="button" className="rounded border border-border px-3 py-1 text-sm"
            onClick={() => download('json')}>下载全子集汇总 JSON</button>
        </div>
        <SummaryTable result={shownResult} subset={subset} />
      </section>}
    </section>
  );
}
