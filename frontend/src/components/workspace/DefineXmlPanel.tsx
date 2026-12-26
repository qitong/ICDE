import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  Check,
  CheckSquare,
  FileCode2,
  Loader2,
  ShieldCheck,
  Upload,
} from 'lucide-react';
import {
  applyDefineXml,
  DefineXmlRequestGuard,
  inspectDefineXml,
  type DefineXmlAlignmentStatus,
  type DefineXmlApplyResponse,
  type DefineXmlInspectResponse,
  type DefineXmlVariableAlignment,
} from '../../services/defineXmlApi';

interface DefineXmlPanelProps {
  projectId: string;
  datasetId: string;
  fileId: string;
  datasetName: string;
  onCodebookApplied?: (resp: DefineXmlApplyResponse) => void;
}

type AlignmentFilter = 'all' | DefineXmlAlignmentStatus | 'unmapped';

function statusBadge(status: DefineXmlAlignmentStatus): { text: string; cls: string } {
  switch (status) {
    case 'matched':
      return { text: '已匹配', cls: 'bg-emerald-50 text-emerald-700 border-emerald-200' };
    case 'dataset_only':
      return { text: '实表多余（规范缺失）', cls: 'bg-amber-50 text-amber-800 border-amber-200' };
    case 'define_only':
      return { text: '规范多余（实表缺失）', cls: 'bg-slate-100 text-slate-700 border-slate-200' };
  }
}

function originBadgeClass(originType: string): string {
  const norm = originType.toLowerCase();
  if (norm.includes('derived')) return 'bg-purple-50 text-purple-700 border-purple-200';
  if (norm.includes('crf') || norm.includes('collected')) {
    return 'bg-blue-50 text-blue-700 border-blue-200';
  }
  if (norm.includes('edt') || norm.includes('predecessor')) {
    return 'bg-cyan-50 text-cyan-800 border-cyan-200';
  }
  if (norm.includes('assigned') || norm.includes('protocol')) {
    return 'bg-indigo-50 text-indigo-700 border-indigo-200';
  }
  return 'bg-gray-100 text-gray-700 border-gray-200';
}

function summarizeCodeList(row: DefineXmlVariableAlignment): string {
  if (!row.codelist) return '—';
  const entries = Object.entries(row.codelist.coded_values);
  const preview = entries
    .slice(0, 4)
    .map(([code, decode]) => (code === decode ? code : `${code}=${decode}`))
    .join(', ');
  const suffix = entries.length > 4 ? ` 等 ${entries.length} 项` : '';
  return `${row.codelist.name} (${row.codelist.declared_code_count}): ${preview}${suffix}`;
}

