import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  GitBranch,
  Loader2,
  Network,
  Sparkles,
  ClipboardCheck,
  X,
} from 'lucide-react';
import { useApp } from '../../contexts/AppContext';
import { api, projectsApi } from '../../services/api';
import type {
  DatasetCatalogUpdateRequest,
  ProjectLineageGraph,
} from '../../types';
import { isSyntheticLineageDemoProject } from '../../utils/lineageLayout';
import {
  buildRelationshipUpdatePayload,
  LineageRelationshipOpGuard,
  type LineageRelationshipErrorDiagnostic,
} from '../../utils/lineageWritePath';
import {
  DatasetCatalogUpdateGuard,
  type CatalogUpdateErrorDiagnostic,
} from '../../utils/studyLockCatalog';
import {
  ScopedDatasetRequestGuard,
  type StructuredDiffDiagnostic,
} from '../../utils/versionDiffStale';
import type { ScopedOperationHandle } from '../../utils/workspaceState';
import { isAbortError } from '../../utils/workspaceState';
import { CompareVersionsModal } from '../modals';
import { LineageGraph } from './LineageGraph';
import { ReadinessPanel } from './ReadinessPanel';
import {
  DatasetMetaPanel,
  type RelationshipSubmitInput,
} from './DatasetMetaPanel';

