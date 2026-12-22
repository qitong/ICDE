import { useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, Loader2, Plus, RefreshCw, X } from 'lucide-react';
import { useApp } from '../../contexts/AppContext';
import { api } from '../../services/api';
import {
  previewSubjectCoverage,
  SubjectCoverageRequestGuard,
  type CoverageAnchorCounts,
  type CoverageSelection,
  type CoverageTableCounts,
  type SubjectCoverageResponse,
} from '../../services/subjectCoverageApi';
import type { Dataset, DatasetFile } from '../../types';

interface Props {
  studyName: string;
  versionName: string;
  onClose: () => void;
}

interface FileOption {
  dataset: Dataset;
  file: DatasetFile;
  columns: string[];
}

const EMPTY: CoverageSelection = { dataset_id: '', file_id: '', key_column: '' };

function percentage(numerator: number, denominator: number): string {
  return denominator ? `${(100 * numerator / denominator).toFixed(1)}%` : '—';
}

function optionFor(options: FileOption[], selection: CoverageSelection): FileOption | undefined {
  return options.find((item) => item.dataset.id === selection.dataset_id && item.file.id === selection.file_id);
}

export function SubjectCoverageModal({ studyName, versionName, onClose }: Props) {
  const { state, viewFile, setActiveTab } = useApp();
  const projectId = state.currentProjectId;
  const initialProject = useRef(projectId);
  const listGuard = useRef(new SubjectCoverageRequestGuard());
  const previewGuard = useRef(new SubjectCoverageRequestGuard());
  const [loaded, setLoaded] = useState<{ projectId: string; datasets: Dataset[] } | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [loadingList, setLoadingList] = useState(false);
  const [retryList, setRetryList] = useState(0);
  const [anchor, setAnchor] = useState<CoverageSelection>(EMPTY);
  const [tables, setTables] = useState<CoverageSelection[]>([{ ...EMPTY }]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<{ key: string; data: SubjectCoverageResponse } | null>(null);

  useEffect(() => {
    if (projectId !== initialProject.current) onClose();
  }, [projectId, onClose]);

  useEffect(() => {
    if (!projectId) return;
    const guard = listGuard.current;
    const handle = guard.begin();
    setLoadingList(true);
    setListError(null);
    setLoaded(null);
    void api.listDatasets({ projectId }, handle.signal).then((datasets) => {
      if (handle.isCurrent()) setLoaded({ projectId, datasets });
    }).catch((caught: unknown) => {
      if (handle.isCurrent()) setListError(caught instanceof Error ? caught.message : '读取表格清单失败');
    }).finally(() => {
      if (handle.isCurrent()) setLoadingList(false);
    });
    return () => guard.invalidate();
  }, [projectId, retryList]);

  useEffect(() => () => {
    listGuard.current.invalidate();
    previewGuard.current.invalidate();
  }, []);

  const options = useMemo<FileOption[]>(() => {
    if (!projectId || loaded?.projectId !== projectId) return [];
    return loaded.datasets
      .filter((dataset) => dataset.project_id === projectId &&
        dataset.study_name === studyName && dataset.version_name === versionName)
      .flatMap((dataset) => (dataset.files ?? [])
        .filter((file) => file.parse_status === 'parsed' &&
          ['csv', 'xlsx', 'xls', 'sas7bdat', 'xpt', 'parquet'].includes(file.file_type.toLowerCase().replace(/^\./, '')))
        .map((file) => ({ dataset, file, columns: Object.keys(file.column_labels ?? {}) }))
        .filter((item) => item.columns.length > 0));
  }, [loaded, projectId, studyName, versionName]);

  const scopeKey = JSON.stringify({ projectId, studyName, versionName, anchor, tables });
  const visibleResult = result?.key === scopeKey && result.data.project_id === projectId ? result.data : null;

  const invalidate = () => {
    previewGuard.current.invalidate();
    setResult(null);
    setError(null);
    setBusy(false);
  };

  const chooseFile = (fileId: string): CoverageSelection => {
    const selected = options.find((item) => item.file.id === fileId);
    if (!selected) return { ...EMPTY };
    const suggested = selected.dataset.patient_id_column ?? '';
    return {
      dataset_id: selected.dataset.id,
      file_id: selected.file.id,
      key_column: selected.columns.includes(suggested) ? suggested : '',
    };
  };

  const updateTable = (index: number, next: CoverageSelection) => {
    invalidate();
    setTables((current) => current.map((item, position) => position === index ? next : item));
  };

  const canPreview = Boolean(projectId && anchor.dataset_id && anchor.key_column &&
    tables.length >= 1 && tables.length <= 5 && tables.every((item) => item.dataset_id && item.key_column) &&
    new Set([anchor, ...tables].map((item) => item.file_id)).size === tables.length + 1);

  const submit = async () => {
    if (!projectId || !canPreview) return;
    const requestKey = scopeKey;
    const handle = previewGuard.current.begin();
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const data = await previewSubjectCoverage({
        project_id: projectId,
        study_name: studyName,
        version_name: versionName,
        anchor,
        tables,
      }, handle.signal);
      if (handle.isCurrent()) setResult({ key: requestKey, data });
    } catch (caught) {
      if (handle.isCurrent()) setError(caught instanceof Error ? caught.message : '核查失败，请重试');
    } finally {
      if (handle.isCurrent()) setBusy(false);
    }
  };

  const jump = (counts: CoverageAnchorCounts, tab: 'content' | 'variables') => {
    const selected = options.find((item) => item.file.id === counts.file_id && item.dataset.id === counts.dataset_id);
    if (!selected) return;
    void viewFile(selected.dataset.id, selected.file.id, selected.file.original_name, selected.file.file_type);
    if (tab === 'variables') setActiveTab('variables');
    onClose();
  };

  const selectionRow = (selection: CoverageSelection, label: string, onChange: (next: CoverageSelection) => void, testId: string) => {
    const selected = optionFor(options, selection);
    return (
      <div className="grid grid-cols-1 gap-2 rounded-lg border border-border bg-surface p-3 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <label className="text-xs font-semibold text-muted">
          {label} · 数据集 / 文件
          <select data-testid={`${testId}-file`} value={selection.file_id}
            onChange={(event) => onChange(chooseFile(event.target.value))}
            className="mt-1 w-full rounded-md border border-border bg-white px-2 py-2 text-sm text-foreground">
            <option value="">选择已解析文件</option>
            {options.map(({ dataset, file }) => (
              <option key={file.id} value={file.id}>{dataset.name} / {file.original_name}</option>
            ))}
          </select>
        </label>
        <label className="text-xs font-semibold text-muted">
          受试者键列
          <select data-testid={`${testId}-key`} value={selection.key_column}
            disabled={!selected}
            onChange={(event) => onChange({ ...selection, key_column: event.target.value })}
            className="mt-1 w-full rounded-md border border-border bg-white px-2 py-2 text-sm text-foreground disabled:opacity-50">
            <option value="">选择表头列</option>
            {selected?.columns.map((column) => <option key={column} value={column}>{column}</option>)}
          </select>
        </label>
        {selected?.dataset.is_stale && (
          <div className="flex items-center gap-1 text-xs text-amber-800 sm:col-span-2">
            <AlertTriangle size={13} /> Stale：{selected.dataset.stale_reason || '派生表上游已变化'}；覆盖率不表示锁库就绪。
          </div>
        )}
      </div>
    );
  };

  const resultRow = (item: CoverageTableCounts, label: string) => (
    <div key={item.file_id} className="rounded-lg border border-border p-3" data-testid={`subject-coverage-result-${item.file_id}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="font-semibold text-sm text-foreground">{label} · {item.dataset_name} / {item.file_name}</div>
        <div className="flex gap-2 text-xs">
          <button type="button" className="text-primary hover:underline" onClick={() => jump(item, 'content')}>预览文件</button>
          <button type="button" className="text-primary hover:underline" onClick={() => jump(item, 'variables')}>变量字典</button>
        </div>
      </div>
      {item.is_stale && <p className="mt-1 text-xs text-amber-800">Stale：覆盖率不表示锁库就绪。</p>}
      <div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs text-foreground sm:grid-cols-4">
        <span>表行数 {item.row_count}</span><span>非缺失唯一键 {item.unique_key_count}</span>
        <span>匹配锚表唯一键 {item.matched_count}</span><span>锚表缺席唯一键 {item.anchor_missing_count}</span>
        <span>表独有唯一键 {item.table_only_count}</span><span>空/缺失键行 {item.empty_key_row_count}</span>
        <span>重复额外行 {item.duplicate_extra_row_count}</span>
        <span>覆盖率（匹配唯一键 / 锚表基数） {item.coverage_numerator}/{item.coverage_denominator} = {percentage(item.coverage_numerator, item.coverage_denominator)}</span>
      </div>
    </div>
  );

  const anchorRow = (item: CoverageAnchorCounts) => (
    <div className="rounded-lg border border-border p-3" data-testid="subject-coverage-anchor-summary">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="font-semibold text-sm text-foreground">锚表基数 · {item.dataset_name} / {item.file_name}</div>
        <div className="flex gap-2 text-xs">
          <button type="button" className="text-primary hover:underline" onClick={() => jump(item, 'content')}>预览文件</button>
          <button type="button" className="text-primary hover:underline" onClick={() => jump(item, 'variables')}>变量字典</button>
        </div>
      </div>
      {item.is_stale && <p className="mt-1 text-xs text-amber-800">Stale：此基数不表示锁库就绪。</p>}
      <div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs text-foreground sm:grid-cols-4">
        <span>表行数 {item.row_count}</span>
        <span>锚表基数 {item.unique_key_count} 个非缺失唯一键</span>
        <span>空/缺失键行 {item.empty_key_row_count}</span>
        <span>重复额外行 {item.duplicate_extra_row_count}</span>
      </div>
    </div>
  );

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="presentation"
      onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <div role="dialog" aria-modal="true" aria-labelledby="subject-coverage-title"
        data-testid="subject-coverage-modal"
        className="flex max-h-[90vh] w-full max-w-4xl flex-col overflow-hidden rounded-xl border border-border bg-background shadow-xl">
        <header className="flex items-start justify-between gap-3 border-b border-border px-5 py-4">
          <div>
            <h2 id="subject-coverage-title" className="font-semibold text-foreground">跨表受试者键覆盖核查</h2>
            <p className="mt-1 text-xs text-muted">{studyName} / {versionName} · 同一分期，一张受试者级锚表与 1–5 张伴随表</p>
          </div>
          <button type="button" aria-label="关闭覆盖核查" onClick={onClose} className="text-muted hover:text-foreground"><X size={18} /></button>
        </header>
        <div className="space-y-3 overflow-y-auto p-5">
          <p className="rounded-md bg-amber-50 p-2 text-xs text-amber-950">只读计数；行数与唯一受试者键数是不同单位。覆盖不等于入排、事件发生率或统计推断；结果不保存，刷新后重新读取文件。</p>
          {loadingList && <p className="flex items-center gap-2 text-xs text-muted"><Loader2 size={14} className="animate-spin" />读取本项目文件清单…</p>}
          {listError && <div role="alert" className="text-sm text-red-700">{listError} <button type="button" onClick={() => setRetryList((n) => n + 1)} className="underline">重试</button></div>}
          {!loadingList && !listError && options.length < 2 && <p className="text-sm text-muted">此分期需要至少两张含已解析表头的文件。</p>}
          {selectionRow(anchor, '锚表', (next) => { invalidate(); setAnchor(next); }, 'subject-coverage-anchor')}
          {tables.map((selection, index) => (
            <div key={index} className="flex items-start gap-2">
              <div className="min-w-0 flex-1">{selectionRow(selection, `伴随表 ${index + 1}`, (next) => updateTable(index, next), `subject-coverage-table-${index}`)}</div>
              {tables.length > 1 && <button type="button" aria-label={`移除伴随表 ${index + 1}`} onClick={() => { invalidate(); setTables((items) => items.filter((_, i) => i !== index)); }} className="mt-3 text-muted hover:text-red-700"><X size={16} /></button>}
            </div>
          ))}
          {tables.length < 5 && <button type="button" onClick={() => { invalidate(); setTables((items) => [...items, { ...EMPTY }]); }} className="flex items-center gap-1 text-xs text-primary"><Plus size={14} />添加伴随表</button>}
          {error && <div role="alert" className="rounded-md bg-red-50 p-3 text-sm text-red-800">{error} <button type="button" onClick={() => void submit()} className="ml-2 underline">重试</button></div>}
          {visibleResult && <section className="space-y-2" data-testid="subject-coverage-results">
            <h3 className="font-semibold text-sm">本次覆盖结果</h3>
            {anchorRow(visibleResult.anchor)}
            {visibleResult.tables.map((item, index) => resultRow(item, `伴随表 ${index + 1}`))}
            <p className="rounded-md bg-primary/10 p-3 text-sm font-semibold text-primary">锚表及全部伴随表共同覆盖：{visibleResult.common_coverage_count}/{visibleResult.common_coverage_denominator} 个锚表唯一键同时存在于所有所选表</p>
          </section>}
        </div>
        <footer className="flex justify-end gap-2 border-t border-border px-5 py-3">
          <button type="button" onClick={() => setRetryList((n) => n + 1)} className="flex items-center gap-1 rounded-md border border-border px-3 py-2 text-xs"><RefreshCw size={13} />刷新清单</button>
          <button type="button" data-testid="subject-coverage-preview" disabled={!canPreview || busy || loadingList}
            onClick={() => void submit()} className="rounded-md bg-primary px-4 py-2 text-xs font-semibold text-white disabled:opacity-40">
            {busy ? '计算中…' : '预览覆盖'}
          </button>
        </footer>
      </div>
    </div>
  );
}
