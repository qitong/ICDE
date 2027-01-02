import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  BookOpen,
  Check,
  Download,
  FileSpreadsheet,
  KeyRound,
  Loader2,
  Plus,
  RotateCcw,
  ArrowRightLeft,
  Save,
  Search,
  ShieldCheck,
  Tags,
  Upload,
  X,
} from 'lucide-react';
import { useApp } from '../../contexts/AppContext';
import { BaselinePreviewPanel } from './BaselinePreviewPanel';
import { DefineXmlPanel } from './DefineXmlPanel';
import { Table1Panel } from './Table1Panel';
import { SurvivalPanel } from './SurvivalPanel';
import { compareCodebooks, type DiffStatus, type CodebookDiffItem } from '../../utils/codebookCompare';
import { api } from '../../services/api';
import type {
  ClinicalRole,
  CodebookExportFormat,
  DatasetVariableProfile,
  DatasetVariablesResponse,
  TabularFileOption,
  DatasetSummary,
  VariableDataType,
} from '../../types';
import {
  buildDirtyUpdateItems,
  buildDraftMapFromVariables,
  CLINICAL_GOVERNANCE_FOOTNOTE,
  CLINICAL_ROLE_OPTIONS,
  CodebookRequestGuard,
  filterVariablesBySearch,
  formatCompletenessSummary,
  formatQuantileValue,
  isDraftRowDirty,
  resolveActiveCodebookTarget,
  runExportVariablesCodebookFlow,
  runLoadVariablesCodebookFlow,
  runResetVariablesCodebookFlow,
  runSaveVariablesCodebookFlow,
  startGuardedCodebookFileImport,
  VARIABLE_DATA_TYPE_OPTIONS,
  type VariableDraftRow,
} from '../../utils/variablesCodebook';

interface ValueLabelModalState {
  columnName: string;
  entries: Array<{ code: string; meaning: string }>;
}

function comparedFieldText(profile: DatasetVariableProfile | undefined, field: string): string {
  if (!profile) return '-';
  switch (field) {
    case 'label':
      return profile.label ?? '-';
    case 'effective_data_type':
      return profile.effective_data_type;
    case 'unit':
      return profile.unit ?? '-';
    case 'clinical_role':
      return profile.clinical_role;
    default:
      return '-';
  }
}