export function MetadataView() {
  const {
    state,
    dispatch,
    viewDatasetMetadata,
    setActiveTab,
    viewScript,
    refreshDatasets,
    projectEpochCoordinator,
    beginScopedOperation,
    lineageDemoLoading,
    lineageDemoError,
    clearLineageDemoError,
    loadSyntheticLineageDemo,
  } = useApp();
  const {
    metadataData,
    metadataLoading,
    selectedDatasetId,
    selectedFilePreview,
    filePreviewData,
    datasets,
    scripts,
    projects,
    currentProjectId,
  } = state;

  const effectiveDatasetId =
    selectedDatasetId ?? selectedFilePreview?.datasetId ?? null;
  const selectedDataset =
    datasets.find((d) => d.id === effectiveDatasetId) ?? null;
  const currentProject =
    projects.find((p) => p.id === currentProjectId) ?? null;

  // Driven exclusively by server-verified `is_verified_synthetic_lineage_demo === true`
  const isSyntheticDemoProject = isSyntheticLineageDemoProject(currentProject);

  const [scopeMode, setScopeMode] = useState<'connected' | 'project'>('connected');
  const [readinessOpen, setReadinessOpen] = useState(false);
  const [projectGraphState, setProjectGraphState] = useState<{
    projectId: string;
    graph: ProjectLineageGraph;
  } | null>(null);
  const [projectGraphLoading, setProjectGraphLoading] = useState(false);
  const [projectGraphError, setProjectGraphError] = useState<string | null>(null);
  const projectGraphReqSeqRef = useRef(0);
  const activeProjectGraphOpRef = useRef<ScopedOperationHandle | null>(null);

  const currentScopeKey = `${currentProjectId ?? ''}::${effectiveDatasetId ?? ''}`;
  const [compareOpenScopeKey, setCompareOpenScopeKey] = useState<string | null>(null);
  const [reDeriveLoadingScopeKey, setReDeriveLoadingScopeKey] = useState<string | null>(null);
  const [reDeriveErrorState, setReDeriveErrorState] = useState<{
    scopeKey: string;
    diag: StructuredDiffDiagnostic;
  } | null>(null);
  const [reDeriveSuccessState, setReDeriveSuccessState] = useState<{
    scopeKey: string;
    message: string;
  } | null>(null);

  const compareModalOpen = compareOpenScopeKey === currentScopeKey;
  const reDeriveLoading = reDeriveLoadingScopeKey === currentScopeKey;
  const reDeriveError =
    reDeriveErrorState?.scopeKey === currentScopeKey ? reDeriveErrorState.diag : null;
  const reDeriveSuccessMessage =
    reDeriveSuccessState?.scopeKey === currentScopeKey
      ? reDeriveSuccessState.message
      : null;

  const reDeriveGuardRef = useRef(new ScopedDatasetRequestGuard('reDeriveDataset'));
  const relationshipGuardRef = useRef(
    new LineageRelationshipOpGuard('lineageRelationshipWrite')
  );
  const catalogGuardRef = useRef(
    new DatasetCatalogUpdateGuard('datasetCatalogWrite')
  );
  const scriptJumpGuardRef = useRef(
    new LineageRelationshipOpGuard('lineageScriptJump')
  );
  const latestScopeKeyRef = useRef<string>(currentScopeKey);
  const latestScopePartsRef = useRef<{
    projectId: string | null;
    datasetId: string | null;
  }>({
    projectId: currentProjectId,
    datasetId: effectiveDatasetId,
  });

  const [centerNodeRequest, setCenterNodeRequest] = useState<{
    nodeId: string;
    seq: number;
  } | null>(null);
  const [relationshipActiveTicket, setRelationshipActiveTicket] = useState<{
    scopeKey: string;
    ticket: number;
  } | null>(null);
  const [relationshipErrorState, setRelationshipErrorState] = useState<{
    scopeKey: string;
    diag: LineageRelationshipErrorDiagnostic;
  } | null>(null);
  const [relationshipSuccessState, setRelationshipSuccessState] = useState<{
    scopeKey: string;
    message: string;
  } | null>(null);
  const [catalogActiveTicket, setCatalogActiveTicket] = useState<{
    scopeKey: string;
    ticket: number;
  } | null>(null);
  const [catalogErrorState, setCatalogErrorState] = useState<{
    scopeKey: string;
    diag: CatalogUpdateErrorDiagnostic;
  } | null>(null);
  const [catalogSuccessState, setCatalogSuccessState] = useState<{
    scopeKey: string;
    message: string;
  } | null>(null);
  const [scriptJumpActiveTicket, setScriptJumpActiveTicket] = useState<{
    scopeKey: string;
    ticket: number;
  } | null>(null);
  const [deletedScriptIdsByProject, setDeletedScriptIdsByProject] = useState<
    Record<string, string[]>
  >({});

  const relationshipLoading =
    relationshipActiveTicket?.scopeKey === currentScopeKey;
  const relationshipError =
    relationshipErrorState?.scopeKey === currentScopeKey
      ? relationshipErrorState.diag
      : null;
  const relationshipSuccessMessage =
    relationshipSuccessState?.scopeKey === currentScopeKey
      ? relationshipSuccessState.message
      : null;
  const catalogUpdateLoading =
    catalogActiveTicket?.scopeKey === currentScopeKey;
  const catalogUpdateError =
    catalogErrorState?.scopeKey === currentScopeKey
      ? catalogErrorState.diag
      : null;
  const catalogUpdateSuccessMessage =
    catalogSuccessState?.scopeKey === currentScopeKey
      ? catalogSuccessState.message
      : null;
  const activePreviewColumns =
    selectedDataset &&
    filePreviewData &&
    filePreviewData.dataset_id === selectedDataset.id
      ? filePreviewData.columns
      : null;
  const scriptJumpLoading =
    scriptJumpActiveTicket?.scopeKey === currentScopeKey;
  const activeDeletedScriptIds = new Set(
    currentProjectId ? deletedScriptIdsByProject[currentProjectId] ?? [] : []
  );

  // Abort any in-flight re-derive, relationship write, or script jump when project or active dataset switches
  useEffect(() => {
    latestScopeKeyRef.current = currentScopeKey;
    latestScopePartsRef.current = {
      projectId: currentProjectId,
      datasetId: effectiveDatasetId,
    };
    reDeriveGuardRef.current.invalidate();
    relationshipGuardRef.current.setActiveScope(currentProjectId, effectiveDatasetId);
    catalogGuardRef.current.setActiveScope(currentProjectId, effectiveDatasetId);
    scriptJumpGuardRef.current.setActiveScope(currentProjectId, effectiveDatasetId);
  }, [currentProjectId, currentScopeKey, effectiveDatasetId]);

  const projectGraph =
    projectGraphState && projectGraphState.projectId === currentProjectId
      ? projectGraphState.graph
      : null;

  // Abort any in-flight project lineage fetch, re-derive, or relationship write on unmount
  useEffect(() => {
    const guard = reDeriveGuardRef.current;
    const relGuard = relationshipGuardRef.current;
    const catGuard = catalogGuardRef.current;
    const jumpGuard = scriptJumpGuardRef.current;
    return () => {
      activeProjectGraphOpRef.current?.abort();
      guard.invalidate();
      relGuard.invalidateAll();
      catGuard.invalidateAll();
      jumpGuard.invalidateAll();
    };
  }, []);

  const fetchFullProjectGraph = useCallback(
    (targetProjectId: string, focusId: string | null) => {
      activeProjectGraphOpRef.current?.abort();
      const reqSeq = ++projectGraphReqSeqRef.current;
      const op = beginScopedOperation('projectLineageGraph', targetProjectId);
      activeProjectGraphOpRef.current = op;
      if (!op.isCurrent()) {
        op.release();
        return;
      }

      setProjectGraphLoading(true);
      setProjectGraphError(null);

      void projectsApi
        .getLineage(targetProjectId, focusId, op.signal)
        .then((graph) => {
          if (!op.isCurrent() || projectGraphReqSeqRef.current !== reqSeq) return;
          setProjectGraphState({ projectId: targetProjectId, graph });
        })
        .catch((err) => {
          if (
            !op.isCurrent() ||
            isAbortError(err) ||
            projectGraphReqSeqRef.current !== reqSeq
          ) {
            return;
          }
          setProjectGraphError(
            err instanceof Error ? err.message : '加载项目血缘全图失败'
          );
        })
        .finally(() => {
          if (op.isCurrent() && projectGraphReqSeqRef.current === reqSeq) {
            setProjectGraphLoading(false);
          }
          op.release();
        });
    },
    [beginScopedOperation]
  );

  const handleSelectConnectedScope = () => {
    activeProjectGraphOpRef.current?.abort();
    projectGraphReqSeqRef.current += 1;
    setProjectGraphLoading(false);
    setProjectGraphError(null);
    setScopeMode('connected');
  };

  const handleSelectProjectScope = () => {
    if (!currentProjectId) return;
    setScopeMode('project');
    fetchFullProjectGraph(currentProjectId, effectiveDatasetId);
  };

  // If a tabular file was selected prior to opening Metadata tab, ensure its dataset lineage is loaded
  useEffect(() => {
    if (
      !selectedDatasetId &&
      selectedFilePreview?.datasetId &&
      !metadataLoading &&
      metadataData?.dataset.id !== selectedFilePreview.datasetId
    ) {
      void viewDatasetMetadata(selectedFilePreview.datasetId);
    }
  }, [
    selectedDatasetId,
    selectedFilePreview?.datasetId,
    metadataLoading,
    metadataData?.dataset.id,
    viewDatasetMetadata,
  ]);

  const handleNodeClick = (datasetId: string) => {
    if (datasetId !== effectiveDatasetId) {
      void viewDatasetMetadata(datasetId);
    }
  };

  const handleReadinessScript = (scriptId: string) => {
    if (!currentProjectId) return;
    const existing = scripts.find((script) => script.id === scriptId && script.project_id === currentProjectId);
    if (existing) {
      viewScript(scriptId);
      return;
    }
    const projectId = currentProjectId;
    const op = beginScopedOperation('readinessScriptJump', projectId);
    void api.getScript(scriptId, projectId, op.signal).then((script) => {
      if (!op.isCurrent() || script.project_id !== projectId) return;
      dispatch({ type: 'SET_SCRIPTS', payload: [...scripts.filter((item) => item.id !== script.id), script] });
      viewScript(script.id);
    }).catch((err: unknown) => {
      if (op.isCurrent() && !isAbortError(err)) {
        setProjectGraphError(err instanceof Error ? `打开脚本失败：${err.message}` : '打开脚本失败');
      }
    }).finally(() => op.release());
  };

  const handleReadinessDraft = (datasetId: string, draftId: string, fileId: string) => {
    if (!currentProjectId) return;
    dispatch({ type: 'SET_SELECTED_SCRIPT', payload: null });
    dispatch({ type: 'SET_SELECTED_REFERENCE', payload: null });
    dispatch({ type: 'SET_SELECTED_FILE_PREVIEW', payload: null });
    dispatch({ type: 'SET_FILE_PREVIEW_DATA', payload: null });
    dispatch({ type: 'SET_SELECTED_DATASET', payload: datasetId });
    dispatch({ type: 'SET_COHORT_DRAFT_NAVIGATION', payload: { projectId: currentProjectId, datasetId, draftId, fileId } });
    dispatch({ type: 'SET_ACTIVE_TAB', payload: 'cohort' });
  };

  const handleJumpToUpstreamDataset = useCallback(
    (upstreamDatasetId: string) => {
      setCenterNodeRequest((prev) => ({
        nodeId: upstreamDatasetId,
        seq: (prev?.seq ?? 0) + 1,
      }));
      if (upstreamDatasetId !== effectiveDatasetId) {
        void viewDatasetMetadata(upstreamDatasetId);
      }
      if (scopeMode === 'project' && currentProjectId) {
        fetchFullProjectGraph(currentProjectId, upstreamDatasetId);
      }
    },
    [currentProjectId, effectiveDatasetId, fetchFullProjectGraph, scopeMode, viewDatasetMetadata]
  );

  const handleJumpToTransformScript = useCallback(
    async (scriptId: string) => {
      if (!currentProjectId || !effectiveDatasetId) {
        return;
      }
      const existing = scripts.find(
        (s) => s.id === scriptId && s.project_id === currentProjectId
      );
      if (existing) {
        viewScript(existing.id);
        return;
      }

      const targetProjectId = currentProjectId;
      const targetDatasetId = effectiveDatasetId;
      await scriptJumpGuardRef.current.run({
        projectId: targetProjectId,
        datasetId: targetDatasetId,
        coordinator: projectEpochCoordinator,
        getCurrentScope: () => latestScopePartsRef.current,
        onStart: (handle) => {
          setScriptJumpActiveTicket({
            scopeKey: handle.scopeKey,
            ticket: handle.ticket,
          });
        },
        task: (signal) => api.getScript(scriptId, targetProjectId, signal),
        onSuccess: (fetchedScript) => {
          const merged = scripts.some((s) => s.id === fetchedScript.id)
            ? scripts.map((s) => (s.id === fetchedScript.id ? fetchedScript : s))
            : [...scripts, fetchedScript];
          dispatch({ type: 'SET_SCRIPTS', payload: merged });
          viewScript(fetchedScript.id);
        },
        onError: (diag, handle) => {
          if (diag.status === 404) {
            setDeletedScriptIdsByProject((prev) => {
              const curr = prev[targetProjectId] ?? [];
              return curr.includes(scriptId)
                ? prev
                : { ...prev, [targetProjectId]: [...curr, scriptId] };
            });
            return;
          }
          setRelationshipErrorState({ scopeKey: handle.scopeKey, diag });
        },
        onSettled: (handle) => {
          setScriptJumpActiveTicket((prev) =>
            prev?.ticket === handle.ticket ? null : prev
          );
        },
      });
    },
    [
      currentProjectId,
      dispatch,
      effectiveDatasetId,
      projectEpochCoordinator,
      scripts,
      viewScript,
    ]
  );

  const handleUpdateRelationship = useCallback(
    async (input: RelationshipSubmitInput): Promise<boolean> => {
      if (!currentProjectId || !selectedDataset) {
        return false;
      }
      const targetProjectId = currentProjectId;
      const targetDatasetId = selectedDataset.id;
      const payload = buildRelationshipUpdatePayload({
        projectId: targetProjectId,
        relationshipType: input.relationshipType,
        sourceDatasetId: input.sourceDatasetId,
        scriptId: input.scriptId,
      });

      let appliedHandleTicket: number | null = null;
      const updatedDataset = await relationshipGuardRef.current.run({
        projectId: targetProjectId,
        datasetId: targetDatasetId,
        coordinator: projectEpochCoordinator,
        getCurrentScope: () => latestScopePartsRef.current,
        onStart: (handle) => {
          appliedHandleTicket = handle.ticket;
          setRelationshipActiveTicket({
            scopeKey: handle.scopeKey,
            ticket: handle.ticket,
          });
          setRelationshipErrorState(null);
          setRelationshipSuccessState(null);
        },
        task: (signal) =>
          api.updateDatasetRelationship(
            targetDatasetId,
            payload,
            targetProjectId,
            signal
          ),
        onSuccess: (refreshed, handle) => {
          setRelationshipErrorState(null);
          const actionText =
            input.relationshipType === 'none'
              ? `已解除「${refreshed.name}」的上游血缘绑定。`
              : `已更新「${refreshed.name}」的上游血缘关系。`;
          setRelationshipSuccessState({
            scopeKey: handle.scopeKey,
            message: actionText,
          });
        },
        onError: (diag, handle) => {
          setRelationshipErrorState({
            scopeKey: handle.scopeKey,
            diag,
          });
        },
        onSettled: (handle) => {
          setRelationshipActiveTicket((prev) =>
            prev?.ticket === handle.ticket ? null : prev
          );
        },
      });

      if (!updatedDataset) {
        return false;
      }

      if (
        latestScopePartsRef.current.projectId === targetProjectId &&
        latestScopePartsRef.current.datasetId === targetDatasetId
      ) {
        await Promise.all([
          refreshDatasets(),
          viewDatasetMetadata(targetDatasetId, targetProjectId),
        ]);
        if (
          scopeMode === 'project' &&
          latestScopePartsRef.current.projectId === targetProjectId
        ) {
          fetchFullProjectGraph(targetProjectId, targetDatasetId);
        }
      }
      void appliedHandleTicket;
      return true;
    },
    [
      currentProjectId,
      fetchFullProjectGraph,
      projectEpochCoordinator,
      refreshDatasets,
      scopeMode,
      selectedDataset,
      viewDatasetMetadata,
    ]
  );

  const handleDismissRelationshipFeedback = useCallback(() => {
    setRelationshipErrorState(null);
    setRelationshipSuccessState(null);
  }, []);

  const handleUpdateCatalog = useCallback(
    async (payload: DatasetCatalogUpdateRequest): Promise<boolean> => {
      if (!currentProjectId || !selectedDataset) {
        return false;
      }
      const targetProjectId = currentProjectId;
      const targetDatasetId = selectedDataset.id;

      const updatedDataset = await catalogGuardRef.current.run({
        projectId: targetProjectId,
        datasetId: targetDatasetId,
        coordinator: projectEpochCoordinator,
        getCurrentScope: () => latestScopePartsRef.current,
        onStart: (handle) => {
          setCatalogActiveTicket({
            scopeKey: handle.scopeKey,
            ticket: handle.ticket,
          });
          setCatalogErrorState(null);
          setCatalogSuccessState(null);
        },
        task: (signal) =>
          api.updateDatasetCatalog(
            targetDatasetId,
            payload,
            targetProjectId,
            signal
          ),
        onSuccess: (refreshed, handle) => {
          dispatch({ type: 'UPSERT_DATASET', payload: refreshed });
          setCatalogErrorState(null);
          setCatalogSuccessState({
            scopeKey: handle.scopeKey,
            message: `已更新「${refreshed.name}」的临床编目信息。`,
          });
        },
        onError: (diag, handle) => {
          setCatalogErrorState({
            scopeKey: handle.scopeKey,
            diag,
          });
        },
        onSettled: (handle) => {
          setCatalogActiveTicket((prev) =>
            prev?.ticket === handle.ticket ? null : prev
          );
        },
      });

      if (!updatedDataset) {
        return false;
      }

      if (
        latestScopePartsRef.current.projectId === targetProjectId &&
        latestScopePartsRef.current.datasetId === targetDatasetId
      ) {
        await Promise.all([
          refreshDatasets(),
          viewDatasetMetadata(targetDatasetId, targetProjectId),
        ]);
        if (
          scopeMode === 'project' &&
          latestScopePartsRef.current.projectId === targetProjectId
        ) {
          fetchFullProjectGraph(targetProjectId, targetDatasetId);
        }
      }
      return true;
    },
    [
      currentProjectId,
      dispatch,
      fetchFullProjectGraph,
      projectEpochCoordinator,
      refreshDatasets,
      scopeMode,
      selectedDataset,
      viewDatasetMetadata,
    ]
  );

  const handleDismissCatalogFeedback = useCallback(() => {
    setCatalogErrorState(null);
    setCatalogSuccessState(null);
  }, []);

  const handleSeedDemoClick = () => {
    if (lineageDemoLoading) return;
    void loadSyntheticLineageDemo();
  };

  const handleReDerive = useCallback(
    async (options?: { cascadeUpstream?: boolean }) => {
      if (!currentProjectId || !selectedDataset) {
        return;
      }
      const targetDatasetId = selectedDataset.id;
      const targetProjectId = currentProjectId;

      const scopeKeyForRun = `${targetProjectId}::${targetDatasetId}`;
      const updatedDataset = await reDeriveGuardRef.current.run({
        coordinator: projectEpochCoordinator,
        projectId: targetProjectId,
        datasetId: targetDatasetId,
        getCurrentDatasetId: () =>
          latestScopeKeyRef.current === scopeKeyForRun ? targetDatasetId : null,
        task: (signal) =>
          api.reDeriveDataset(
            targetDatasetId,
            targetProjectId,
            { cascadeUpstream: Boolean(options?.cascadeUpstream) },
            signal
          ),
        onStart: () => {
          setReDeriveLoadingScopeKey(scopeKeyForRun);
          setReDeriveErrorState(null);
          setReDeriveSuccessState(null);
        },
        onSuccess: (refreshed) => {
          setReDeriveErrorState(null);
          const rowsInfo =
            typeof refreshed.row_count === 'number'
              ? ` (${refreshed.row_count.toLocaleString()} rows)`
              : '';
          setReDeriveSuccessState({
            scopeKey: scopeKeyForRun,
            message: `Re-derived '${refreshed.name}' successfully${rowsInfo}.`,
          });
        },
        onError: (diag) => {
          setReDeriveErrorState({ scopeKey: scopeKeyForRun, diag });
        },
        onSettled: () => {
          setReDeriveLoadingScopeKey((prev) =>
            prev === scopeKeyForRun ? null : prev
          );
        },
      });

      if (updatedDataset) {
        await Promise.all([
          refreshDatasets(),
          viewDatasetMetadata(targetDatasetId, targetProjectId),
        ]);
        if (scopeMode === 'project') {
          fetchFullProjectGraph(targetProjectId, targetDatasetId);
        }
      }
    },
    [
      currentProjectId,
      fetchFullProjectGraph,
      projectEpochCoordinator,
      refreshDatasets,
      scopeMode,
      selectedDataset,
      viewDatasetMetadata,
    ]
  );

  const handleDismissReDeriveFeedback = useCallback(() => {
    setReDeriveErrorState(null);
    setReDeriveSuccessState(null);
  }, []);

  const handleOpenCompareModal = useCallback(() => {
    setCompareOpenScopeKey(currentScopeKey);
  }, [currentScopeKey]);

  const handleCloseCompareModal = useCallback(() => {
    setCompareOpenScopeKey(null);
  }, []);

  const activeError = lineageDemoError || projectGraphError;

  const renderTopBar = () => (
    <>
    <div className="h-11 px-4 border-b border-border bg-white flex items-center justify-between gap-3 flex-shrink-0">
      <div className="flex items-center gap-2 min-w-0">
        <GitBranch className="w-4 h-4 text-primary flex-shrink-0" />
        <span className="text-xs font-semibold text-foreground truncate">
          Dataset Lineage DAG
        </span>
        {isSyntheticDemoProject && (
          <span
            className="text-[10px] font-mono font-semibold px-2 py-0.5 rounded border flex-shrink-0 bg-emerald-50 text-emerald-700 border-emerald-200"
            title="100% Synthetic Data Only — Zero Real Patient Data"
          >
            [SYNTHETIC DEMO]
          </span>
        )}
      </div>

      <div className="flex items-center gap-2 flex-shrink-0">
        {currentProjectId && (
          <button type="button" onClick={() => setReadinessOpen((open) => !open)} aria-expanded={readinessOpen} className="h-7 px-2 rounded border border-border text-xs text-foreground inline-flex items-center gap-1" data-testid="readiness-open"><ClipboardCheck size={13} />锁库就绪度</button>
        )}
        {currentProjectId && datasets.length > 0 && (
          <div className="inline-flex rounded-md border border-border bg-surface p-0.5 text-xs">
            <button
              type="button"
              onClick={handleSelectConnectedScope}
              className={`px-2 py-1 rounded transition-colors cursor-pointer ${
                scopeMode === 'connected'
                  ? 'bg-white text-foreground font-medium shadow-xs'
                  : 'text-muted hover:text-foreground'
              }`}
            >
              连通血缘
            </button>
            <button
              type="button"
              onClick={handleSelectProjectScope}
              className={`px-2 py-1 rounded flex items-center gap-1 transition-colors cursor-pointer ${
                scopeMode === 'project'
                  ? 'bg-white text-foreground font-medium shadow-xs'
                  : 'text-muted hover:text-foreground'
              }`}
            >
              <Network className="w-3 h-3" />
              <span>项目全图</span>
            </button>
          </div>
        )}

        <button
          type="button"
          onClick={handleSeedDemoClick}
          disabled={lineageDemoLoading}
          className="h-7 px-3 rounded-md bg-primary text-white text-xs font-medium hover:opacity-90 disabled:opacity-50 inline-flex items-center gap-1.5 transition-opacity cursor-pointer"
        >
          {lineageDemoLoading ? (
            <Loader2 className="w-3.5 h-3.5 animate-spin" />
          ) : (
            <Sparkles className="w-3.5 h-3.5" />
          )}
          <span>
            {lineageDemoLoading
              ? '正在加载合成血缘 Demo...'
              : '加载合成血缘 Demo（SYN-*）'}
          </span>
        </button>
      </div>
    </div>
    {readinessOpen && currentProjectId && (
      <ReadinessPanel
        key={currentProjectId}
        projectId={currentProjectId}
        onClose={() => setReadinessOpen(false)}
        onDataset={(datasetId) => void viewDatasetMetadata(datasetId, currentProjectId)}
        onScript={handleReadinessScript}
        onDraft={handleReadinessDraft}
        onQualityGate={() => setActiveTab('quality')}
        qualityGateAvailable={Boolean(effectiveDatasetId)}
      />
    )}
    </>
  );

  const renderErrorBanner = () => {
    if (!activeError) return null;
    return (
      <div
        role="alert"
        className="mx-4 mt-3 px-3 py-2.5 rounded-lg bg-red-50 border border-red-200 text-red-800 text-xs flex items-start justify-between gap-3 flex-shrink-0"
      >
        <div className="flex items-start gap-2">
          <AlertCircle className="w-4 h-4 text-red-600 flex-shrink-0 mt-0.5" />
          <div>
            <p className="font-semibold">合成血缘操作提示</p>
            <p className="mt-0.5 break-all">{activeError}</p>
          </div>
        </div>
        <button
          type="button"
          onClick={() => {
            clearLineageDemoError();
            setProjectGraphError(null);
          }}
          className="text-red-500 hover:text-red-700 p-0.5 cursor-pointer"
          aria-label="Dismiss error"
        >
          <X className="w-3.5 h-3.5" />
        </button>
      </div>
    );
  };

  // Empty state when no dataset is selected (and not in full-project graph mode)
  if (!effectiveDatasetId && !metadataLoading && scopeMode !== 'project') {
    return (
      <div className="h-full flex flex-col bg-surface">
        {renderTopBar()}
        {renderErrorBanner()}
        <div className="flex-1 flex flex-col items-center justify-center text-center p-8">
          <div className="w-16 h-16 rounded-2xl bg-white border border-border flex items-center justify-center mb-4 shadow-xs">
            <GitBranch className="w-8 h-8 text-primary" />
          </div>
          {isSyntheticDemoProject && (
            <div className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-emerald-50 border border-emerald-200 text-emerald-800 text-[11px] font-mono font-medium mb-3">
              [SYNTHETIC DEMO — ZERO REAL PATIENT DATA]
            </div>
          )}
          <h3 className="text-lg font-semibold text-foreground mb-2">
            选择数据集或体验多跳合成血缘依赖图
          </h3>
          <p className="text-muted text-sm max-w-md mb-6">
            从左侧边栏选择任意数据集查看其版本演进与脚本派生血缘，或一键加载预置的{' '}
            <span className="font-mono text-xs text-foreground">SYN-LINEAGE-DEMO</span>{' '}
            项目（6 个 100% 合成表、双父汇聚与 3 跳派生链）。
          </p>
          <div className="flex flex-wrap items-center justify-center gap-3">
            <button
              type="button"
              onClick={handleSeedDemoClick}
              disabled={lineageDemoLoading}
              className="h-9 px-4 rounded-lg bg-primary text-white text-sm font-medium hover:opacity-90 disabled:opacity-50 inline-flex items-center gap-2 shadow-xs transition-opacity cursor-pointer"
            >
              {lineageDemoLoading ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Sparkles className="w-4 h-4" />
              )}
              <span>
                {lineageDemoLoading
                  ? '正在加载合成血缘 Demo...'
                  : '加载合成血缘 Demo（SYN-*）'}
              </span>
            </button>

            {currentProjectId && datasets.length > 0 && (
              <button
                type="button"
                onClick={handleSelectProjectScope}
                className="h-9 px-4 rounded-lg bg-white border border-border text-foreground text-sm font-medium hover:bg-gray-50 inline-flex items-center gap-2 transition-colors cursor-pointer"
              >
                <Network className="w-4 h-4 text-muted" />
                <span>查看当前项目血缘全图</span>
              </button>
            )}
          </div>
        </div>
      </div>
    );
  }

  const isGraphLoading =
    scopeMode === 'project' ? projectGraphLoading : metadataLoading;

  if (isGraphLoading) {
    return (
      <div className="h-full flex flex-col bg-surface">
        {renderTopBar()}
        {renderErrorBanner()}
        <div className="flex-1 flex min-h-0">
          <div className="flex-1 bg-surface flex items-center justify-center">
            <div className="text-center">
              <div className="animate-spin w-8 h-8 border-2 border-primary border-t-transparent rounded-full mx-auto mb-4" />
              <p className="text-muted text-sm">Loading lineage graph...</p>
            </div>
          </div>
          <div className="w-80 flex-shrink-0">
            <DatasetMetaPanel dataset={null} loading={true} />
          </div>
        </div>
      </div>
    );
  }

  if (scopeMode === 'connected' && !metadataData) {
    return (
      <div className="h-full flex flex-col bg-surface">
        {renderTopBar()}
        {renderErrorBanner()}
        <div className="flex-1 flex min-h-0">
          <div className="flex-1 bg-surface flex items-center justify-center">
            <div className="text-center p-8">
              <div className="w-16 h-16 rounded-full bg-red-50 flex items-center justify-center mx-auto mb-4">
                <GitBranch className="w-8 h-8 text-red-400" />
              </div>
              <h3 className="text-lg font-semibold text-foreground mb-2">
                Failed to Load Lineage Metadata
              </h3>
              <p className="text-muted text-sm max-w-md">
                Unable to retrieve lineage relationships for this dataset. Please try again.
              </p>
            </div>
          </div>
          <div className="w-80 flex-shrink-0">
            <DatasetMetaPanel
              dataset={selectedDataset}
              datasets={datasets}
              scripts={scripts}
              deletedScriptIds={activeDeletedScriptIds}
              isReadOnlyDemoProject={isSyntheticDemoProject}
              onJumpToDataset={handleJumpToUpstreamDataset}
              onJumpToScript={handleJumpToTransformScript}
              scriptJumpLoading={scriptJumpLoading}
              onUpdateRelationship={handleUpdateRelationship}
              relationshipLoading={relationshipLoading}
              relationshipError={relationshipError}
              relationshipSuccessMessage={relationshipSuccessMessage}
              onDismissRelationshipFeedback={handleDismissRelationshipFeedback}
              onOpenCompareVersions={handleOpenCompareModal}
              onReDerive={handleReDerive}
              reDeriveLoading={reDeriveLoading}
              reDeriveError={reDeriveError}
              reDeriveSuccessMessage={reDeriveSuccessMessage}
              onDismissReDeriveFeedback={handleDismissReDeriveFeedback}
              previewColumns={activePreviewColumns}
              onUpdateCatalog={handleUpdateCatalog}
              catalogUpdateLoading={catalogUpdateLoading}
              catalogUpdateError={catalogUpdateError}
              catalogUpdateSuccessMessage={catalogUpdateSuccessMessage}
              onDismissCatalogFeedback={handleDismissCatalogFeedback}
            />
          </div>
        </div>
        <CompareVersionsModal
          isOpen={compareModalOpen}
          onClose={handleCloseCompareModal}
          focusDataset={selectedDataset}
          projectDatasets={datasets}
          lineageEdges={[]}
          projectId={currentProjectId}
          coordinator={projectEpochCoordinator}
        />
      </div>
    );
  }

  const activeNodes =
    scopeMode === 'project'
      ? projectGraph?.nodes ?? []
      : metadataData?.nodes ?? [];
  const activeEdges =
    scopeMode === 'project'
      ? projectGraph?.edges ?? []
      : metadataData?.edges ?? [];

  return (
    <div className="h-full flex flex-col bg-surface">
      {renderTopBar()}
      {renderErrorBanner()}
      <div className="flex-1 flex min-h-0">
        <div className="flex-1 bg-surface overflow-hidden">
          <LineageGraph
            lineageData={scopeMode === 'connected' ? metadataData : null}
            projectGraph={scopeMode === 'project' ? projectGraph : null}
            focusDatasetId={effectiveDatasetId}
            centerNodeRequest={centerNodeRequest}
            datasets={datasets}
            onNodeClick={handleNodeClick}
          />
        </div>

        <div className="w-80 flex-shrink-0">
          <DatasetMetaPanel
            dataset={selectedDataset}
            datasets={datasets}
            scripts={scripts}
            lineageNodes={activeNodes}
            lineageEdges={activeEdges}
            ancestors={metadataData?.ancestors ?? []}
            deletedScriptIds={activeDeletedScriptIds}
            isReadOnlyDemoProject={isSyntheticDemoProject}
            onJumpToDataset={handleJumpToUpstreamDataset}
            onJumpToScript={handleJumpToTransformScript}
            scriptJumpLoading={scriptJumpLoading}
            onUpdateRelationship={handleUpdateRelationship}
            relationshipLoading={relationshipLoading}
            relationshipError={relationshipError}
            relationshipSuccessMessage={relationshipSuccessMessage}
            onDismissRelationshipFeedback={handleDismissRelationshipFeedback}
            onOpenCompareVersions={handleOpenCompareModal}
            onReDerive={handleReDerive}
            reDeriveLoading={reDeriveLoading}
            reDeriveError={reDeriveError}
            reDeriveSuccessMessage={reDeriveSuccessMessage}
            onDismissReDeriveFeedback={handleDismissReDeriveFeedback}
            previewColumns={activePreviewColumns}
            onUpdateCatalog={handleUpdateCatalog}
            catalogUpdateLoading={catalogUpdateLoading}
            catalogUpdateError={catalogUpdateError}
            catalogUpdateSuccessMessage={catalogUpdateSuccessMessage}
            onDismissCatalogFeedback={handleDismissCatalogFeedback}
          />
        </div>
      </div>

      <CompareVersionsModal
        isOpen={compareModalOpen}
        onClose={handleCloseCompareModal}
        focusDataset={selectedDataset}
        projectDatasets={datasets}
        lineageEdges={activeEdges}
        projectId={currentProjectId}
        coordinator={projectEpochCoordinator}
      />
    </div>
  );
}

// Export with legacy name for backward compatibility
export const LineageView = MetadataView;
