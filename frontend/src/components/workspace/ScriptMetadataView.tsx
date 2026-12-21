import { useApp } from '../../contexts/AppContext';
import {
  FileCode,
  Braces,
  ArrowRightLeft,
  Lightbulb,
  Code2,
  BookOpen,
  ScanSearch,
  Pencil,
  X,
  Tag,
  RefreshCw,
  Database,
} from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import type { Script, ScriptCreate } from '../../types';
import { fetchScriptContractInspection } from '../../services/scriptContractApi';
import {
  canApplyInspectedContract,
  formatDownstreamAlignmentBadge,
  formatShortSha256,
  formatSyntaxDiagnostic,
  ScriptContractInspectionGuard,
  type ScriptContractInspection,
} from '../../utils/scriptRevisions';
import { isAbortError } from '../../utils/workspaceState';

interface ScriptMetadataViewProps {
  script?: Script;
}

export function ScriptMetadataView({ script: propScript }: ScriptMetadataViewProps) {
  const { state, updateScript, viewDatasetMetadata } = useApp();
  const { scripts, selectedScriptId, currentProjectId } = state;

  const selectedScript = propScript || scripts.find((s) => s.id === selectedScriptId);

  const [activeTab, setActiveTab] = useState<'params' | 'returns' | 'examples' | 'usecases'>('params');
  const [isEditing, setIsEditing] = useState(false);
  const [editedUseCases, setEditedUseCases] = useState<string[]>(selectedScript?.use_cases || []);
  const [newUseCase, setNewUseCase] = useState('');

  const [inspectedRevision, setInspectedRevision] = useState<number | null>(null);
  const [inspection, setInspection] = useState<ScriptContractInspection | null>(null);
  const [inspectionLoading, setInspectionLoading] = useState(false);
  const [inspectionError, setInspectionError] = useState<string | null>(null);
  const [applyBusy, setApplyBusy] = useState(false);
  const [applyError, setApplyError] = useState<string | null>(null);
  const [includeDescription, setIncludeDescription] = useState(false);
  const [reloadNonce, setReloadNonce] = useState(0);

  const guardRef = useRef(new ScriptContractInspectionGuard());

  const scriptSyncKey = selectedScript
    ? `${selectedScript.id}:${JSON.stringify(selectedScript.use_cases ?? [])}`
    : '';
  const [prevScriptSyncKey, setPrevScriptSyncKey] = useState(scriptSyncKey);
  if (prevScriptSyncKey !== scriptSyncKey) {
    setPrevScriptSyncKey(scriptSyncKey);
    setEditedUseCases(selectedScript?.use_cases || []);
  }

  const handleUpdate = async (data: Partial<ScriptCreate>) => {
    if (!selectedScript) return;
    await updateScript(selectedScript.id, data);
  };

  useEffect(() => {
    const projectId = currentProjectId;
    const scriptId = selectedScript?.id ?? selectedScriptId;
    const guard = guardRef.current;
    const revisionNumber = inspectedRevision;

    if (!projectId || !scriptId) {
      guard.setScope(projectId, scriptId, revisionNumber);
      setInspection(null);
      setInspectionError(null);
      setInspectionLoading(false);
      return;
    }

    const ticket = guard.begin(projectId, scriptId, revisionNumber);
    setInspectionLoading(true);
    setInspectionError(null);

    void fetchScriptContractInspection(scriptId, projectId, {
      revisionNumber,
      signal: ticket.signal,
    })
      .then((payload) => {
        if (!ticket.isCurrent()) {
          return;
        }
        setInspection(payload);
        setInspectionLoading(false);
        if (revisionNumber === null) {
          setInspectedRevision(payload.current_revision_number);
        }
      })
      .catch((error: unknown) => {
        if (!ticket.isCurrent() || isAbortError(error)) {
          return;
        }
        setInspection(null);
        setInspectionError(error instanceof Error ? error.message : '契约检查失败');
        setInspectionLoading(false);
      })
      .finally(() => {
        ticket.release();
      });

    return () => {
      if (ticket.isCurrent()) {
        guard.abortInFlight();
      }
    };
  }, [currentProjectId, selectedScript?.id, selectedScriptId, inspectedRevision, reloadNonce]);

  useEffect(() => {
    setInspectedRevision(null);
    setInspection(null);
    setInspectionError(null);
    setApplyError(null);
    setIncludeDescription(!(selectedScript?.description || '').trim());
  }, [selectedScript?.id, currentProjectId, selectedScript?.description]);

  const handleApplyContract = async () => {
    if (!selectedScript || !inspection || !canApplyInspectedContract(inspection, selectedScript)) {
      return;
    }
    setApplyBusy(true);
    setApplyError(null);
    try {
      const payload: Partial<ScriptCreate> & {
        expected_revision_number: number;
        expected_code_sha256: string;
      } = {
        parameters_schema: inspection.proposed_parameters_schema ?? undefined,
        returns_schema: inspection.proposed_returns_schema ?? undefined,
        expected_revision_number: inspection.inspected_revision_number,
        expected_code_sha256: inspection.inspected_code_sha256,
      };
      const currentDescription = (selectedScript.description || '').trim();
      if (
        inspection.proposed_description &&
        (includeDescription || !currentDescription)
      ) {
        payload.description = inspection.proposed_description;
      }
      await handleUpdate(payload);
    } catch (error) {
      setApplyError(error instanceof Error ? error.message : '写入脚本契约失败');
      setReloadNonce((value) => value + 1);
    } finally {
      setApplyBusy(false);
    }
  };

  const handleAddUseCase = async () => {
    if (!newUseCase.trim()) return;
    const updated = [...editedUseCases, newUseCase.trim()];
    setEditedUseCases(updated);
    setNewUseCase('');
    try {
      await handleUpdate({ use_cases: updated });
    } catch (error) {
      console.error('Failed to add use case:', error);
    }
  };

  const handleRemoveUseCase = async (index: number) => {
    const updated = editedUseCases.filter((_, i) => i !== index);
    setEditedUseCases(updated);
    try {
      await handleUpdate({ use_cases: updated });
    } catch (error) {
      console.error('Failed to remove use case:', error);
    }
  };

  if (!selectedScriptId || !selectedScript) {
    return (
      <div className="h-full flex flex-col items-center justify-center bg-surface text-center p-8">
        <div className="w-16 h-16 rounded-full bg-gray-100 flex items-center justify-center mb-4">
          <FileCode className="w-8 h-8 text-muted" />
        </div>
        <h3 className="text-lg font-semibold text-primary mb-2">No Script Selected</h3>
        <p className="text-muted text-sm max-w-md">
          Select a script from the sidebar to view its metadata and API documentation.
        </p>
      </div>
    );
  }

  const keywords = selectedScript.keywords ?? [];
  const applyEnabled =
    canApplyInspectedContract(inspection, selectedScript) && !applyBusy && !inspectionLoading;
  const syntaxDiagnostic = formatSyntaxDiagnostic(inspection?.syntax_error);
  const currentRevisionNumber =
    inspection?.current_revision_number ?? selectedScript.current_revision_number ?? 1;

  return (
    <div className="h-full flex flex-col bg-background overflow-hidden">
      <div className="flex-shrink-0 bg-surface border-b border-border px-6 py-4">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-lg bg-green-100 flex items-center justify-center">
              <FileCode size={20} className="text-green-600" />
            </div>
            <div>
              <h2 className="text-lg font-semibold text-foreground">
                {selectedScript.display_name}
              </h2>
              <span className="text-sm text-muted">{selectedScript.name}.py</span>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={() => setReloadNonce((value) => value + 1)}
              disabled={inspectionLoading || !currentProjectId}
              className="flex items-center gap-1.5 px-3 py-1.5 text-sm bg-purple-100 text-purple-700 rounded-lg hover:bg-purple-200 transition-colors disabled:opacity-50"
            >
              {inspectionLoading ? (
                <>
                  <div className="w-4 h-4 border-2 border-purple-300 border-t-purple-600 rounded-full animate-spin" />
                  解析中...
                </>
              ) : (
                <>
                  <ScanSearch size={14} />
                  静态契约解析 (AST 零执行)
                </>
              )}
            </button>
            <button
              onClick={() => setIsEditing(!isEditing)}
              className={`flex items-center gap-1.5 px-3 py-1.5 text-sm rounded-lg transition-colors ${
                isEditing
                  ? 'bg-primary text-white'
                  : 'bg-gray-100 text-gray-700 hover:bg-gray-200'
              }`}
            >
              <Pencil size={14} />
              {isEditing ? 'Done' : 'Edit'}
            </button>
          </div>
        </div>

        <p className="mt-3 text-sm text-muted">{selectedScript.description}</p>

        {keywords.length > 0 && (
          <div className="mt-3 flex items-center gap-2">
            <Tag size={14} className="text-muted" />
            <div className="flex flex-wrap gap-1.5">
              {keywords.map((kw, i) => (
                <span key={i} className="px-2 py-0.5 text-xs bg-primary/10 text-primary rounded-full">
                  {kw}
                </span>
              ))}
            </div>
          </div>
        )}

        <div className="mt-3 flex items-center gap-4 text-xs text-muted">
          <span>Version {selectedScript.version}</span>
          <span>Used {selectedScript.usage_count} times</span>
          <span>Language: {selectedScript.language || 'Python'}</span>
        </div>
      </div>

      <div className="flex-1 overflow-auto">
        <div className="px-6 py-4 bg-white border-b border-border space-y-4">
          <div className="flex items-center justify-between gap-3 flex-wrap">
            <div className="flex items-center gap-2">
              <ScanSearch size={16} className="text-purple-600" />
              <span className="font-medium text-foreground">只读静态 AST 契约预览面板</span>
            </div>
            <div className="flex items-center gap-2">
              <label className="text-xs text-muted" htmlFor="c23-revision-select">
                检查修订
              </label>
              <select
                id="c23-revision-select"
                className="text-sm border border-gray-200 rounded-lg px-2 py-1"
                value={inspectedRevision ?? ''}
                onChange={(event) => {
                  const next = Number(event.target.value);
                  setInspectedRevision(Number.isFinite(next) && next >= 1 ? next : null);
                }}
              >
                {(inspection?.available_revisions ?? []).map((rev) => (
                  <option key={rev.revision_number} value={rev.revision_number}>
                    r{rev.revision_number}
                    {rev.revision_number === currentRevisionNumber ? ' (current)' : ''}
                  </option>
                ))}
              </select>
              <button
                type="button"
                onClick={() => setReloadNonce((value) => value + 1)}
                className="p-1.5 text-muted hover:text-foreground"
                aria-label="重新检查契约"
              >
                <RefreshCw size={14} />
              </button>
            </div>
          </div>

          {inspectionLoading && (
            <div className="text-sm text-muted" data-testid="c23-inspection-loading">
              正在加载只读静态契约...
            </div>
          )}

          {inspectionError && (
            <div className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
              <p>{inspectionError}</p>
              <button
                type="button"
                className="mt-2 px-3 py-1 text-xs bg-white border border-red-200 rounded"
                onClick={() => setReloadNonce((value) => value + 1)}
              >
                重试
              </button>
            </div>
          )}

          {inspection && inspection.parse_status === 'syntax_error' && inspection.syntax_error && (
            <div
              className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800"
              data-testid="c23-syntax-error"
            >
              <p className="font-medium">语法错误（未改写已保存契约）</p>
              <p>
                {syntaxDiagnostic}: {inspection.syntax_error.message}
              </p>
              {inspection.syntax_error.text && (
                <pre className="mt-2 text-xs bg-white/70 rounded p-2 overflow-auto">
                  {inspection.syntax_error.text}
                </pre>
              )}
            </div>
          )}

          {inspection && inspection.parse_status !== 'syntax_error' && (
            <div className="space-y-3" data-testid="c23-ast-preview">
              <div className="text-sm text-muted">
                检查修订 r{inspection.inspected_revision_number} · sha256:
                {formatShortSha256(inspection.inspected_code_sha256)}
              </div>
              {inspection.entry_function_signature ? (
                <code className="block text-sm bg-gray-50 border rounded-lg px-3 py-2">
                  {inspection.entry_function_signature}
                </code>
              ) : (
                <p className="text-sm text-muted">未找到顶层入口函数</p>
              )}
              {inspection.summary && <p className="text-sm text-gray-700">{inspection.summary}</p>}
              {inspection.parameters.length > 0 && (
                <div className="overflow-auto border rounded-lg">
                  <table className="min-w-full text-sm">
                    <thead className="bg-gray-50 text-left text-xs text-muted">
                      <tr>
                        <th className="px-3 py-2">参数名</th>
                        <th className="px-3 py-2">类型注解</th>
                        <th className="px-3 py-2">必填/可选</th>
                        <th className="px-3 py-2">默认值</th>
                        <th className="px-3 py-2">Docstring 说明</th>
                      </tr>
                    </thead>
                    <tbody>
                      {inspection.parameters.map((param) => (
                        <tr key={param.name} className="border-t">
                          <td className="px-3 py-2 font-mono">{param.display_name}</td>
                          <td className="px-3 py-2 font-mono">{param.type_annotation}</td>
                          <td className="px-3 py-2">{param.required ? '必填' : '可选'}</td>
                          <td className="px-3 py-2 font-mono">{param.default_repr ?? '—'}</td>
                          <td className="px-3 py-2">{param.description || '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {inspection.returns && (
                <p className="text-sm">
                  返回: <code>{inspection.returns.return_annotation}</code>
                  {inspection.returns.description ? ` — ${inspection.returns.description}` : ''}
                </p>
              )}
            </div>
          )}

          <div className="flex items-center gap-3 flex-wrap">
            <label className="flex items-center gap-2 text-xs text-muted">
              <input
                type="checkbox"
                checked={includeDescription}
                onChange={(event) => setIncludeDescription(event.target.checked)}
              />
              同时写入 docstring 摘要到 description
            </label>
            <button
              type="button"
              onClick={() => void handleApplyContract()}
              disabled={!applyEnabled}
              className="px-3 py-1.5 text-sm bg-blue-600 text-white rounded-lg disabled:opacity-50"
            >
              {applyBusy ? '写入中...' : '确认更新至脚本契约'}
            </button>
            {!inspection?.is_current_revision && inspection && (
              <span className="text-xs text-amber-700">
                正在预览历史修订，不能覆盖当前脚本契约
              </span>
            )}
          </div>
          {applyError && <p className="text-sm text-red-600">{applyError}</p>}
        </div>

        <div className="px-6 py-4 bg-surface border-b border-border" data-testid="c23-downstream-panel">
          <div className="flex items-center gap-2 mb-3">
            <Database size={16} className="text-blue-500" />
            <span className="font-medium">下游派生数据集锁定修订影响清单（只读）</span>
          </div>
          {inspectionLoading && (
            <p className="text-sm text-muted">正在加载下游派生影响清单...</p>
          )}
          {inspectionError && (
            <div className="text-sm text-red-700">
              <p>下游清单加载失败</p>
              <button
                type="button"
                className="mt-2 px-3 py-1 text-xs bg-white border rounded"
                onClick={() => setReloadNonce((value) => value + 1)}
              >
                重试
              </button>
            </div>
          )}
          {!inspectionLoading && !inspectionError && inspection && inspection.downstream_total === 0 && (
            <p className="text-sm text-muted">当前课题内暂无绑定该脚本的下游派生数据集</p>
          )}
          {!inspectionLoading && !inspectionError && inspection && inspection.downstream_total > 0 && (
            <>
              <div className="flex flex-wrap gap-3 text-xs mb-3">
                <span>合计 {inspection.downstream_total}</span>
                <span>对齐当前修订 {inspection.downstream_aligned_latest}</span>
                <span>锁定旧修订 {inspection.downstream_locked_older_revision}</span>
                <span>Stale {inspection.downstream_stale}</span>
              </div>
              <div className="space-y-2">
                {inspection.downstream_datasets.map((item) => (
                  <div
                    key={item.dataset_id}
                    className="bg-white border rounded-lg p-3 flex items-center justify-between gap-3"
                  >
                    <div>
                      <div className="font-medium text-sm">{item.dataset_name}</div>
                      <div className="text-xs text-muted">
                        {item.version_name || item.version || '未标注版本'}
                        {item.locked_revision_number
                          ? ` · 锁定 r${item.locked_revision_number}`
                          : ' · 未记录修订锁'}
                        {` · 当前 r${inspection.current_revision_number}`}
                      </div>
                      <div className="text-xs mt-1">
                        {formatDownstreamAlignmentBadge(item, inspection.current_revision_number)}
                      </div>
                    </div>
                    <button
                      type="button"
                      className="px-3 py-1.5 text-xs bg-gray-100 rounded-lg hover:bg-gray-200"
                      onClick={() => void viewDatasetMetadata(item.dataset_id)}
                    >
                      跳转数据集详情
                    </button>
                  </div>
                ))}
              </div>
            </>
          )}
        </div>

        <div className="flex-shrink-0 bg-white border-b border-border px-6 py-3">
          <div className="flex items-center gap-2">
            <BookOpen size={16} className="text-blue-500" />
            <span className="font-medium text-foreground">API Documentation</span>
            <span className="text-xs text-muted">(Tool Metadata for LLM)</span>
          </div>
        </div>

        <div className="flex border-b border-gray-100 px-6 bg-white">
          <button
            onClick={() => setActiveTab('params')}
            className={`flex items-center gap-1.5 px-4 py-3 text-sm font-medium border-b-2 transition-colors ${
              activeTab === 'params'
                ? 'border-blue-500 text-blue-600'
                : 'border-transparent text-muted hover:text-foreground'
            }`}
          >
            <Braces size={14} />
            Parameters
          </button>
          <button
            onClick={() => setActiveTab('returns')}
            className={`flex items-center gap-1.5 px-4 py-3 text-sm font-medium border-b-2 transition-colors ${
              activeTab === 'returns'
                ? 'border-green-500 text-green-600'
                : 'border-transparent text-muted hover:text-foreground'
            }`}
          >
            <ArrowRightLeft size={14} />
            Returns
          </button>
          <button
            onClick={() => setActiveTab('examples')}
            className={`flex items-center gap-1.5 px-4 py-3 text-sm font-medium border-b-2 transition-colors ${
              activeTab === 'examples'
                ? 'border-purple-500 text-purple-600'
                : 'border-transparent text-muted hover:text-foreground'
            }`}
          >
            <Code2 size={14} />
            Examples
          </button>
          <button
            onClick={() => setActiveTab('usecases')}
            className={`flex items-center gap-1.5 px-4 py-3 text-sm font-medium border-b-2 transition-colors ${
              activeTab === 'usecases'
                ? 'border-amber-500 text-amber-600'
                : 'border-transparent text-muted hover:text-foreground'
            }`}
          >
            <Lightbulb size={14} />
            Use Cases
          </button>
        </div>

        <div className="p-6 bg-surface">
          {activeTab === 'params' && (
            <div className="max-w-3xl">
              {selectedScript.parameters_schema ? (
                <div className="space-y-4">
                  {Object.entries(selectedScript.parameters_schema.properties).map(([name, prop]) => {
                    const isRequired = selectedScript.parameters_schema?.required?.includes(name);
                    return (
                      <div key={name} className="bg-white rounded-lg p-4 border border-gray-200 shadow-sm">
                        <div className="flex items-center gap-2 mb-2">
                          <code className="text-base font-semibold text-blue-600">{name}</code>
                          <span className="px-2 py-0.5 text-xs rounded bg-gray-100 text-gray-600 font-mono">
                            {prop.type}
                          </span>
                          {isRequired ? (
                            <span className="px-2 py-0.5 text-xs rounded bg-red-100 text-red-600 font-medium">
                              required
                            </span>
                          ) : (
                            <span className="px-2 py-0.5 text-xs rounded bg-gray-50 text-gray-500">
                              optional
                            </span>
                          )}
                        </div>
                        <p className="text-sm text-gray-600">{prop.description}</p>
                        {prop.default !== undefined && (
                          <div className="mt-2 text-xs text-gray-500">
                            Default:{' '}
                            <code className="bg-gray-50 px-1.5 py-0.5 rounded">
                              {JSON.stringify(prop.default)}
                            </code>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              ) : (
                <div className="text-center py-12 bg-white rounded-lg border border-dashed border-gray-300">
                  <Braces size={32} className="mx-auto text-gray-300 mb-3" />
                  <p className="text-muted mb-2">No parameters schema defined</p>
                  <p className="text-xs text-gray-400">
                    使用上方静态 AST 契约预览并确认写入后，此处将显示已保存参数契约
                  </p>
                </div>
              )}
            </div>
          )}

          {activeTab === 'returns' && (
            <div className="max-w-3xl">
              {selectedScript.returns_schema ? (
                <div className="bg-white rounded-lg p-5 border border-green-200 shadow-sm">
                  <div className="flex items-center gap-2 mb-3">
                    <span className="px-3 py-1 text-sm rounded bg-green-100 text-green-700 font-mono">
                      {selectedScript.returns_schema.type}
                    </span>
                  </div>
                  <p className="text-gray-700">{selectedScript.returns_schema.description}</p>
                </div>
              ) : (
                <div className="text-center py-12 bg-white rounded-lg border border-dashed border-gray-300">
                  <ArrowRightLeft size={32} className="mx-auto text-gray-300 mb-3" />
                  <p className="text-muted mb-2">No returns schema defined</p>
                </div>
              )}
            </div>
          )}

          {activeTab === 'examples' && (
            <div className="max-w-3xl">
              {selectedScript.example_calls && selectedScript.example_calls.length > 0 ? (
                <div className="space-y-4">
                  {selectedScript.example_calls.map((example, i) => (
                    <div key={i} className="bg-gray-900 rounded-lg p-4 text-sm font-mono shadow-sm">
                      {example.description && (
                        <p className="text-gray-400 mb-3 font-sans text-sm"># {example.description}</p>
                      )}
                      <div className="text-green-400 mb-2">
                        <span className="text-gray-500">&gt;&gt;&gt; </span>
                        {example.input}
                      </div>
                      <div className="text-amber-300 pl-6 whitespace-pre-wrap break-all">
                        {example.output}
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="text-center py-12 bg-white rounded-lg border border-dashed border-gray-300">
                  <Code2 size={32} className="mx-auto text-gray-300 mb-3" />
                  <p className="text-muted mb-2">No examples defined</p>
                </div>
              )}
            </div>
          )}

          {activeTab === 'usecases' && (
            <div className="max-w-3xl">
              {editedUseCases.length > 0 ? (
                <ul className="space-y-3">
                  {editedUseCases.map((useCase, i) => (
                    <li
                      key={i}
                      className="flex items-start gap-3 bg-white rounded-lg p-4 border border-gray-200 shadow-sm group"
                    >
                      <Lightbulb size={18} className="text-amber-500 mt-0.5 flex-shrink-0" />
                      <span className="text-gray-700 flex-1">{useCase}</span>
                      {isEditing && (
                        <button
                          onClick={() => handleRemoveUseCase(i)}
                          className="p-1.5 text-gray-400 hover:text-red-500 opacity-0 group-hover:opacity-100 transition-all rounded hover:bg-red-50"
                        >
                          <X size={16} />
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              ) : (
                <div className="text-center py-12 bg-white rounded-lg border border-dashed border-gray-300">
                  <Lightbulb size={32} className="mx-auto text-gray-300 mb-3" />
                  <p className="text-muted mb-2">No use cases defined</p>
                </div>
              )}

              {isEditing && (
                <div className="flex items-center gap-2 mt-4">
                  <input
                    type="text"
                    value={newUseCase}
                    onChange={(e) => setNewUseCase(e.target.value)}
                    onKeyDown={(e) => e.key === 'Enter' && handleAddUseCase()}
                    placeholder="Add a new use case..."
                    className="flex-1 px-4 py-2 text-sm border border-gray-200 rounded-lg outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                  />
                  <button
                    onClick={handleAddUseCase}
                    disabled={!newUseCase.trim()}
                    className="px-4 py-2 text-sm bg-primary text-white rounded-lg hover:bg-primary/90 disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    Add
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
