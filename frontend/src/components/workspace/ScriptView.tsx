import { useApp } from '../../contexts/AppContext';
import { api } from '../../services/api';
import type { Dataset, Script } from '../../types';
import { formatScriptRevisionBadge } from '../../utils/scriptRevisions';
import { ScriptHistoryDrawer } from './ScriptHistoryDrawer';
import {
  Database,
  ExternalLink,
  FileCode,
  GitFork,
  History,
  Loader2,
  Play,
  Save,
  RotateCcw,
  Tag,
  Terminal,
  Copy,
  Check,
} from 'lucide-react';
import { useState, useRef, useEffect, useCallback, useMemo } from 'react';

// Token types for syntax highlighting
type TokenType = 'keyword' | 'builtin' | 'string' | 'comment' | 'number' | 'function' | 'decorator' | 'self' | 'default';

interface Token {
  type: TokenType;
  value: string;
}

// Tokenize Python code for syntax highlighting
function tokenizePython(code: string): Token[][] {
  const keywords = new Set([
    'def', 'class', 'if', 'elif', 'else', 'for', 'while', 'try', 'except',
    'finally', 'with', 'as', 'import', 'from', 'return', 'yield', 'raise',
    'pass', 'break', 'continue', 'and', 'or', 'not', 'in', 'is', 'lambda',
    'None', 'True', 'False', 'async', 'await', 'global', 'nonlocal',
  ]);

  const builtins = new Set([
    'print', 'len', 'range', 'str', 'int', 'float', 'list', 'dict', 'set',
    'tuple', 'bool', 'type', 'isinstance', 'sum', 'min', 'max', 'abs',
    'round', 'sorted', 'enumerate', 'zip', 'map', 'filter', 'open',
  ]);

  const lines = code.split('\n');
  const tokenizedLines: Token[][] = [];

  for (const line of lines) {
    const tokens: Token[] = [];
    let i = 0;

    while (i < line.length) {
      // Comments
      if (line[i] === '#') {
        tokens.push({ type: 'comment', value: line.slice(i) });
        break;
      }

      // Decorator
      if (line[i] === '@' && (i === 0 || /\s/.test(line[i - 1]))) {
        let end = i + 1;
        while (end < line.length && /\w/.test(line[end])) end++;
        tokens.push({ type: 'decorator', value: line.slice(i, end) });
        i = end;
        continue;
      }

      // Strings (triple-quoted)
      if (line.slice(i, i + 3) === '"""' || line.slice(i, i + 3) === "'''") {
        const quote = line.slice(i, i + 3);
        let end = i + 3;
        while (end < line.length && line.slice(end, end + 3) !== quote) end++;
        end = Math.min(end + 3, line.length);
        tokens.push({ type: 'string', value: line.slice(i, end) });
        i = end;
        continue;
      }

      // Strings (single/double quoted)
      if (line[i] === '"' || line[i] === "'") {
        const quote = line[i];
        let end = i + 1;
        while (end < line.length && line[end] !== quote) {
          if (line[end] === '\\') end++;
          end++;
        }
        end = Math.min(end + 1, line.length);
        tokens.push({ type: 'string', value: line.slice(i, end) });
        i = end;
        continue;
      }

      // Numbers
      if (/\d/.test(line[i])) {
        let end = i;
        while (end < line.length && /[\d.]/.test(line[end])) end++;
        tokens.push({ type: 'number', value: line.slice(i, end) });
        i = end;
        continue;
      }

      // Words (identifiers, keywords, builtins)
      if (/[a-zA-Z_]/.test(line[i])) {
        let end = i;
        while (end < line.length && /\w/.test(line[end])) end++;
        const word = line.slice(i, end);

        if (keywords.has(word)) {
          tokens.push({ type: 'keyword', value: word });
        } else if (builtins.has(word) && line[end] === '(') {
          tokens.push({ type: 'builtin', value: word });
        } else if (word === 'self') {
          tokens.push({ type: 'self', value: word });
        } else if (tokens.length > 0 && tokens[tokens.length - 1].value === 'def') {
          tokens.push({ type: 'function', value: word });
        } else {
          tokens.push({ type: 'default', value: word });
        }
        i = end;
        continue;
      }

      // Default: single character
      tokens.push({ type: 'default', value: line[i] });
      i++;
    }

    tokenizedLines.push(tokens);
  }

  return tokenizedLines;
}