export function DefineXmlPanel({
  projectId,
  datasetId,
  fileId,
  datasetName,
  onCodebookApplied,
}: DefineXmlPanelProps) {
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [selectedItemGroupOid, setSelectedItemGroupOid] = useState<string>('');
  const [inspectResult, setInspectResult] = useState<DefineXmlInspectResponse | null>(null);
  const [checkedColumns, setCheckedColumns] = useState<Set<string>>(new Set());
  const [preserveManualOverrides, setPreserveManualOverrides] = useState<boolean>(true);
  const [filter, setFilter] = useState<AlignmentFilter>('all');
  const [inspecting, setInspecting] = useState<boolean>(false);
  const [applying, setApplying] = useState<boolean>(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [applySummary, setApplySummary] = useState<DefineXmlApplyResponse | null>(null);

  const guardRef = useRef(new DefineXmlRequestGuard());
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // Abort in-flight requests and clear panel state whenever project/dataset/file scope changes
  useEffect(() => {
    const guard = guardRef.current;
    guard.invalidate();
    setSelectedFile(null);
    setSelectedItemGroupOid('');
    setInspectResult(null);
    setCheckedColumns(new Set());
    setFilter('all');
    setInspecting(false);
    setApplying(false);
    setErrorMessage(null);
    setApplySummary(null);
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
    return () => {
      guard.invalidate();
    };
  }, [projectId, datasetId, fileId]);

  const runInspect = useCallback(
    async (xmlFile: File, itemGroupOid?: string) => {
      const { signal, isCurrent } = guardRef.current.begin();
      setInspecting(true);
      setErrorMessage(null);
      setApplySummary(null);
      try {
        const resp = await inspectDefineXml({
          projectId,
          datasetId,
          fileId,
          file: xmlFile,
          itemGroupOid: itemGroupOid || undefined,
          signal,
        });
        if (!isCurrent()) return;
        setInspectResult(resp);
        setSelectedItemGroupOid(resp.matched_item_group_oid);
        // Default: pre-check matched columns that have actionable differences and no manual override
        const initialChecked = new Set<string>();
        for (const v of resp.variables) {
          if (v.can_apply && !v.has_manual_override && (v.label_differs || v.codelist_differs || v.origin)) {
            initialChecked.add(v.column_name);
          }
        }
        setCheckedColumns(initialChecked);
      } catch (err: unknown) {
        if (!isCurrent()) return;
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setInspectResult(null);
        setCheckedColumns(new Set());
        setErrorMessage(err instanceof Error ? err.message : 'Define-XML 核验失败');
      } finally {
        if (isCurrent()) {
          setInspecting(false);
        }
      }
    },
    [datasetId, fileId, projectId]
  );

  const handleFileChange = (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0] ?? null;
    if (!file) return;
    setSelectedFile(file);
    setSelectedItemGroupOid('');
    void runInspect(file);
  };

  const handleItemGroupChange = (nextOid: string) => {
    setSelectedItemGroupOid(nextOid);
    if (selectedFile) {
      void runInspect(selectedFile, nextOid);
    }
  };

  const applicableColumns = useMemo(
    () => (inspectResult ? inspectResult.variables.filter((v) => v.can_apply).map((v) => v.column_name) : []),
    [inspectResult]
  );

  const filteredVariables = useMemo(() => {
    if (!inspectResult) return [];
    if (filter === 'all') return inspectResult.variables;
    if (filter === 'unmapped') {
      return inspectResult.variables.filter((v) => v.unmapped_code_count > 0);
    }
    return inspectResult.variables.filter((v) => v.alignment_status === filter);
  }, [filter, inspectResult]);

  const toggleColumn = (colName: string) => {
    setCheckedColumns((prev) => {
      const next = new Set(prev);
      if (next.has(colName)) {
        next.delete(colName);
      } else {
        next.add(colName);
      }
      return next;
    });
  };

  const handleApplySelected = async () => {
    if (!selectedFile || !inspectResult || checkedColumns.size === 0) return;
    const selectedList = Array.from(checkedColumns);
    const { signal, isCurrent } = guardRef.current.begin();
    setApplying(true);
    setErrorMessage(null);
    try {
      const resp = await applyDefineXml({
        projectId,
        datasetId,
        fileId,
        file: selectedFile,
        selectedColumns: selectedList,
        preserveManualOverrides,
        itemGroupOid: selectedItemGroupOid || inspectResult.matched_item_group_oid,
        signal,
      });
      if (!isCurrent()) return;
      setApplySummary(resp);
      onCodebookApplied?.(resp);
      // Re-inspect in read-only mode so alignment badges reflect updated #17 state
      const refreshed = await inspectDefineXml({
        projectId,
        datasetId,
        fileId,
        file: selectedFile,
        itemGroupOid: selectedItemGroupOid || inspectResult.matched_item_group_oid,
        signal,
      });
      if (!isCurrent()) return;
      setInspectResult(refreshed);
    } catch (err: unknown) {
      if (!isCurrent()) return;
      if (err instanceof DOMException && err.name === 'AbortError') return;
      setErrorMessage(err instanceof Error ? err.message : 'Define-XML 回填失败');
    } finally {
      if (isCurrent()) {
        setApplying(false);
      }
    }
  };

  return (
    <section
      className="p-5 space-y-4 overflow-auto"
      aria-label="Define-XML 规范对齐与字典回填"
    >
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <FileCode2 size={18} className="text-primary" />
            <h2 className="text-base font-semibold text-foreground">
              Define-XML v2.1 / v2.0 规范核验与字典回填
            </h2>
            {inspectResult && (
              <span
                data-testid="define-xml-spec-badge"
                className="inline-flex items-center px-2 py-0.5 text-xs font-medium rounded border bg-blue-50 text-blue-700 border-blue-200"
              >
                CDISC Define-XML {inspectResult.spec_version}
                {inspectResult.define_version_attr
                  ? ` (${inspectResult.define_version_attr})`
                  : ''}
              </span>
            )}
          </div>
          <p className="text-xs text-muted mt-1">
            目标数据集：<span className="font-mono text-foreground">{datasetName}</span> ·
            上传配套 <span className="font-mono">define.xml</span> 执行只读对齐体检，仅对研究者显式勾选的匹配列无损回填至 #17 变量字典。
          </p>
        </div>

        <span className="inline-flex items-center gap-1 text-xs px-2.5 py-1 rounded bg-emerald-50 text-emerald-700 border border-emerald-200">
          <ShieldCheck size={13} />
          RAW 0o444 不变 · Q2 零原值回显
        </span>
      </div>

      {/* Upload Box */}
      <div className="flex flex-wrap items-center gap-3 p-3 rounded-lg border border-dashed border-border bg-gray-50/70">
        <input
          ref={fileInputRef}
          type="file"
          accept=".xml,application/xml,text/xml"
          aria-label="上传 Define-XML 文件"
          onChange={handleFileChange}
          className="text-xs text-foreground file:mr-3 file:py-1.5 file:px-3 file:rounded file:border file:border-border file:text-xs file:font-medium file:bg-background file:text-foreground hover:file:bg-gray-100"
        />

        {selectedFile && (
          <button
            type="button"
            disabled={inspecting || applying}
            onClick={() => void runInspect(selectedFile, selectedItemGroupOid || undefined)}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded border border-border bg-background text-foreground hover:bg-gray-50 disabled:opacity-50"
          >
            {inspecting ? <Loader2 size={13} className="animate-spin" /> : <Upload size={13} />}
            重新只读核验
          </button>
        )}

        {inspectResult && inspectResult.available_item_groups.length > 1 && (
          <label className="inline-flex items-center gap-1.5 text-xs text-muted ml-auto">
            <span>匹配域 (ItemGroupDef):</span>
            <select
              aria-label="选择 Define-XML 域"
              value={selectedItemGroupOid}
              onChange={(e) => handleItemGroupChange(e.target.value)}
              disabled={inspecting || applying}
              className="text-xs px-2 py-1 rounded border border-border bg-background text-foreground"
            >
              {inspectResult.available_item_groups.map((ig) => (
                <option key={ig.oid} value={ig.oid}>
                  {ig.name} ({ig.variable_count} 列)
                </option>
              ))}
            </select>
          </label>
        )}
      </div>

      {/* Error & Apply Success Banners */}
      {errorMessage && (
        <div
          role="alert"
          className="flex items-start gap-2 px-3 py-2 rounded bg-red-50 border border-red-200 text-xs text-red-700"
        >
          <AlertCircle size={14} className="mt-0.5 flex-shrink-0" />
          <span>{errorMessage}</span>
        </div>
      )}

      {applySummary && (
        <div
          role="status"
          className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 rounded bg-emerald-50 border border-emerald-200 text-xs text-emerald-800"
        >
          <div className="flex items-center gap-1.5">
            <Check size={14} className="text-emerald-600" />
            <span>
              已回填 {applySummary.applied_count} 列至 #17 变量字典
              {applySummary.preserved_manual_override_count > 0
                ? `（已保护 ${applySummary.preserved_manual_override_count} 列既有人工纠偏）`
                : ''}
              。
            </span>
          </div>
          <span className="font-mono text-[11px] text-emerald-700">
            codebook_revision: {applySummary.codebook_revision.slice(0, 19)}…
          </span>
        </div>
      )}

      {/* Inspect Results */}
      {inspecting && !inspectResult && (
        <div className="flex items-center gap-2 text-xs text-muted py-6 justify-center">
          <Loader2 size={15} className="animate-spin" />
          <span>正在执行 XXE 安全预扫描与 Define-XML 对齐核验...</span>
        </div>
      )}

      {inspectResult && (
        <div className="space-y-4">
          {/* Summary Cards */}
          <div className="grid grid-cols-2 md:grid-cols-6 gap-2.5">
            <div className="p-2.5 rounded border border-border bg-background">
              <div className="text-[11px] text-muted">匹配变量</div>
              <div className="text-lg font-semibold text-emerald-700">
                {inspectResult.matched_count}
              </div>
            </div>
            <div className="p-2.5 rounded border border-border bg-background">
              <div className="text-[11px] text-muted">实表多余列</div>
              <div className="text-lg font-semibold text-amber-700">
                {inspectResult.dataset_only_count}
              </div>
            </div>
            <div className="p-2.5 rounded border border-border bg-background">
              <div className="text-[11px] text-muted">实表缺失列</div>
              <div className="text-lg font-semibold text-slate-700">
                {inspectResult.define_only_count}
              </div>
            </div>
            <div className="p-2.5 rounded border border-border bg-background">
              <div className="text-[11px] text-muted">标签差异</div>
              <div className="text-lg font-semibold text-blue-700">
                {inspectResult.label_diff_count}
              </div>
            </div>
            <div className="p-2.5 rounded border border-border bg-background">
              <div className="text-[11px] text-muted">码表未定义值计数</div>
              <div
                className={`text-lg font-semibold ${
                  inspectResult.total_unmapped_code_count > 0 ? 'text-amber-700' : 'text-emerald-700'
                }`}
              >
                {inspectResult.total_unmapped_code_count}
              </div>
            </div>
            <div className="p-2.5 rounded border border-border bg-background">
              <div className="text-[11px] text-muted">既有人工纠偏列</div>
              <div className="text-lg font-semibold text-indigo-700">
                {inspectResult.manual_override_count}
              </div>
            </div>
          </div>

          {/* Action Bar */}
          <div className="flex flex-wrap items-center justify-between gap-3 py-2 border-y border-border">
            <div className="flex flex-wrap items-center gap-1.5">
              {(
                [
                  ['all', `全部 (${inspectResult.variables.length})`],
                  ['matched', `已匹配 (${inspectResult.matched_count})`],
                  ['dataset_only', `实表多余 (${inspectResult.dataset_only_count})`],
                  ['define_only', `实表缺失 (${inspectResult.define_only_count})`],
                  ['unmapped', '码表未定义值'],
                ] as Array<[AlignmentFilter, string]>
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setFilter(key)}
                  className={`px-2 py-1 text-xs rounded border ${
                    filter === key
                      ? 'bg-primary text-white border-primary'
                      : 'bg-background text-foreground border-border hover:bg-gray-50'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <label className="inline-flex items-center gap-1.5 text-xs text-foreground">
                <input
                  type="checkbox"
                  checked={preserveManualOverrides}
                  onChange={(e) => setPreserveManualOverrides(e.target.checked)}
                />
                <span>保护既有 #17 人工纠偏（不静默覆盖）</span>
              </label>
              <span className="text-[11px] text-muted">
                既往 Define-XML 回填字段可随新版规范直接更新；如需覆盖研究者手工修改字段，请取消勾选。
              </span>

              <button
                type="button"
                onClick={() => setCheckedColumns(new Set(applicableColumns))}
                disabled={applicableColumns.length === 0 || applying}
                className="text-xs text-primary hover:underline disabled:opacity-50"
              >
                全选可回填列
              </button>
              <button
                type="button"
                onClick={() => setCheckedColumns(new Set())}
                disabled={checkedColumns.size === 0 || applying}
                className="text-xs text-muted hover:underline disabled:opacity-50"
              >
                清空勾选
              </button>

              <button
                type="button"
                disabled={checkedColumns.size === 0 || applying || inspecting}
                onClick={() => void handleApplySelected()}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded ${
                  checkedColumns.size > 0
                    ? 'bg-primary text-white hover:bg-primary/90'
                    : 'bg-gray-100 text-gray-400 cursor-not-allowed'
                }`}
              >
                {applying ? (
                  <Loader2 size={13} className="animate-spin" />
                ) : (
                  <CheckSquare size={13} />
                )}
                应用已勾选列至变量字典 ({checkedColumns.size})
              </button>
            </div>
          </div>

          {/* Alignment Table */}
          <div className="overflow-x-auto border border-border rounded-lg">
            <table className="w-full text-left border-collapse text-xs">
              <thead className="bg-gray-50 border-b border-border text-muted">
                <tr>
                  <th className="px-2.5 py-2 w-10 text-center">勾选</th>
                  <th className="px-2.5 py-2">列名</th>
                  <th className="px-2.5 py-2">对齐状态</th>
                  <th className="px-2.5 py-2">实表标签 / Define 标签</th>
                  <th className="px-2.5 py-2">def:Origin 来源</th>
                  <th className="px-2.5 py-2">受控码表 &amp; 未定义值计数</th>
                  <th className="px-2.5 py-2">人工纠偏提示</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/60">
                {filteredVariables.map((row) => {
                  const badge = statusBadge(row.alignment_status);
                  const isChecked = checkedColumns.has(row.column_name);
                  return (
                    <tr
                      key={`${row.alignment_status}:${row.column_name}`}
                      className="hover:bg-gray-50/60"
                    >
                      <td className="px-2.5 py-2 text-center align-top">
                        <input
                          type="checkbox"
                          aria-label={`勾选回填 ${row.column_name}`}
                          disabled={!row.can_apply || applying}
                          checked={isChecked}
                          onChange={() => toggleColumn(row.column_name)}
                        />
                      </td>
                      <td className="px-2.5 py-2 align-top font-mono font-medium text-foreground">
                        <div>{row.column_name}</div>
                        {row.define_name && row.define_name !== row.column_name && (
                          <div className="text-[11px] text-muted">Define: {row.define_name}</div>
                        )}
                      </td>
                      <td className="px-2.5 py-2 align-top">
                        <span
                          className={`inline-flex px-2 py-0.5 rounded border text-[11px] font-medium ${badge.cls}`}
                        >
                          {badge.text}
                        </span>
                      </td>
                      <td className="px-2.5 py-2 align-top space-y-0.5">
                        <div className="text-muted">
                          实表：{row.dataset_label || '—'}
                        </div>
                        <div className={row.label_differs ? 'text-blue-700 font-medium' : 'text-foreground'}>
                          Define：{row.define_label || '—'}
                        </div>
                      </td>
                      <td className="px-2.5 py-2 align-top">
                        {row.origin ? (
                          <div className="space-y-0.5">
                            <span
                              className={`inline-flex px-2 py-0.5 rounded border text-[11px] font-medium ${originBadgeClass(
                                row.origin.type
                              )}`}
                            >
                              {row.origin.badge}
                            </span>
                            {row.origin.description && (
                              <div className="text-[11px] text-muted">{row.origin.description}</div>
                            )}
                          </div>
                        ) : (
                          <span className="text-muted">—</span>
                        )}
                      </td>
                      <td className="px-2.5 py-2 align-top space-y-1">
                        {row.codelist ? (
                          <>
                            <div className="text-foreground">{summarizeCodeList(row)}</div>
                            {row.alignment_status === 'matched' && (
                              <div className="flex items-center gap-1.5">
                                {row.unmapped_code_count > 0 ? (
                                  <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200 text-[11px] font-medium">
                                    <AlertTriangle size={11} />
                                    未定义值计数: {row.unmapped_code_count}（不回显原始值）
                                  </span>
                                ) : (
                                  <span className="text-[11px] text-emerald-700">
                                    未定义值计数: 0（已核验 {row.checked_non_missing_count} 条非缺失值）
                                  </span>
                                )}
                              </div>
                            )}
                          </>
                        ) : (
                          <span className="text-muted">—</span>
                        )}
                      </td>
                      <td className="px-2.5 py-2 align-top">
                        {row.has_manual_override ? (
                          <span className="inline-flex px-2 py-0.5 rounded border bg-indigo-50 text-indigo-700 border-indigo-200 text-[11px]">
                            已有人工纠偏 ({row.manual_override_fields.join(', ')})
                          </span>
                        ) : (
                          <span className="text-muted">无</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
                {filteredVariables.length === 0 && (
                  <tr>
                    <td colSpan={7} className="text-center py-6 text-muted">
                      当前筛选条件下无匹配记录。
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>

          <p className="text-[11px] text-muted">{inspectResult.governance_notice}</p>
        </div>
      )}
    </section>
  );
}