export function VariablesCodebookView() {
  const { state, projectEpochCoordinator, loadDatasets, setActiveTab } = useApp();
  const target = useMemo(
    () =>
      resolveActiveCodebookTarget({
        currentProjectId: state.currentProjectId,
        selectedScriptId: state.selectedScriptId,
        selectedDatasetId: state.selectedDatasetId,
        selectedFilePreview: state.selectedFilePreview,
      }),
    [
      state.currentProjectId,
      state.selectedScriptId,
      state.selectedDatasetId,
      state.selectedFilePreview,
    ]
  );

  const [selectedFileId, setSelectedFileId] = useState<string | undefined>(
    target.preferredFileId
  );
  const [codebookData, setCodebookData] = useState<DatasetVariablesResponse | null>(null);
  const [codebookEpoch, setCodebookEpoch] = useState(0);
  const [availableFiles, setAvailableFiles] = useState<TabularFileOption[]>([]);
  const [datasetHeaderName, setDatasetHeaderName] = useState<string>('');
  const [drafts, setDrafts] = useState<Record<string, VariableDraftRow>>({});
  const [searchQuery, setSearchQuery] = useState('');
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [successBanner, setSuccessBanner] = useState<string | null>(null);
  const [missingCodeInputs, setMissingCodeInputs] = useState<Record<string, string>>({});
  const [baselineMode, setBaselineMode] = useState(false);
  const [table1Mode, setTable1Mode] = useState(false);
  const [survivalMode, setSurvivalMode] = useState(false);
  const [defineXmlMode, setDefineXmlMode] = useState(false);
  const [compareMode, setCompareMode] = useState(false);
  const [compareTargetDatasetId, setCompareTargetDatasetId] = useState<string>('');
  const [compareTargetFileId, setCompareTargetFileId] = useState<string>('');
  const [compareAvailableFiles, setCompareAvailableFiles] = useState<TabularFileOption[]>([]);
  const [diffFilter, setDiffFilter] = useState<DiffStatus | 'all'>('all');
  const [diffs, setDiffs] = useState<CodebookDiffItem[] | null>(null);
  const [compareLoading, setCompareLoading] = useState(false);
  const compareTicketRef = useRef(0);

const [valueLabelModal, setValueLabelModal] = useState<ValueLabelModalState | null>(null);

  const guardRef = useRef(new CodebookRequestGuard());
  const mountedRef = useRef(true);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const lastCanonicalLoadedKeyRef = useRef<string>('');

  useEffect(() => {
    mountedRef.current = true;
    const guard = guardRef.current;
    return () => {
      mountedRef.current = false;
      guard.invalidateAll();
    };
  }, []);

  const effectiveScope = useMemo(
    () => ({
      projectId: target.projectId,
      datasetId: target.datasetId,
      fileId: selectedFileId,
    }),
    [target.projectId, target.datasetId, selectedFileId]
  );

  const applyResolvedCodebook = useCallback(
    (resp: DatasetVariablesResponse, notice?: string) => {
      lastCanonicalLoadedKeyRef.current = `${resp.project_id}::${resp.dataset_id}::${resp.file_id}`;
      setSelectedFileId(resp.file_id);
      setCodebookData(resp);
      setCodebookEpoch(epoch => epoch + 1);
      setAvailableFiles(resp.available_files);
      setDatasetHeaderName(resp.dataset_name);
      setDrafts(buildDraftMapFromVariables(resp.variables));
      if (notice) {
        setSuccessBanner(notice);
      }
    },
    []
  );

  const loadCodebook = useCallback(async (notice?: string) => {
    guardRef.current.syncTarget(effectiveScope);
    await runLoadVariablesCodebookFlow({
      scope: effectiveScope,
      coordinator: projectEpochCoordinator,
      guard: guardRef.current,
      api,
      onLoading: setLoading,
      onError: setErrorBanner,
      onResolved: (resp) => applyResolvedCodebook(resp, notice),
    });
  }, [applyResolvedCodebook, effectiveScope, projectEpochCoordinator]);

  useEffect(() => {
    if (!effectiveScope.projectId || !effectiveScope.datasetId) {
      return;
    }
    const candidateKey = `${effectiveScope.projectId}::${effectiveScope.datasetId}::${
      effectiveScope.fileId ?? ''
    }`;
    if (
      effectiveScope.fileId &&
      lastCanonicalLoadedKeyRef.current === candidateKey
    ) {
      return;
    }
    void loadCodebook();
  }, [effectiveScope, loadCodebook]);

  const isScopeStaleOrLoading =
    loading ||
    !codebookData ||
    Boolean(selectedFileId && codebookData.file_id !== selectedFileId);

  const codebookFileType = availableFiles.find((file) => file.id === codebookData?.file_id)?.file_type;
  const isDatasetJSON = codebookFileType === 'json' || codebookFileType === 'ndjson';
  const LabelEditor = isDatasetJSON ? 'textarea' : 'input';

  const dirtyUpdates = useMemo(
    () =>
      !isScopeStaleOrLoading && codebookData
        ? buildDirtyUpdateItems(codebookData.variables, drafts, undefined, isDatasetJSON)
        : [],
    [codebookData, drafts, isDatasetJSON, isScopeStaleOrLoading]
  );

  const filteredVariables = useMemo(
    () =>
      !isScopeStaleOrLoading && codebookData
        ? filterVariablesBySearch(codebookData.variables, drafts, searchQuery)
        : [],
    [codebookData, drafts, isScopeStaleOrLoading, searchQuery]
  );

  const handleFileSelectChange = useCallback(
    (nextFileId: string) => {
      if (!effectiveScope.projectId || !effectiveScope.datasetId) return;
      if (nextFileId === selectedFileId && codebookData?.file_id === nextFileId) {
        return;
      }
      // Immediately switch active guard target & purge stale File A payload/drafts
      // BEFORE File B's GET settles so File A can never be mutated or exported!
      guardRef.current.syncTarget({
        projectId: effectiveScope.projectId,
        datasetId: effectiveScope.datasetId,
        fileId: nextFileId,
      });
      projectEpochCoordinator.abortKeys([
        'datasetVariablesMutate',
        'datasetVariablesExport',
      ]);
      lastCanonicalLoadedKeyRef.current = '';
      setSelectedFileId(nextFileId);
      setCodebookData(null);
      setDrafts({});
      setMissingCodeInputs({});
      setValueLabelModal(null);
      setBaselineMode(false);
      setTable1Mode(false);
      setSurvivalMode(false);
      setDefineXmlMode(false);
      setSaving(false);
      setExporting(false);
      setErrorBanner(null);
      setSuccessBanner(null);
    },
    [codebookData?.file_id, effectiveScope.datasetId, effectiveScope.projectId, projectEpochCoordinator, selectedFileId]
  );

  const updateRowDraft = useCallback(
    (columnName: string, updater: (prev: VariableDraftRow) => VariableDraftRow) => {
      setSuccessBanner(null);
      setDrafts((prev) => {
        const current = prev[columnName];
        if (!current) return prev;
        return {
          ...prev,
          [columnName]: updater(current),
        };
      });
    },
    []
  );


  const invalidateCompareRequest = useCallback(() => {
    compareTicketRef.current += 1;
    setDiffs(null);
    setCompareLoading(false);
    setErrorBanner(null);
  }, []);

  const handleExitCompare = useCallback(() => {
    invalidateCompareRequest();
    setCompareMode(false);
    setCompareTargetDatasetId('');
    setCompareTargetFileId('');
    setCompareAvailableFiles([]);
    setDiffFilter('all');
  }, [invalidateCompareRequest]);

  useEffect(() => {
    handleExitCompare();
    setSurvivalMode(false);
    setDefineXmlMode(false);
  }, [effectiveScope.projectId, effectiveScope.datasetId, effectiveScope.fileId, handleExitCompare]);

  const handleRunCompare = async (datasetId: string, fileId?: string) => {
    invalidateCompareRequest();
    if (!datasetId || !effectiveScope.projectId || !codebookData) return;
    const ticket = compareTicketRef.current;
    setCompareLoading(true);
    try {
      const resp = await api.getDatasetVariables(datasetId, effectiveScope.projectId, fileId ? { fileId } : undefined);
      if (ticket !== compareTicketRef.current) return;

      setCompareAvailableFiles(resp.available_files || []);
      setCompareTargetFileId(resp.file_id || '');

      const results = compareCodebooks(resp.variables, codebookData.variables);
      if (ticket !== compareTicketRef.current) return;
      setDiffs(results);
    } catch (e: unknown) {
      if (ticket !== compareTicketRef.current) return;
      setDiffs(null);
      setErrorBanner(e instanceof Error ? e.message : 'Failed to load comparison dictionary.');
    } finally {
      if (ticket === compareTicketRef.current) {
        setCompareLoading(false);
      }
    }
  };

  const handleSaveChanges = async (onlyColumnName?: string) => {
    if (isScopeStaleOrLoading || !codebookData) return;
    const updates = buildDirtyUpdateItems(
      codebookData.variables,
      drafts,
      onlyColumnName,
      isDatasetJSON
    );
    if (updates.length === 0) return;

    const activeScope = {
      projectId: effectiveScope.projectId,
      datasetId: effectiveScope.datasetId,
      fileId: codebookData.file_id,
    };

    const res = await runSaveVariablesCodebookFlow({
      scope: activeScope,
      updates,
      coordinator: projectEpochCoordinator,
      guard: guardRef.current,
      api,
      onSaving: setSaving,
      onError: setErrorBanner,
      onSaved: (resp) => {
        applyResolvedCodebook(
          resp,
          onlyColumnName
            ? `已保存变量 ${onlyColumnName} 的字典修改并重新计算分布画像`
            : `已保存 ${updates.length} 列变量字典修改并同步至 @ 引用与分析工具上下文`
        );
        if (effectiveScope.projectId) {
          void loadDatasets(effectiveScope.projectId);
        }
      },
    });

    if (res.committed) {
      setErrorBanner(null);
    }
  };

  const handleResetColumn = async (columnName: string, resetTypeOnly: boolean) => {
    if (isScopeStaleOrLoading || !codebookData) return;
    const activeScope = {
      projectId: effectiveScope.projectId,
      datasetId: effectiveScope.datasetId,
      fileId: codebookData.file_id,
    };

    await runResetVariablesCodebookFlow({
      scope: activeScope,
      columnNames: [columnName],
      resetTypeOnly,
      coordinator: projectEpochCoordinator,
      guard: guardRef.current,
      api,
      onSaving: setSaving,
      onError: setErrorBanner,
      onReset: (resp) => {
        applyResolvedCodebook(
          resp,
          resetTypeOnly
            ? `已将 ${columnName} 恢复为初始推断类型`
            : `已重置 ${columnName} 的人工字典配置`
        );
        if (effectiveScope.projectId) {
          void loadDatasets(effectiveScope.projectId);
        }
      },
    });
  };

  const handleExport = async (format: CodebookExportFormat) => {
    if (isScopeStaleOrLoading || !codebookData) return;
    const activeScope = {
      projectId: effectiveScope.projectId,
      datasetId: effectiveScope.datasetId,
      fileId: codebookData.file_id,
    };

    await runExportVariablesCodebookFlow({
      scope: activeScope,
      format,
      coordinator: projectEpochCoordinator,
      guard: guardRef.current,
      api,
      onExporting: setExporting,
      onError: setErrorBanner,
      onExported: ({ content, filename, contentType }) => {
        const blob = new Blob([content], { type: contentType });
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement('a');
        anchor.href = url;
        anchor.download = filename;
        document.body.appendChild(anchor);
        anchor.click();
        document.body.removeChild(anchor);
        URL.revokeObjectURL(url);
        setSuccessBanner(`已导出变量字典文件 ${filename}（已按 Q2 剥离个体样本值）`);
      },
    });
  };

  const handleImportFileSelected = (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file || isScopeStaleOrLoading || !codebookData) return;

    const capturedScope = {
      projectId: effectiveScope.projectId,
      datasetId: effectiveScope.datasetId,
      fileId: codebookData.file_id,
    };

    const { promise } = startGuardedCodebookFileImport({
      file,
      scope: capturedScope,
      mountedRef,
      coordinator: projectEpochCoordinator,
      guard: guardRef.current,
      createReader: () => new FileReader(),
      api,
      onSaving: setSaving,
      onError: setErrorBanner,
      onImported: (resp) => {
        applyResolvedCodebook(
          resp,
          `已成功导入字典文件 ${file.name}（共 ${resp.variables.length} 列）`
        );
        if (effectiveScope.projectId) {
          void loadDatasets(effectiveScope.projectId);
        }
      },
    });
    void promise;
  };

  const handleAddMissingCode = (columnName: string) => {
    const raw = (missingCodeInputs[columnName] ?? '').trim();
    if (!raw) return;
    updateRowDraft(columnName, (prev) => {
      if (prev.missing_codes.includes(raw)) return prev;
      return {
        ...prev,
        missing_codes: [...prev.missing_codes, raw],
      };
    });
    setMissingCodeInputs((prev) => ({ ...prev, [columnName]: '' }));
  };

  const handleRemoveMissingCode = (columnName: string, targetCode: string) => {
    updateRowDraft(columnName, (prev) => ({
      ...prev,
      missing_codes: prev.missing_codes.filter((c) => c !== targetCode),
    }));
  };

  const openValueLabelsEditor = (columnName: string) => {
    const draft = drafts[columnName];
    if (!draft) return;
    const existingEntries = Object.entries(draft.value_labels).map(([code, meaning]) => ({
      code,
      meaning,
    }));
    setValueLabelModal({
      columnName,
      entries:
        existingEntries.length > 0
          ? existingEntries
          : [
              { code: '0', meaning: '' },
              { code: '1', meaning: '' },
            ],
    });
  };

  const commitValueLabelsModal = () => {
    if (!valueLabelModal) return;
    const nextMap: Record<string, string> = {};
    for (const pair of valueLabelModal.entries) {
      const code = pair.code.trim();
      if (code) {
        nextMap[code] = pair.meaning.trim();
      }
    }
    updateRowDraft(valueLabelModal.columnName, (prev) => ({
      ...prev,
      value_labels: nextMap,
    }));
    setValueLabelModal(null);
  };

  if (!effectiveScope.projectId || !effectiveScope.datasetId) {
    return (
      <div className="flex-1 bg-surface flex items-center justify-center p-8 text-center">
        <div>
          <BookOpen className="w-10 h-10 text-muted mx-auto mb-3" />
          <h3 className="text-base font-semibold text-foreground mb-1">
            未选中数据集
          </h3>
          <p className="text-xs text-muted">
            请从左侧课题栏选择任意数据集或表格文件查看临床变量字典。
          </p>
        </div>
      </div>
    );
  }

  if (loading && !codebookData && availableFiles.length === 0) {
    return (
      <div className="flex-1 bg-background flex items-center justify-center">
        <div className="flex flex-col items-center gap-3">
          <Loader2 className="w-8 h-8 text-primary animate-spin" />
          <span className="text-sm text-muted">正在计算临床变量字典与缺失分布画像...</span>
        </div>
      </div>
    );
  }

  return (
    <div className="h-full flex flex-col bg-background overflow-hidden">
      {/* Hidden file input for JSON/CSV import */}
      <input
        ref={fileInputRef}
        type="file"
        accept=".json,.csv,application/json,text/csv"
        className="hidden"
        onChange={handleImportFileSelected}
      />

      {/* Top Summary & Action Toolbar */}
      <div className="flex-shrink-0 bg-surface border-b border-border px-4 py-3 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <div className="flex items-center gap-2">
              <BookOpen size={18} className="text-primary" />
              <span className="text-sm font-semibold text-foreground">
                {codebookData?.dataset_name || datasetHeaderName || '临床变量字典'}
              </span>
            </div>

            {availableFiles.length > 1 ? (
              <select
                value={selectedFileId ?? codebookData?.file_id ?? availableFiles[0]?.id ?? ''}
                onChange={(e) => handleFileSelectChange(e.target.value)}
                aria-label="选择数据表文件"
                className="text-xs px-2.5 py-1 rounded border border-border bg-background text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
              >
                {availableFiles.map((f) => (
                  <option key={f.id} value={f.id}>
                    {f.original_name} ({f.row_count ?? '?'} rows)
                  </option>
                ))}
              </select>
            ) : codebookData ? (
              <span className="inline-flex items-center gap-1 text-xs text-muted px-2 py-0.5 bg-gray-100 rounded font-mono">
                <FileSpreadsheet size={12} className="text-green-600" />
                {codebookData.filename}
              </span>
            ) : null}

            {codebookData && (
              <>
                <span className="text-xs text-muted">
                  {codebookData.row_count.toLocaleString()} 例 &times; {codebookData.column_count} 列
                </span>
                <span className="inline-flex items-center gap-1 text-xs px-2 py-0.5 rounded bg-blue-50 text-blue-700 border border-blue-100">
                  <KeyRound size={11} />
                  主键列: {codebookData.patient_id_column || '未指定'}
                </span>
                <span className="inline-flex items-center gap-1 text-xs px-2 py-0.5 rounded bg-emerald-50 text-emerald-700 border border-emerald-100">
                  <ShieldCheck size={11} />
                  RAW 0o444 只读保护
                </span>
              </>
            )}
          </div>

          {/* Import / Export / Save Controls */}
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => { handleExitCompare(); setTable1Mode(false); setSurvivalMode(false); setDefineXmlMode(false); setBaselineMode(mode => !mode); }}
              disabled={isScopeStaleOrLoading || dirtyUpdates.length > 0}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium rounded border ${baselineMode ? 'bg-primary text-white border-primary' : 'border-border bg-background text-foreground'}`}
            >
              分组基线预览
            </button>
            <button type="button" onClick={() => { handleExitCompare(); setBaselineMode(false); setSurvivalMode(false); setDefineXmlMode(false); setTable1Mode(mode => !mode); }}
              disabled={isScopeStaleOrLoading || dirtyUpdates.length > 0}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium rounded border ${table1Mode ? 'bg-primary text-white border-primary' : 'border-border bg-background text-foreground'}`}>
              Table 1
            </button>
            <button type="button" onClick={() => { handleExitCompare(); setBaselineMode(false); setTable1Mode(false); setDefineXmlMode(false); setSurvivalMode(mode => !mode); }}
              disabled={isScopeStaleOrLoading || dirtyUpdates.length > 0}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium rounded border ${survivalMode ? 'bg-primary text-white border-primary' : 'border-border bg-background text-foreground'}`}>
              Survival
            </button>
            <button
              type="button"
              onClick={() => { handleExitCompare(); setBaselineMode(false); setTable1Mode(false); setSurvivalMode(false); setDefineXmlMode(mode => !mode); }}
              disabled={isScopeStaleOrLoading || dirtyUpdates.length > 0}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium rounded border ${defineXmlMode ? 'bg-primary text-white border-primary' : 'border-border bg-background text-foreground hover:bg-gray-50'}`}
            >
              Define-XML
            </button>
            <button
              type="button"
              onClick={() => {
                setBaselineMode(false);
                setTable1Mode(false);
                setSurvivalMode(false);
                setDefineXmlMode(false);
                if (compareMode) {
                  handleExitCompare();
                } else {
                  setCompareMode(true);
                }
              }}
              disabled={isScopeStaleOrLoading}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium rounded border transition-colors ${compareMode ? 'bg-primary text-white border-primary' : 'border-border bg-background text-foreground hover:bg-gray-50'}`}
            >
              <ArrowRightLeft size={13} />
              Compare
            </button>

            {!compareMode && (
              <>
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              disabled={saving || isScopeStaleOrLoading}
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium rounded border border-border bg-background text-foreground hover:bg-gray-50 disabled:opacity-50 transition-colors"
            >
              <Upload size={13} />
              导入字典 (.json/.csv)
            </button>

            <button
              type="button"
              onClick={() => void handleExport('json')}
              disabled={exporting || saving || isScopeStaleOrLoading}
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium rounded border border-border bg-background text-foreground hover:bg-gray-50 disabled:opacity-50 transition-colors"
            >
              <Download size={13} />
              导出 JSON
            </button>

            <button
              type="button"
              onClick={() => void handleExport('csv')}
              disabled={exporting || saving || isScopeStaleOrLoading}
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium rounded border border-border bg-background text-foreground hover:bg-gray-50 disabled:opacity-50 transition-colors"
            >
              <Download size={13} />
              导出 CSV
            </button>

            <button
              type="button"
              onClick={() => void handleSaveChanges()}
              disabled={saving || isScopeStaleOrLoading || dirtyUpdates.length === 0}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded transition-colors ${
                dirtyUpdates.length > 0
                  ? 'bg-primary text-white hover:bg-primary/90 shadow-xs'
                  : 'bg-gray-100 text-gray-400 cursor-not-allowed'
              }`}
            >
              {saving ? (
                <Loader2 size={13} className="animate-spin" />
              ) : (
                <Save size={13} />
              )}
              保存修改{dirtyUpdates.length > 0 ? ` (${dirtyUpdates.length})` : ''}
            </button>
              </>
            )}
          </div>
        </div>

        {/* Search & Filter Row */}
        <div className="flex items-center justify-between gap-3">
          <div className="relative flex-1 max-w-md">
            <Search
              size={14}
              className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted"
            />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="实时搜索列名 / 中文标签 / 临床角色 / 字段类型..."
              className="w-full pl-8 pr-7 py-1.5 text-xs rounded border border-border bg-background text-foreground placeholder:text-muted focus:outline-none focus:ring-1 focus:ring-primary"
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => setSearchQuery('')}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-muted hover:text-foreground"
                title="清空搜索"
              >
                <X size={13} />
              </button>
            )}
          </div>

          {codebookData && (
            <div className="text-xs text-muted">
              显示 {filteredVariables.length} / {codebookData.variables.length} 列
              {dirtyUpdates.length > 0 && (
                <span className="ml-2 text-amber-600 font-medium">
                  · {dirtyUpdates.length} 列待保存
                </span>
              )}
            </div>
          )}
        </div>

        {/* Feedback Banners */}
        {errorBanner && (
          <div className="flex items-start justify-between gap-2 px-3 py-2 rounded bg-red-50 border border-red-200 text-xs text-red-700">
            <div className="flex items-start gap-2">
              <AlertCircle size={14} className="mt-0.5 flex-shrink-0 text-red-600" />
              <span>{errorBanner}</span>
            </div>
            <button
              type="button"
              onClick={() => setErrorBanner(null)}
              className="text-red-500 hover:text-red-700"
            >
              <X size={13} />
            </button>
          </div>
        )}

        {successBanner && !errorBanner && (
          <div className="flex items-center justify-between gap-2 px-3 py-1.5 rounded bg-emerald-50 border border-emerald-200 text-xs text-emerald-700">
            <div className="flex items-center gap-1.5">
              <Check size={14} className="text-emerald-600" />
              <span>{successBanner}</span>
            </div>
            <button
              type="button"
              onClick={() => setSuccessBanner(null)}
              className="text-emerald-500 hover:text-emerald-700"
            >
              <X size={13} />
            </button>
          </div>
        )}
      </div>

      {compareMode && (
          <div className="flex items-center gap-3 p-3 bg-gray-50 border-b border-gray-200">
            <span className="text-xs font-medium text-gray-700">Compare Base:</span>
            <select
              value={compareTargetDatasetId}
              onChange={e => {
                const newDs = e.target.value;
                setCompareTargetDatasetId(newDs);
                setCompareTargetFileId('');
                setCompareAvailableFiles([]);
                if (newDs) {
                  void handleRunCompare(newDs, undefined);
                } else {
                  invalidateCompareRequest();
                }
              }}
              className="text-xs border-gray-300 rounded px-2 py-1 max-w-[200px]"
            >
              <option value="">-- Select Dataset --</option>
              {state.datasets.filter((d: DatasetSummary) => d.id !== effectiveScope.datasetId).map((d: DatasetSummary) => (
                <option key={d.id} value={d.id}>{d.name}</option>
              ))}
            </select>

            {compareAvailableFiles.length > 0 && (
              <select
                value={compareTargetFileId}
                onChange={e => {
                  const newFile = e.target.value;
                  setCompareTargetFileId(newFile);
                  if (newFile && compareTargetDatasetId) {
                    void handleRunCompare(compareTargetDatasetId, newFile);
                  } else {
                    invalidateCompareRequest();
                  }
                }}
                className="text-xs border-gray-300 rounded px-2 py-1 max-w-[200px]"
              >
                {compareAvailableFiles.map(f => (
                  <option key={f.id} value={f.id}>{f.file_name}</option>
                ))}
              </select>
            )}

            {compareLoading && <span className="text-xs text-muted ml-2">Loading...</span>}

            {diffs && !compareLoading && (
              <>
                <div className="w-px h-4 bg-gray-300 mx-2" />
                <span className="text-xs text-gray-600">Filter:</span>
                <select
                  value={diffFilter}
                  onChange={e => setDiffFilter(e.target.value as DiffStatus | 'all')}
                  className="text-xs border-gray-300 rounded px-2 py-1"
                >
                  <option value="all">All ({diffs.length})</option>
                  <option value="added">Added ({diffs.filter(d => d.status === 'added').length})</option>
                  <option value="removed">Removed ({diffs.filter(d => d.status === 'removed').length})</option>
                  <option value="modified">Modified ({diffs.filter(d => d.status === 'modified').length})</option>
                  <option value="identical">Identical ({diffs.filter(d => d.status === 'identical').length})</option>
                </select>
                <button
                  onClick={handleExitCompare}
                  className="px-2 py-1 text-xs text-gray-500 hover:text-gray-700 ml-auto"
                >
                  Close Compare
                </button>
              </>
            )}
          </div>
        )}
{/* Variables Table */}
      <div className="flex-1 overflow-auto">
        {survivalMode && codebookData ? (
          <SurvivalPanel
            key={`${effectiveScope.projectId}:${effectiveScope.datasetId}:${codebookData.file_id}:${codebookEpoch}`}
            projectId={effectiveScope.projectId}
            datasetId={effectiveScope.datasetId}
            fileId={codebookData.file_id}
            variables={codebookData.variables}
            onReportCreated={() => setActiveTab('reports')}
          />
        ) : table1Mode && codebookData ? (
          <Table1Panel
            key={`${effectiveScope.projectId}:${effectiveScope.datasetId}:${codebookData.file_id}:${codebookEpoch}`}
            projectId={effectiveScope.projectId}
            datasetId={effectiveScope.datasetId}
            fileId={codebookData.file_id}
            variables={codebookData.variables}
            onReportCreated={() => setActiveTab('reports')}
          />
        ) : defineXmlMode && codebookData ? (
          <DefineXmlPanel
            key={`${effectiveScope.projectId}:${effectiveScope.datasetId}:${codebookData.file_id}`}
            projectId={effectiveScope.projectId}
            datasetId={effectiveScope.datasetId}
            fileId={codebookData.file_id}
            datasetName={codebookData.dataset_name}
            onCodebookApplied={(applied) => {
              lastCanonicalLoadedKeyRef.current = '';
              void loadCodebook(
                `已从 Define-XML (${applied.spec_version}) 回填 ${applied.applied_count} 列至变量字典`
              );
              if (effectiveScope.projectId) {
                void loadDatasets(effectiveScope.projectId);
              }
            }}
          />
        ) : baselineMode && codebookData ? (
          <BaselinePreviewPanel
            key={`${effectiveScope.projectId}:${effectiveScope.datasetId}:${codebookData.file_id}`}
            projectId={effectiveScope.projectId}
            datasetId={effectiveScope.datasetId}
            fileId={codebookData.file_id}
            variables={codebookData.variables}
          />
        ) : compareMode ? (
          compareLoading ? (
            <div className="h-full flex items-center justify-center p-8 text-center text-xs text-muted">
              正在加载比较数据...
            </div>
          ) : !diffs ? (
            <div className="h-full flex items-center justify-center p-8 text-center text-xs text-muted">
              请选择基准数据集进行比较
            </div>
          ) : diffs.length === 0 ? (
            <div className="h-full flex items-center justify-center p-8 text-center text-xs text-muted">
              没有差异数据
            </div>
          ) : (
            <table className="w-full text-left border-collapse text-sm">
              <thead className="bg-surface sticky top-0 z-10 shadow-sm shadow-border/50">
                <tr>
                  <th className="px-3 py-2 font-medium text-muted w-[80px]">Status</th>
                  <th className="px-3 py-2 font-medium text-muted w-[160px]">Column Name</th>
                  <th className="px-3 py-2 font-medium text-muted">Base (Selected) &rarr; Current</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/50">
                {diffs.filter(d => diffFilter === 'all' || d.status === diffFilter).map(diff => (
                  <tr key={diff.columnName} className="hover:bg-gray-50/50">
                    <td className="px-3 py-2 align-top">
                      {diff.status === 'added' && <span className="text-emerald-600 font-medium text-xs">Added</span>}
                      {diff.status === 'removed' && <span className="text-red-600 font-medium text-xs">Removed</span>}
                      {diff.status === 'modified' && <span className="text-amber-600 font-medium text-xs">Modified</span>}
                      {diff.status === 'identical' && <span className="text-gray-400 font-medium text-xs">Identical</span>}
                    </td>
                    <td className="px-3 py-2 align-top font-mono text-xs">{diff.columnName}</td>
                    <td className="px-3 py-2 align-top text-xs space-y-1">
                      {diff.status === 'modified' ? (
                        diff.changes.map(c => (
                          <div key={c} className="flex flex-col mb-1 border-l-2 border-amber-200 pl-2">
                            <span className="font-semibold text-gray-700">{c}</span>
                            <span className="line-through text-red-500">
                              {c === 'value_labels' ? JSON.stringify(diff.baseProfile?.value_labels) :
                               c === 'missing_codes' ? JSON.stringify(diff.baseProfile?.missing_codes) :
                               comparedFieldText(diff.baseProfile, c)}
                            </span>
                            <span className="text-emerald-600">
                              {c === 'value_labels' ? JSON.stringify(diff.currentProfile?.value_labels) :
                               c === 'missing_codes' ? JSON.stringify(diff.currentProfile?.missing_codes) :
                               comparedFieldText(diff.currentProfile, c)}
                            </span>
                          </div>
                        ))
                      ) : diff.status === 'added' ? (
                        <div className="text-emerald-700">Present in Current Dataset</div>
                      ) : diff.status === 'removed' ? (
                        <div className="text-red-700">Present in Base Dataset only</div>
                      ) : (
                        <div className="text-gray-500">Matched perfectly</div>
                      )}
                    </td>
                  </tr>
                ))}
                {diffs.filter(d => diffFilter === 'all' || d.status === diffFilter).length === 0 && (
                  <tr>
                    <td colSpan={3} className="text-center p-8 text-muted">No items match this filter.</td>
                  </tr>
                )}
              </tbody>
            </table>
          )
        ) : isScopeStaleOrLoading ? (
          <div className="h-full flex items-center justify-center p-8 text-center">
            {loading ? (
              <div className="flex flex-col items-center gap-2.5">
                <Loader2 className="w-6 h-6 text-primary animate-spin" />
                <span className="text-xs text-muted">
                  正在切换并计算数据表变量字典与缺失分布画像...
                </span>
              </div>
            ) : (
              <span className="text-xs text-muted">暂无可展示的表格变量字典数据</span>
            )}
          </div>
        ) : filteredVariables.length === 0 ? (
          <div className="h-full flex items-center justify-center p-8 text-center text-xs text-muted">
            未匹配到符合「{searchQuery}」的变量列
          </div>
        ) : (
          <table className="w-full text-xs border-collapse">
            <thead className="sticky top-0 z-10 bg-gray-100 border-b border-border text-gray-700">
              <tr>
                <th className="px-3 py-2 text-left font-semibold w-44">变量名 (Column)</th>
                <th className="px-3 py-2 text-left font-semibold w-52">
                  中文标签与单位 (Label / Unit)
                </th>
                <th className="px-3 py-2 text-left font-semibold w-44">
                  有效类型与角色 (Type / Role)
                </th>
                <th className="px-3 py-2 text-left font-semibold w-56">
                  取值码表与缺失码 (Codebook / Q1)
                </th>
                <th className="px-3 py-2 text-left font-semibold w-44">
                  完整性 / 缺失率
                </th>
                <th className="px-3 py-2 text-left font-semibold min-w-[220px]">
                  客观分布画像 (Distribution)
                </th>
                <th className="px-2.5 py-2 text-right font-semibold w-20">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100">
              {filteredVariables.map((profile: DatasetVariableProfile) => {
                const draft = drafts[profile.column_name];
                if (!draft) return null;
                const rowDirty = isDraftRowDirty(profile, draft, isDatasetJSON);
                const isOverridden =
                  draft.effective_data_type !== profile.inferred_data_type;
                const isPk = draft.clinical_role === 'primary_key';
                const completeness = formatCompletenessSummary(profile);
                const missingPct = Math.min(
                  100,
                  Math.max(0, profile.missing_rate * 100)
                );
                const labelPairs = Object.entries(draft.value_labels);

                return (
                  <tr
                    key={profile.column_name}
                    className={`align-top transition-colors ${
                      rowDirty ? 'bg-amber-50/40' : 'hover:bg-blue-50/30'
                    }`}
                  >
                    {/* 1. Column Name & Badges */}
                    <td className="px-3 py-2.5">
                      <div className="flex items-center gap-1.5 flex-wrap">
                        <span className="text-[10px] text-gray-400 font-mono">
                          #{profile.column_order + 1}
                        </span>
                        <span className="font-mono font-semibold text-foreground">
                          {profile.column_name}
                        </span>
                      </div>

                      <div className="mt-1 flex items-center gap-1 flex-wrap">
                        {isPk && (
                          <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded text-[10px] font-medium bg-indigo-50 text-indigo-700 border border-indigo-200">
                            <KeyRound size={10} />
                            primary_key
                          </span>
                        )}

                        {isOverridden && (
                          <span
                            className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium bg-amber-100 text-amber-800 border border-amber-200"
                            title={`初始自动推断类型: ${profile.inferred_data_type}`}
                          >
                            已纠偏
                            <button
                              type="button"
                              onClick={() =>
                                void handleResetColumn(profile.column_name, true)
                              }
                              disabled={saving || isScopeStaleOrLoading}
                              className="hover:text-amber-950 underline ml-0.5"
                              title={`一键恢复为初始推断类型 (${profile.inferred_data_type})`}
                            >
                              恢复
                            </button>
                          </span>
                        )}
                      </div>

                      <div className="mt-1 text-[10px] text-muted">
                        初始推断: <span className="font-mono">{profile.inferred_data_type}</span>
                      </div>
                    </td>

                    {/* 2. Chinese Label, Unit & Description */}
                    <td className="px-3 py-2.5 space-y-1.5">
                      <LabelEditor
                        type={LabelEditor === 'input' ? 'text' : undefined}
                        rows={LabelEditor === 'textarea' ? 3 : undefined}
                        value={draft.label}
                        onChange={(e) =>
                          updateRowDraft(profile.column_name, (prev) => ({
                            ...prev,
                            label: e.target.value,
                          }))
                        }
                        placeholder="中文标签 (如: 总生存删失标志)"
                        aria-label={`${profile.column_name} 中文标签`}
                        className="w-full px-2 py-1 text-xs rounded border border-border bg-background text-foreground placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-primary"
                      />
                      <div className="flex items-center gap-1.5">
                        <input
                          type="text"
                          value={draft.unit}
                          onChange={(e) =>
                            updateRowDraft(profile.column_name, (prev) => ({
                              ...prev,
                              unit: e.target.value,
                            }))
                          }
                          placeholder="单位 (岁/月)"
                          aria-label={`${profile.column_name} 单位`}
                          className="w-24 px-2 py-1 text-xs rounded border border-border bg-background text-foreground placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-primary"
                        />
                        <input
                          type="text"
                          value={draft.description}
                          onChange={(e) =>
                            updateRowDraft(profile.column_name, (prev) => ({
                              ...prev,
                              description: e.target.value,
                            }))
                          }
                          placeholder="说明/派生口径 (选填)"
                          aria-label={`${profile.column_name} 说明`}
                          className="flex-1 min-w-0 px-2 py-1 text-xs rounded border border-border bg-background text-foreground placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-primary"
                        />
                      </div>
                    </td>

                    {/* 3. Effective Data Type & Clinical Role */}
                    <td className="px-3 py-2.5 space-y-1.5">
                      <select
                        value={draft.effective_data_type}
                        onChange={(e) =>
                          updateRowDraft(profile.column_name, (prev) => ({
                            ...prev,
                            effective_data_type: e.target.value as VariableDataType,
                          }))
                        }
                        aria-label={`${profile.column_name} 有效类型`}
                        className="w-full px-2 py-1 text-xs rounded border border-border bg-background text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
                      >
                        {VARIABLE_DATA_TYPE_OPTIONS.map((opt) => (
                          <option key={opt.value} value={opt.value}>
                            {opt.label}
                          </option>
                        ))}
                      </select>

                      <select
                        value={draft.clinical_role}
                        onChange={(e) =>
                          updateRowDraft(profile.column_name, (prev) => ({
                            ...prev,
                            clinical_role: e.target.value as ClinicalRole,
                          }))
                        }
                        aria-label={`${profile.column_name} 临床角色`}
                        className="w-full px-2 py-1 text-xs rounded border border-border bg-background text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
                      >
                        {CLINICAL_ROLE_OPTIONS.map((opt) => (
                          <option key={opt.value} value={opt.value}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                    </td>

                    {/* 4. Value Labels & Custom Missing Codes (Q1) */}
                    <td className="px-3 py-2.5 space-y-2">
                      {/* Value Labels */}
                      <div>
                        <div className="flex items-center justify-between gap-1 mb-1">
                          <span className="text-[10px] font-medium text-gray-500">
                            取值码表:
                          </span>
                          <button
                            type="button"
                            onClick={() => openValueLabelsEditor(profile.column_name)}
                            className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] rounded border border-border bg-background hover:bg-gray-50 text-primary"
                          >
                            <Tags size={10} />
                            {labelPairs.length > 0 ? '编辑码表' : '配置码表'}
                          </button>
                        </div>
                        {labelPairs.length > 0 ? (
                          <div className="flex flex-wrap gap-1">
                            {labelPairs.slice(0, 4).map(([code, meaning]) => (
                              <span
                                key={code}
                                className="px-1.5 py-0.5 rounded bg-blue-50 text-blue-800 border border-blue-100 text-[10px] font-mono"
                              >
                                {code}={meaning}
                              </span>
                            ))}
                            {labelPairs.length > 4 && (
                              <span className="text-[10px] text-muted">
                                +{labelPairs.length - 4}
                              </span>
                            )}
                          </div>
                        ) : (
                          <span className="text-[10px] text-gray-400">未声明码表</span>
                        )}
                      </div>

                      {/* Custom Missing Sentinel Codes (Q1) */}
                      <div>
                        <span className="block text-[10px] font-medium text-gray-500 mb-1">
                          自定义缺失码 (Q1):
                        </span>
                        <div className="flex flex-wrap items-center gap-1 mb-1">
                          {draft.missing_codes.map((code) => (
                            <span
                              key={code}
                              className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-rose-50 text-rose-700 border border-rose-200 text-[10px] font-mono"
                            >
                              {code}
                              <button
                                type="button"
                                onClick={() =>
                                  handleRemoveMissingCode(profile.column_name, code)
                                }
                                className="hover:text-rose-950"
                                title={`移除缺失码 ${code}`}
                              >
                                <X size={10} />
                              </button>
                            </span>
                          ))}
                        </div>
                        <div className="flex items-center gap-1">
                          <input
                            type="text"
                            value={missingCodeInputs[profile.column_name] ?? ''}
                            onChange={(e) =>
                              setMissingCodeInputs((prev) => ({
                                ...prev,
                                [profile.column_name]: e.target.value,
                              }))
                            }
                            onKeyDown={(e) => {
                              if (e.key === 'Enter') {
                                e.preventDefault();
                                handleAddMissingCode(profile.column_name);
                              }
                            }}
                            placeholder="如 UNK, 999"
                            className="w-24 px-1.5 py-0.5 text-[11px] rounded border border-border bg-background text-foreground placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-primary"
                          />
                          <button
                            type="button"
                            onClick={() => handleAddMissingCode(profile.column_name)}
                            className="p-1 rounded border border-border bg-background hover:bg-gray-50 text-muted hover:text-foreground"
                            title="添加自定义缺失码"
                          >
                            <Plus size={11} />
                          </button>
                        </div>
                      </div>
                    </td>

                    {/* 5. Completeness / Missingness Bar */}
                    <td className="px-3 py-2.5">
                      <div
                        title={
                          completeness.sentinelDetail ||
                          `非空 ${profile.non_null_count} / 总计 ${profile.total_count}`
                        }
                      >
                        <div className="flex items-center justify-between text-[11px] mb-1">
                          <span className="text-gray-600">缺失:</span>
                          <span
                            className={`font-mono font-medium ${
                              profile.missing_count > 0
                                ? 'text-amber-700'
                                : 'text-emerald-700'
                            }`}
                          >
                            {completeness.headline}
                          </span>
                        </div>
                        <div className="w-full h-2 bg-emerald-100 rounded-full overflow-hidden">
                          <div
                            className="h-full bg-amber-500 transition-all"
                            style={{ width: `${missingPct}%` }}
                          />
                        </div>
                        <div className="mt-1 text-[10px] text-muted">
                          有效非空: {profile.non_null_count} 例
                        </div>
                        {completeness.sentinelDetail && (
                          <div className="mt-0.5 text-[10px] text-rose-700">
                            {completeness.sentinelDetail}
                          </div>
                        )}
                        {profile.unparseable_count > 0 && (
                          <div
                            className="mt-1 inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-amber-50 border border-amber-200 text-[10px] text-amber-800"
                            title="非空且非缺失码单元格中存在无法解析为有限数值的文本，已安全跳过未计入分位数"
                          >
                            <AlertTriangle size={10} />
                            非数值文本: {profile.unparseable_count} 例
                          </div>
                        )}
                      </div>
                    </td>

                    {/* 6. Distribution Summary */}
                    <td className="px-3 py-2.5">
                      {profile.effective_data_type === 'numeric' ? (
                        profile.quantiles ? (
                          <div className="space-y-1">
                            <div className="grid grid-cols-5 gap-1 text-center">
                              {(
                                [
                                  ['Min', profile.quantiles.min],
                                  ['P25', profile.quantiles.p25],
                                  ['Med', profile.quantiles.median],
                                  ['P75', profile.quantiles.p75],
                                  ['Max', profile.quantiles.max],
                                ] as const
                              ).map(([qLabel, qVal]) => (
                                <div
                                  key={qLabel}
                                  className="px-1.5 py-1 rounded bg-gray-50 border border-gray-200"
                                >
                                  <div className="text-[9px] text-muted">{qLabel}</div>
                                  <div className="font-mono font-medium text-[11px] text-foreground">
                                    {formatQuantileValue(qVal)}
                                  </div>
                                </div>
                              ))}
                            </div>
                            <div className="text-[10px] text-muted">
                              Unique: {profile.unique_count}
                              {profile.unit ? ` · 单位: ${profile.unit}` : ''}
                            </div>
                          </div>
                        ) : (
                          <span className="text-[11px] text-muted italic">
                            无有效可解析数值 (Unique: {profile.unique_count})
                          </span>
                        )
                      ) : profile.effective_data_type === 'categorical' ||
                        profile.effective_data_type === 'ordinal' ? (
                        profile.frequencies && profile.frequencies.length > 0 ? (
                          <div className="space-y-1">
                            {profile.frequencies.slice(0, 6).map((freq) => {
                              const pct = Math.min(
                                100,
                                Math.max(0, freq.rate * 100)
                              );
                              const displayLabel = freq.label
                                ? `${freq.value}: ${freq.label}`
                                : freq.value;
                              return (
                                <div key={freq.value} className="space-y-0.5">
                                  <div className="flex items-center justify-between gap-2 text-[11px]">
                                    <span
                                      className="truncate max-w-[150px] font-medium text-gray-700"
                                      title={displayLabel}
                                    >
                                      {displayLabel}
                                    </span>
                                    <span className="font-mono text-[10px] text-gray-600 whitespace-nowrap">
                                      {freq.count} ({pct.toFixed(1)}%)
                                    </span>
                                  </div>
                                  <div className="w-full h-1.5 bg-gray-100 rounded-full overflow-hidden">
                                    <div
                                      className="h-full bg-primary/80 rounded-full"
                                      style={{ width: `${pct}%` }}
                                    />
                                  </div>
                                </div>
                              );
                            })}
                            {(profile.frequencies.length > 6 ||
                              profile.other_count > 0) && (
                              <div className="text-[10px] text-muted">
                                共 {profile.unique_count} 个有效类别
                                {profile.other_count > 0
                                  ? `（其余合计 ${profile.other_count} 例）`
                                  : ''}
                              </div>
                            )}
                          </div>
                        ) : (
                          <span className="text-[11px] text-muted italic">
                            无非空分类取值
                          </span>
                        )
                      ) : (
                        <div className="space-y-0.5">
                          <span className="inline-block px-2 py-0.5 rounded bg-gray-100 text-gray-700 font-mono text-[11px]">
                            Unique: {profile.unique_count}
                          </span>
                          <div className="text-[10px] text-muted">
                            个体样本值已按 Q2 隐藏
                          </div>
                        </div>
                      )}
                    </td>

                    {/* 7. Per-row Save / Reset Actions */}
                    <td className="px-2.5 py-2.5 text-right">
                      <div className="inline-flex items-center gap-1">
                        {rowDirty && (
                          <button
                            type="button"
                            onClick={() =>
                              void handleSaveChanges(profile.column_name)
                            }
                            disabled={saving || isScopeStaleOrLoading}
                            className="p-1.5 rounded bg-primary text-white hover:bg-primary/90 disabled:opacity-50"
                            title={`保存 ${profile.column_name} 的修改`}
                          >
                            <Check size={12} />
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() =>
                            void handleResetColumn(profile.column_name, false)
                          }
                          disabled={saving || isScopeStaleOrLoading}
                          className="p-1.5 rounded border border-border text-muted hover:text-foreground hover:bg-gray-50 disabled:opacity-50"
                          title={`将 ${profile.column_name} 完全重置为初始推断状态`}
                        >
                          <RotateCcw size={12} />
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      {/* Truthful Clinical Governance Footnote */}
      <div className="flex-shrink-0 bg-gray-50 border-t border-border px-4 py-2 text-[11px] text-muted flex items-center gap-2">
        <ShieldCheck size={14} className="text-emerald-600 flex-shrink-0" />
        <span>{codebookData?.governance_notice || CLINICAL_GOVERNANCE_FOOTNOTE}</span>
      </div>

      {/* Value Labels Modal Editor */}
      {valueLabelModal && (
        <div className="fixed inset-0 z-50 bg-black/40 flex items-center justify-center p-4">
          <div className="bg-background border border-border rounded-lg shadow-xl w-full max-w-md overflow-hidden">
            <div className="px-4 py-3 border-b border-border flex items-center justify-between">
              <div>
                <h4 className="text-sm font-semibold text-foreground">
                  编辑取值码表 (Value Labels)
                </h4>
                <p className="text-xs text-muted font-mono">
                  列: {valueLabelModal.columnName}
                </p>
              </div>
              <button
                type="button"
                onClick={() => setValueLabelModal(null)}
                className="text-muted hover:text-foreground"
              >
                <X size={16} />
              </button>
            </div>

            <div className="p-4 space-y-2 max-h-80 overflow-y-auto">
              {valueLabelModal.entries.map((entry, idx) => (
                <div key={idx} className="flex items-center gap-2">
                  <input
                    type="text"
                    value={entry.code}
                    onChange={(e) => {
                      const val = e.target.value;
                      setValueLabelModal((prev) =>
                        prev
                          ? {
                              ...prev,
                              entries: prev.entries.map((it, i) =>
                                i === idx ? { ...it, code: val } : it
                              ),
                            }
                          : null
                      );
                    }}
                    placeholder="编码 (如: 0)"
                    className="w-28 px-2.5 py-1.5 text-xs font-mono rounded border border-border bg-background text-foreground"
                  />
                  <span className="text-xs text-muted">&rarr;</span>
                  <input
                    type="text"
                    value={entry.meaning}
                    onChange={(e) => {
                      const val = e.target.value;
                      setValueLabelModal((prev) =>
                        prev
                          ? {
                              ...prev,
                              entries: prev.entries.map((it, i) =>
                                i === idx ? { ...it, meaning: val } : it
                              ),
                            }
                          : null
                      );
                    }}
                    placeholder="临床含义 (如: 死亡事件)"
                    className="flex-1 px-2.5 py-1.5 text-xs rounded border border-border bg-background text-foreground"
                  />
                  <button
                    type="button"
                    onClick={() =>
                      setValueLabelModal((prev) =>
                        prev
                          ? {
                              ...prev,
                              entries: prev.entries.filter((_, i) => i !== idx),
                            }
                          : null
                      )
                    }
                    className="p-1 text-muted hover:text-red-600"
                    title="删除此项"
                  >
                    <X size={14} />
                  </button>
                </div>
              ))}

              <button
                type="button"
                onClick={() =>
                  setValueLabelModal((prev) =>
                    prev
                      ? {
                          ...prev,
                          entries: [...prev.entries, { code: '', meaning: '' }],
                        }
                      : null
                  )
                }
                className="inline-flex items-center gap-1 text-xs text-primary hover:underline pt-1"
              >
                <Plus size={13} />
                添加编码映射
              </button>
            </div>

            <div className="px-4 py-3 bg-surface border-t border-border flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => setValueLabelModal(null)}
                className="px-3 py-1.5 text-xs rounded border border-border text-muted hover:text-foreground"
              >
                取消
              </button>
              <button
                type="button"
                onClick={commitValueLabelsModal}
                className="px-3 py-1.5 text-xs font-medium rounded bg-primary text-white hover:bg-primary/90"
              >
                应用码表（记得点击保存修改）
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