// Get CSS class for token type
function getTokenClass(type: TokenType): string {
  switch (type) {
    case 'keyword': return 'text-purple-600 font-semibold';
    case 'builtin': return 'text-blue-600';
    case 'string': return 'text-green-600';
    case 'comment': return 'text-gray-400 italic';
    case 'number': return 'text-orange-500';
    case 'function': return 'text-amber-600 font-medium';
    case 'decorator': return 'text-yellow-600';
    case 'self': return 'text-red-500';
    default: return 'text-gray-800';
  }
}

function buildDefaultDerivedName(sourceName: string, scriptName: string): string {
  const prefix = sourceName.startsWith('SYN_') ? sourceName : `SYN_${sourceName}`;
  const suffix = Math.floor(1000 + (Date.now() % 9000));
  return `${prefix}_${scriptName}_${suffix}`;
}

export function ScriptView() {
  const {
    state,
    dispatch,
    projectEpochCoordinator,
    updateScript,
    refreshDatasets,
    viewFile,
    viewDatasetMetadata,
  } = useApp();
  const { scripts, selectedScriptId } = state;

  const selectedScript = scripts.find((s) => s.id === selectedScriptId);

  const candidateDatasets = useMemo(() => {
    if (!state.currentProjectId) {
      return [];
    }
    return state.datasets.filter((d) => d.project_id === state.currentProjectId);
  }, [state.datasets, state.currentProjectId]);

  const [code, setCode] = useState(selectedScript?.code || '');
  const [hasChanges, setHasChanges] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [isRunning, setIsRunning] = useState(false);
  const [copied, setCopied] = useState(false);
  const [showOutput, setShowOutput] = useState(false);
  const [output, setOutput] = useState<string | null>(null);
  const [outputIsError, setOutputIsError] = useState(false);
  const [selectedSourceId, setSelectedSourceId] = useState<string>('');
  const [outputName, setOutputName] = useState<string>('');
  const [outputNameDirty, setOutputNameDirty] = useState(false);
  const [lastDerivedDataset, setLastDerivedDataset] = useState<Dataset | null>(null);
  const [historyDrawerOpen, setHistoryDrawerOpen] = useState(false);
  const [revisionRefreshToken, setRevisionRefreshToken] = useState(0);
  const saveOpGenRef = useRef(0);
  const runOpGenRef = useRef(0);
  const activeScriptScopeRef = useRef<{ projectId: string | null; scriptId: string | null }>({
    projectId: state.currentProjectId,
    scriptId: selectedScript?.id ?? null,
  });
  activeScriptScopeRef.current = {
    projectId: state.currentProjectId,
    scriptId: selectedScript?.id ?? null,
  };

  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const codeDisplayRef = useRef<HTMLDivElement>(null);

  const effectiveSourceDataset = useMemo(() => {
    if (selectedSourceId) {
      const explicit = candidateDatasets.find((d) => d.id === selectedSourceId);
      if (explicit) return explicit;
    }
    const preferredSynAdsl = candidateDatasets.find((d) => d.name === 'SYN_ADSL_v2');
    if (preferredSynAdsl) return preferredSynAdsl;
    if (state.selectedDatasetId) {
      const activeDs = candidateDatasets.find((d) => d.id === state.selectedDatasetId);
      if (activeDs) return activeDs;
    }
    return candidateDatasets[0] ?? null;
  }, [candidateDatasets, selectedSourceId, state.selectedDatasetId]);

  // Update code and default output name when selected script or source dataset changes
  useEffect(() => {
    saveOpGenRef.current += 1;
    runOpGenRef.current += 1;
    setIsSaving(false);
    setIsRunning(false);
    if (selectedScript) {
      setCode(selectedScript.code);
      setHasChanges(false);
      setOutputNameDirty(false);
      if (effectiveSourceDataset) {
        setOutputName(buildDefaultDerivedName(effectiveSourceDataset.name, selectedScript.name));
      }
    }
  }, [selectedScript?.id, state.currentProjectId]);

  useEffect(() => {
    if (selectedScript && effectiveSourceDataset && !outputNameDirty) {
      setOutputName(buildDefaultDerivedName(effectiveSourceDataset.name, selectedScript.name));
    }
  }, [effectiveSourceDataset?.id, selectedScript?.id, outputNameDirty]);

  // Sync scroll between textarea and code display
  const handleScroll = useCallback(() => {
    if (textareaRef.current && codeDisplayRef.current) {
      codeDisplayRef.current.scrollTop = textareaRef.current.scrollTop;
      codeDisplayRef.current.scrollLeft = textareaRef.current.scrollLeft;
    }
  }, []);

  const handleCodeChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const newCode = e.target.value;
    setCode(newCode);
    setHasChanges(newCode !== selectedScript?.code);
  };

  const handleSave = async () => {
    if (!selectedScript || !hasChanges) return;
    const targetScriptId = selectedScript.id;
    const targetProjectId = state.currentProjectId;
    const capturedSaveGen = ++saveOpGenRef.current;

    setIsSaving(true);
    try {
      await updateScript(targetScriptId, { code });
      if (
        saveOpGenRef.current === capturedSaveGen &&
        activeScriptScopeRef.current.scriptId === targetScriptId &&
        activeScriptScopeRef.current.projectId === targetProjectId
      ) {
        setHasChanges(false);
        setRevisionRefreshToken((prev) => prev + 1);
      }
    } catch (error) {
      if (saveOpGenRef.current === capturedSaveGen) {
        console.error('Failed to save script:', error);
      }
    } finally {
      if (saveOpGenRef.current === capturedSaveGen) {
        setIsSaving(false);
      }
    }
  };

  const handleRollbackSuccess = useCallback(
    (updatedScript: Script) => {
      if (
        activeScriptScopeRef.current.scriptId !== updatedScript.id ||
        activeScriptScopeRef.current.projectId !== updatedScript.project_id
      ) {
        return;
      }
      dispatch({
        type: 'SET_SCRIPTS',
        payload: state.scripts.map((s) => (s.id === updatedScript.id ? updatedScript : s)),
      });
      setCode(updatedScript.code);
      setHasChanges(false);
    },
    [dispatch, state.scripts]
  );

  const handleReset = () => {
    if (selectedScript) {
      setCode(selectedScript.code);
      setHasChanges(false);
    }
  };

  const handleCopy = async () => {
    await navigator.clipboard.writeText(code);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const handleSourceChange = (e: React.ChangeEvent<HTMLSelectElement>) => {
    const nextId = e.target.value;
    setSelectedSourceId(nextId);
    const nextDs = candidateDatasets.find((d) => d.id === nextId);
    if (nextDs && selectedScript) {
      setOutputName(buildDefaultDerivedName(nextDs.name, selectedScript.name));
      setOutputNameDirty(false);
    }
  };

  const handleRun = async () => {
    if (!selectedScript) return;

    const targetScriptId = selectedScript.id;
    const targetProjectId = state.currentProjectId;
    const capturedEpoch = projectEpochCoordinator.currentEpoch;

    setShowOutput(true);
    setLastDerivedDataset(null);

    if (!effectiveSourceDataset) {
      setOutputIsError(true);
      setOutput('Cannot run script: no source dataset is available in the current workspace.');
      return;
    }

    const targetOutputName =
      outputName.trim() || buildDefaultDerivedName(effectiveSourceDataset.name, selectedScript.name);

    const capturedRunGen = ++runOpGenRef.current;
    const isActiveRun = () =>
      runOpGenRef.current === capturedRunGen &&
      activeScriptScopeRef.current.scriptId === targetScriptId &&
      activeScriptScopeRef.current.projectId === targetProjectId &&
      projectEpochCoordinator.currentEpoch === capturedEpoch;
    setIsRunning(true);
    setOutputIsError(false);
    dispatch({ type: 'SET_ANALYSIS_STATUS', payload: 'running' });

    try {
      const stepsLog: string[] = [];
      if (hasChanges) {
        stepsLog.push(`Saving updated code for ${selectedScript.name}.py...`);
        setOutput(stepsLog.join('\n'));
        await updateScript(targetScriptId, { code });
        if (!isActiveRun()) return;
        setHasChanges(false);
      }

      stepsLog.push(
        `Executing ${selectedScript.name}.py in isolated Python subprocess against "${effectiveSourceDataset.name}"...`
      );
      setOutput(stepsLog.join('\n'));

      if (!targetProjectId) {
        throw new Error('Please select an active project workspace before executing scripts');
      }

      const derived = await api.deriveDataset(
        effectiveSourceDataset.id,
        {
          script_id: targetScriptId,
          output_name: targetOutputName,
        },
        targetProjectId
      );
      if (!isActiveRun()) return;

      const hydratedDerived =
        derived.files && derived.files.length > 0
          ? derived
          : await api.getDataset(derived.id, targetProjectId);
      if (!isActiveRun()) return;

      await refreshDatasets();
      if (!isActiveRun()) return;
      setRevisionRefreshToken((prev) => prev + 1);
      setLastDerivedDataset(hydratedDerived);
      setOutputName(buildDefaultDerivedName(effectiveSourceDataset.name, selectedScript.name));
      setOutputNameDirty(false);
      dispatch({ type: 'SET_ANALYSIS_STATUS', payload: 'complete' });

      stepsLog.push('');
      stepsLog.push(`Created derived dataset "${hydratedDerived.name}"`);
      stepsLog.push(`  Dataset ID : ${hydratedDerived.id}`);
      stepsLog.push(`  Source     : ${effectiveSourceDataset.name} (${effectiveSourceDataset.type})`);
      stepsLog.push(
        `  Dimensions : ${hydratedDerived.row_count ?? 0} rows × ${hydratedDerived.column_count ?? 0} columns`
      );
      if (hydratedDerived.files && hydratedDerived.files.length > 0) {
        stepsLog.push(
          `  Output CSV : ${hydratedDerived.files[0].original_name} (${hydratedDerived.files[0].parse_status})`
        );
      }
      setOutput(stepsLog.join('\n'));
    } catch (error) {
      if (!isActiveRun()) return;
      const errMsg = error instanceof Error ? error.message : 'Script execution failed';
      setOutputIsError(true);
      setOutput(`Execution failed:\n${errMsg}`);
      dispatch({ type: 'SET_ANALYSIS_STATUS', payload: 'error' });
    } finally {
      if (isActiveRun()) {
        setIsRunning(false);
      }
    }
  };

  const handleOpenDerivedDataset = async () => {
    if (!lastDerivedDataset) return;
    const primaryFile = lastDerivedDataset.files?.[0];
    if (primaryFile) {
      await viewFile(
        lastDerivedDataset.id,
        primaryFile.id,
        primaryFile.original_name,
        primaryFile.file_type
      );
    } else {
      await viewDatasetMetadata(lastDerivedDataset.id);
    }
  };

  const handleViewLineageGraph = async () => {
    if (!lastDerivedDataset) return;
    await viewDatasetMetadata(lastDerivedDataset.id);
  };

  // Handle keyboard shortcuts
  const handleKeyDown = (e: React.KeyboardEvent) => {
    // Cmd/Ctrl + S to save
    if ((e.metaKey || e.ctrlKey) && e.key === 's') {
      e.preventDefault();
      void handleSave();
    }

    // Handle Tab for indentation
    if (e.key === 'Tab') {
      e.preventDefault();
      const textarea = textareaRef.current;
      if (textarea) {
        const start = textarea.selectionStart;
        const end = textarea.selectionEnd;
        const newCode = code.substring(0, start) + '    ' + code.substring(end);
        setCode(newCode);
        setHasChanges(newCode !== selectedScript?.code);

        // Move cursor after the inserted spaces
        setTimeout(() => {
          textarea.selectionStart = textarea.selectionEnd = start + 4;
        }, 0);
      }
    }
  };

  // Get keywords array
  const keywords = selectedScript?.keywords ?? [];

  // Empty state when no script is selected
  if (!selectedScriptId || !selectedScript) {
    return (
      <div className="h-full flex flex-col items-center justify-center bg-surface text-center p-8">
        <div className="w-16 h-16 rounded-full bg-gray-100 flex items-center justify-center mb-4">
          <FileCode className="w-8 h-8 text-muted" />
        </div>
        <h3 className="text-lg font-semibold text-primary mb-2">No Script Selected</h3>
        <p className="text-muted text-sm max-w-md">
          Select a script from the sidebar to view, edit, and run its transformation logic.
        </p>
      </div>
    );
  }

  const tokenizedLines = tokenizePython(code);

  return (
    <div className="h-full flex flex-col bg-background overflow-hidden">
      {/* Script header */}
      <div className="flex-shrink-0 bg-surface border-b border-border px-4 py-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="flex items-center gap-2">
              <FileCode size={18} className="text-green-500" />
              <span className="text-sm font-medium text-foreground">
                {selectedScript.name}.py
              </span>
              {hasChanges && (
                <span className="w-2 h-2 rounded-full bg-orange-500" title="Unsaved changes" />
              )}
            </div>
            <span className="text-xs text-muted px-2 py-0.5 bg-gray-100 rounded">
              {selectedScript.language || 'Python'}
            </span>
            <span
              data-testid="script-current-revision-badge"
              className="text-xs font-mono text-primary px-2 py-0.5 bg-primary/10 rounded"
              title="Current immutable script revision and UTF-8 SHA-256 prefix"
            >
              {formatScriptRevisionBadge(
                selectedScript.current_revision_number ?? selectedScript.version,
                selectedScript.code_sha256
              )}
            </span>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              data-testid="script-version-history-btn"
              onClick={() => setHistoryDrawerOpen((prev) => !prev)}
              className={`flex items-center gap-1.5 px-2.5 py-1.5 text-xs rounded transition-colors ${
                historyDrawerOpen
                  ? 'bg-primary/15 text-primary font-medium'
                  : 'text-muted hover:text-foreground hover:bg-gray-100'
              }`}
              title="Inspect immutable revision history, line-level diff, and append-only rollback"
            >
              <History size={14} />
              <span>Version History</span>
            </button>
            <button
              onClick={handleCopy}
              className="flex items-center gap-1.5 px-2.5 py-1.5 text-xs text-muted hover:text-foreground hover:bg-gray-100 rounded transition-colors"
              title="Copy code"
            >
              {copied ? <Check size={14} className="text-green-500" /> : <Copy size={14} />}
              {copied ? 'Copied' : 'Copy'}
            </button>
            <button
              onClick={handleReset}
              disabled={!hasChanges || isRunning}
              className="flex items-center gap-1.5 px-2.5 py-1.5 text-xs text-muted hover:text-foreground hover:bg-gray-100 rounded transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              title="Reset changes"
            >
              <RotateCcw size={14} />
              Reset
            </button>
            <button
              data-testid="script-save-btn"
              onClick={handleSave}
              disabled={!hasChanges || isSaving || isRunning}
              className="flex items-center gap-1.5 px-2.5 py-1.5 text-xs bg-primary text-white rounded hover:bg-primary/90 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              title="Save (Cmd+S)"
            >
              <Save size={14} />
              {isSaving ? 'Saving...' : 'Save'}
            </button>
            <button
              onClick={handleRun}
              disabled={isRunning || candidateDatasets.length === 0}
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs bg-green-600 text-white rounded hover:bg-green-700 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              title="Execute transformation in isolated subprocess and persist derived dataset"
            >
              {isRunning ? <Loader2 size={14} className="animate-spin" /> : <Play size={14} />}
              {isRunning ? 'Running...' : 'Run'}
            </button>
          </div>
        </div>

        {/* Script description */}
        <p className="mt-2 text-xs text-muted">{selectedScript.description}</p>

        {/* Keywords */}
        {keywords.length > 0 && (
          <div className="mt-2 flex items-center gap-2">
            <Tag size={12} className="text-muted" />
            <div className="flex flex-wrap gap-1">
              {keywords.map((kw, i) => (
                <span key={i} className="px-1.5 py-0.5 text-xs bg-primary/10 text-primary rounded">
                  {kw}
                </span>
              ))}
            </div>
          </div>
        )}

        {/* Interactive Run Configuration Toolbar */}
        <div className="mt-3 pt-2.5 border-t border-border/70 flex flex-wrap items-center gap-2.5 text-xs">
          <div className="flex items-center gap-1.5 text-muted font-medium">
            <Database size={13} className="text-blue-500" />
            <span>Source Dataset:</span>
          </div>
          <select
            aria-label="Source Dataset"
            value={effectiveSourceDataset?.id || ''}
            onChange={handleSourceChange}
            disabled={isRunning || candidateDatasets.length === 0}
            className="h-7 px-2 rounded border border-border bg-background text-foreground text-xs focus:outline-none focus:border-primary"
          >
            {candidateDatasets.length === 0 ? (
              <option value="">No datasets available</option>
            ) : (
              candidateDatasets.map((ds) => (
                <option key={ds.id} value={ds.id}>
                  {ds.name} ({ds.type}{ds.row_count != null ? `, N=${ds.row_count}` : ''})
                </option>
              ))
            )}
          </select>

          <span className="text-muted font-medium ml-1">Derived Output:</span>
          <input
            aria-label="Derived Output Dataset Name"
            type="text"
            value={outputName}
            onChange={(e) => {
              setOutputName(e.target.value);
              setOutputNameDirty(true);
            }}
            disabled={isRunning}
            placeholder="SYN_derived_output"
            className="h-7 px-2.5 min-w-[220px] flex-1 max-w-xs rounded border border-border bg-background text-foreground font-mono text-xs focus:outline-none focus:border-primary"
          />
          {hasChanges && (
            <span className="text-[11px] text-amber-600">
              Unsaved edits will be auto-saved on Run
            </span>
          )}
        </div>
      </div>

      {/* Code editor + optional ScriptHistoryDrawer */}
      <div className="flex-1 overflow-hidden flex">
        <div className="flex-1 overflow-hidden flex flex-col">
          <div className="flex-1 relative overflow-auto bg-gray-50">
          {/* Line numbers */}
          <div className="absolute left-0 top-0 bottom-0 w-12 bg-gray-100 border-r border-gray-200 select-none z-10 overflow-hidden">
            <div className="py-4 text-right pr-3">
              {tokenizedLines.map((_, i) => (
                <div
                  key={i}
                  className="text-xs text-gray-400 h-5 leading-5 font-mono"
                >
                  {i + 1}
                </div>
              ))}
            </div>
          </div>

          {/* Code editor container */}
          <div className="ml-12 relative min-h-full">
            {/* Syntax highlighted display layer */}
            <div
              ref={codeDisplayRef}
              className="absolute inset-0 py-4 px-4 font-mono text-sm leading-5 whitespace-pre overflow-hidden pointer-events-none"
              aria-hidden="true"
            >
              {tokenizedLines.map((lineTokens, lineIdx) => (
                <div key={lineIdx} className="h-5">
                  {lineTokens.length === 0 ? (
                    <span>&nbsp;</span>
                  ) : (
                    lineTokens.map((token, tokenIdx) => (
                      <span key={tokenIdx} className={getTokenClass(token.type)}>
                        {token.value}
                      </span>
                    ))
                  )}
                </div>
              ))}
            </div>

            {/* Editable textarea layer */}
            <textarea
              ref={textareaRef}
              value={code}
              onChange={handleCodeChange}
              onScroll={handleScroll}
              onKeyDown={handleKeyDown}
              className="absolute inset-0 w-full h-full py-4 px-4 font-mono text-sm leading-5 bg-transparent text-transparent caret-gray-800 resize-none outline-none"
              spellCheck={false}
              autoCapitalize="off"
              autoComplete="off"
              autoCorrect="off"
              style={{
                minHeight: `${Math.max(tokenizedLines.length * 20 + 32, 300)}px`,
              }}
            />
          </div>
        </div>

        {/* Output panel */}
        {showOutput && (
          <div className="flex-shrink-0 h-48 border-t border-border bg-surface">
            <div className="flex items-center justify-between px-4 py-2 bg-gray-100 border-b border-border">
              <div className="flex items-center gap-2 text-sm text-foreground">
                <Terminal size={14} />
                <span>Execution Output</span>
              </div>
              <div className="flex items-center gap-2">
                {lastDerivedDataset && (
                  <>
                    <button
                      onClick={handleOpenDerivedDataset}
                      className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium bg-primary text-white rounded hover:bg-primary/90 transition-colors"
                      title="Open derived CSV data preview in Content tab"
                    >
                      <ExternalLink size={12} />
                      <span>Open Derived Dataset</span>
                    </button>
                    <button
                      onClick={handleViewLineageGraph}
                      className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium bg-purple-600 text-white rounded hover:bg-purple-700 transition-colors"
                      title="Switch to Metadata tab and inspect the live SVG lineage graph"
                    >
                      <GitFork size={12} />
                      <span>View Lineage Graph</span>
                    </button>
                  </>
                )}
                <button
                  onClick={() => setShowOutput(false)}
                  className="text-muted hover:text-foreground text-xs px-2 py-1 hover:bg-gray-200 rounded"
                >
                  ✕
                </button>
              </div>
            </div>
            <pre
              className={`p-4 text-xs font-mono overflow-auto h-[calc(100%-36px)] ${
                outputIsError ? 'text-red-600' : 'text-foreground'
              }`}
            >
              {output}
            </pre>
          </div>
        )}
        </div>

        <ScriptHistoryDrawer
          isOpen={historyDrawerOpen}
          onClose={() => setHistoryDrawerOpen(false)}
          script={selectedScript}
          projectId={state.currentProjectId}
          coordinator={projectEpochCoordinator}
          refreshToken={revisionRefreshToken}
          onRollbackSuccess={handleRollbackSuccess}
        />
      </div>

      {/* Status bar */}
      <div className="flex-shrink-0 h-6 bg-gray-100 border-t border-border flex items-center justify-between px-4 text-xs text-muted">
        <div className="flex items-center gap-4">
          <span>Ln {tokenizedLines.length}, Col 1</span>
          <span>Spaces: 4</span>
          <span>UTF-8</span>
        </div>
        <div className="flex items-center gap-4">
          <span>Python (Subprocess Isolated)</span>
          <span>v{selectedScript.current_revision_number ?? selectedScript.version}</span>
          <span>Used {selectedScript.usage_count} times</span>
        </div>
      </div>
    </div>
  );
}
