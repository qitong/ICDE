import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  ArrowLeftRight,
  CheckCircle2,
  Code2,
  FileSpreadsheet,
  GitBranch,
  KeyRound,
  ListFilter,
  Loader2,
  Play,
  Plus,
  Save,
  ShieldCheck,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react';
import { useApp } from '../../contexts/AppContext';
import { api } from '../../services/api';
import type {
  CohortAdjudicationDecision,
  CohortConfirmResponse,
  CohortConsortSummary,
  CohortCriterionType,
  CohortDraftCompareResponse,
  CohortDraftDetail,
  CohortDraftSummary,
  CohortOperator,
  CohortStepConsortResult,
  DatasetVariableProfile,
  TabularFileOption,
} from '../../types';
import {
  type BuilderCriterionRow,
  builderRowsToCriteriaPayload,
  COHORT_GOVERNANCE_FOOTNOTE,
  type CohortDrawerBranch,
  CohortRequestGuard,
  compiledStepToBuilderRow,
  createDefaultBuilderRow,
  getAllowedOperatorsForDataType,
  isFreeTextVariableDisabled,
  normalizeBuilderRowsOrder,
  resolveActiveCohortTarget,
  runCohortAdjudicateFlow,
  runCohortBootstrapFlow,
  runCohortCompareFlow,
  runCohortConfirmFlow,
  runCohortListDraftsFlow,
  runCohortPreviewFlow,
  runCohortSelectDraftFlow,
} from '../../utils/cohortConsort';
import { isAbortError } from '../../utils/workspaceState';
import { CohortComparePanel } from './CohortComparePanel';
import { CohortStepDrawer } from './CohortStepDrawer';
import { ConsortWaterfallCard } from './ConsortWaterfallCard';

export function CohortConsortView() {
  const {
    state,
    dispatch,
    projectEpochCoordinator,
    refreshDatasets,
    viewDatasetMetadata,
    viewScript,
  } = useApp();

  const target = useMemo(
    () =>
      resolveActiveCohortTarget({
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

  const currentDatasetKey = `${target.projectId ?? ''}::${target.datasetId ?? ''}`;
  const navigation = state.cohortDraftNavigation;
  const navigationForTarget = navigation?.projectId === target.projectId && navigation.datasetId === target.datasetId
    ? navigation
    : null;
  const navigationRef = useRef(navigationForTarget);
  navigationRef.current = navigationForTarget;
  const [selectedFileOverride, setSelectedFileOverride] = useState<{
    datasetKey: string;
    fileId: string | undefined;
  }>({
    datasetKey: currentDatasetKey,
    fileId: navigationForTarget?.fileId ?? target.preferredFileId,
  });
  const selectedFileId =
    selectedFileOverride.datasetKey === currentDatasetKey
      ? (selectedFileOverride.fileId ?? target.preferredFileId)
      : target.preferredFileId;
  const [availableFiles, setAvailableFiles] = useState<TabularFileOption[]>([]);
  const [datasetName, setDatasetName] = useState<string>('');
  const [subjectKey, setSubjectKey] = useState<string>('SUBJID');
  const [variables, setVariables] = useState<DatasetVariableProfile[]>([]);

  const [drafts, setDrafts] = useState<CohortDraftSummary[]>([]);
  const [activeDraftId, setActiveDraftId] = useState<string>('');
  const [activeDraftDetail, setActiveDraftDetail] = useState<CohortDraftDetail | null>(null);
  const [draftNameInput, setDraftNameInput] = useState<string>('SYN-FAS-Draft-v1');
  const [draftDescInput, setDraftDescInput] = useState<string>('');

  const [nlPrompt, setNlPrompt] = useState<string>('');
  const [nlNotice, setNlNotice] = useState<string | null>(null);
  const [builderRows, setBuilderRows] = useState<BuilderCriterionRow[]>([]);
  const [consort, setConsort] = useState<CohortConsortSummary | null>(null);

  const [loadingBootstrap, setLoadingBootstrap] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const [parsingNl, setParsingNl] = useState(false);
  const [savingDraft, setSavingDraft] = useState(false);
  const [adjudicating, setAdjudicating] = useState(false);
  const [comparing, setComparing] = useState(false);
  const [confirming, setConfirming] = useState(false);

  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [successBanner, setSuccessBanner] = useState<string | null>(null);

  const [drawerState, setDrawerState] = useState<{
    stepId: string;
    branch: CohortDrawerBranch;
  } | null>(null);

  const [compareOpen, setCompareOpen] = useState(false);
  const [compareV1Id, setCompareV1Id] = useState('');
  const [compareV2Id, setCompareV2Id] = useState('');
  const [compareResult, setCompareResult] = useState<CohortDraftCompareResponse | null>(null);

  const [confirmModalOpen, setConfirmModalOpen] = useState(false);
  const [outputDatasetName, setOutputDatasetName] = useState('');
  const [outputScriptName, setOutputScriptName] = useState('');
  const [confirmDescription, setConfirmDescription] = useState('');
  const [confirmedOutcome, setConfirmedOutcome] = useState<CohortConfirmResponse | null>(null);

  const guardRef = useRef(new CohortRequestGuard());
  const rowSeqRef = useRef(1);
  const lastBootstrappedKeyRef = useRef('');

  useEffect(() => {
    const guard = guardRef.current;
    return () => {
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

  const variablesByCol = useMemo(() => {
    const map: Record<string, DatasetVariableProfile> = {};
    for (const v of variables) {
      map[v.column_name] = v;
    }
    return map;
  }, [variables]);

  const applyDraftDetailToState = useCallback((detail: CohortDraftDetail, notice?: string) => {
    guardRef.current.syncDraft(detail.id);
    setActiveDraftId(detail.id);
    setActiveDraftDetail(detail);
    setDraftNameInput(detail.name);
    setDraftDescInput(detail.description ?? '');
    if (detail.nl_prompt) {
      setNlPrompt(detail.nl_prompt);
    }
    setSubjectKey(detail.subject_key);
    setBuilderRows(detail.criteria.map((s, idx) => compiledStepToBuilderRow(s, idx + 1)));
    setConsort(detail.consort);
    if (notice) {
      setSuccessBanner(notice);
    }
  }, []);

  const bootstrapWorkspace = useCallback(async () => {
    guardRef.current.syncTarget(effectiveScope);
    setPreviewing(false);
    setParsingNl(false);
    setSavingDraft(false);
    setAdjudicating(false);
    setComparing(false);
    setConfirming(false);
    await runCohortBootstrapFlow({
      scope: effectiveScope,
      coordinator: projectEpochCoordinator,
      guard: guardRef.current,
      api,
      onLoading: setLoadingBootstrap,
      onError: setErrorBanner,
      onResolved: ({ variablesResp, drafts: loadedDrafts, initialConsort }) => {
        lastBootstrappedKeyRef.current = `${variablesResp.project_id}::${variablesResp.dataset_id}::${variablesResp.file_id}`;
        setSelectedFileOverride({
          datasetKey: `${variablesResp.project_id}::${variablesResp.dataset_id}`,
          fileId: variablesResp.file_id,
        });
        guardRef.current.syncDraft(null);
        setAvailableFiles(variablesResp.available_files);
        setDatasetName(variablesResp.dataset_name);
        setVariables(variablesResp.variables);
        setSubjectKey(initialConsort.subject_key);
        setDrafts(loadedDrafts);
        setActiveDraftId('');
        setActiveDraftDetail(null);
        setBuilderRows([]);
        setConsort(initialConsort);
        setDrawerState(null);
        setCompareResult(null);
        setConfirmedOutcome(null);
        setOutputDatasetName(`${variablesResp.dataset_name}_FAS_DERIVED`);
        if (loadedDrafts.length >= 2) {
          setCompareV1Id(loadedDrafts[1].id);
          setCompareV2Id(loadedDrafts[0].id);
        } else if (loadedDrafts.length === 1) {
          setCompareV1Id(loadedDrafts[0].id);
          setCompareV2Id(loadedDrafts[0].id);
        } else {
          setCompareV1Id('');
          setCompareV2Id('');
        }
        const intent = navigationRef.current;
        if (
          intent?.projectId === variablesResp.project_id &&
          intent.datasetId === variablesResp.dataset_id &&
          intent.fileId === variablesResp.file_id
        ) {
          dispatch({ type: 'SET_COHORT_DRAFT_NAVIGATION', payload: null });
          if (loadedDrafts.some((draft) => draft.id === intent.draftId)) {
            void runCohortSelectDraftFlow({
              scope: { projectId: intent.projectId, datasetId: intent.datasetId, fileId: intent.fileId },
              draftId: intent.draftId,
              coordinator: projectEpochCoordinator,
              guard: guardRef.current,
              api,
              onLoading: setSavingDraft,
              onError: setErrorBanner,
              onResolved: (detail) => applyDraftDetailToState(detail),
            });
          } else {
            setErrorBanner('目标草案已不可用，请在当前数据集重新选择。');
          }
        }
      },
    });
  }, [applyDraftDetailToState, dispatch, effectiveScope, projectEpochCoordinator]);

  useEffect(() => {
    guardRef.current.syncTarget(effectiveScope);
    if (!effectiveScope.projectId || !effectiveScope.datasetId) {
      return;
    }
    const key = `${effectiveScope.projectId}::${effectiveScope.datasetId}::${
      effectiveScope.fileId ?? ''
    }`;
    if (effectiveScope.fileId && lastBootstrappedKeyRef.current === key) {
      return;
    }
    void bootstrapWorkspace();
  }, [bootstrapWorkspace, effectiveScope]);

  const handleSelectSavedDraft = async (nextDraftId: string) => {
    setErrorBanner(null);
    setSuccessBanner(null);
    setSavingDraft(false);
    setAdjudicating(false);
    setComparing(false);
    setConfirming(false);
    setPreviewing(false);
    setParsingNl(false);
    setDrawerState(null);
    setCompareResult(null);

    if (!nextDraftId) {
      guardRef.current.syncDraft(null);
      setActiveDraftId('');
      setActiveDraftDetail(null);
      await handlePreviewCurrentRows(builderRows);
      return;
    }
    if (!effectiveScope.projectId || !effectiveScope.datasetId) return;

    await runCohortSelectDraftFlow({
      scope: effectiveScope,
      draftId: nextDraftId,
      coordinator: projectEpochCoordinator,
      guard: guardRef.current,
      api,
      onLoading: setSavingDraft,
      onError: setErrorBanner,
      onResolved: (detail) => {
        applyDraftDetailToState(detail);
      },
    });
  };

  const handlePreviewCurrentRows = async (rowsOverride?: BuilderCriterionRow[]) => {
    const rowsToUse = rowsOverride ?? builderRows;
    const payloadCriteria = builderRowsToCriteriaPayload(rowsToUse, variablesByCol);
    setSuccessBanner(null);
    await runCohortPreviewFlow({
      scope: effectiveScope,
      criteria: payloadCriteria,
      subjectKey,
      coordinator: projectEpochCoordinator,
      guard: guardRef.current,
      api,
      onLoading: setPreviewing,
      onError: setErrorBanner,
      onResolved: (nextConsort) => {
        setConsort(nextConsort);
      },
    });
  };

  const handleParseNaturalLanguage = async () => {
    if (!effectiveScope.projectId || !effectiveScope.datasetId) return;
    if (!nlPrompt.trim()) {
      setErrorBanner('请输入自然语言入排条件描述，或直接使用下方结构化构建器添加条件');
      return;
    }

    const handle = guardRef.current.begin(
      'nlParse',
      effectiveScope,
      projectEpochCoordinator,
      activeDraftId ? { draftId: activeDraftId } : undefined
    );
    setParsingNl(true);
    setErrorBanner(null);
    setSuccessBanner(null);

    try {
      const parsed = await api.parseCohortNaturalLanguage(
        effectiveScope.datasetId,
        {
          prompt: nlPrompt.trim(),
          file_id: effectiveScope.fileId,
          subject_key: subjectKey,
        },
        effectiveScope.projectId,
        handle.signal
      );
      if (!handle.isCurrent()) return;

      const nextRows = parsed.criteria.map((step, idx) =>
        compiledStepToBuilderRow(step, idx + 1)
      );
      setBuilderRows(nextRows);
      setNlNotice(parsed.degraded_notice ?? null);
      setParsingNl(false);
      await handlePreviewCurrentRows(nextRows);
    } catch (err) {
      if (!handle.isCurrent() || isAbortError(err)) return;
      setErrorBanner(err instanceof Error ? err.message : '自然语言解析入排草稿失败');
    } finally {
      if (handle.shouldClearLoading()) {
        setParsingNl(false);
      }
      handle.release();
    }
  };

  const refreshDraftListInBackground = async (
    projectId: string,
    datasetId: string,
    fileId?: string
  ) => {
    await runCohortListDraftsFlow({
      scope: { projectId, datasetId, fileId },
      coordinator: projectEpochCoordinator,
      guard: guardRef.current,
      api,
      onResolved: (scopedList) => {
        setDrafts(scopedList);
      },
    });
  };

  const handleCreateNewDraft = async (): Promise<CohortDraftDetail | null> => {
    if (!effectiveScope.projectId || !effectiveScope.datasetId) return null;
    const cleanName = draftNameInput.trim() || `SYN-Cohort-Draft-v${drafts.length + 1}`;
    const payloadCriteria = builderRowsToCriteriaPayload(builderRows, variablesByCol);

    const handle = guardRef.current.begin(
      'draftMutation',
      effectiveScope,
      projectEpochCoordinator,
      { draftId: activeDraftId || null }
    );
    setSavingDraft(true);
    setErrorBanner(null);
    setSuccessBanner(null);

    try {
      const created = await api.createCohortDraft(
        effectiveScope.datasetId,
        {
          name: cleanName,
          description: draftDescInput.trim() || undefined,
          nl_prompt: nlPrompt.trim() || undefined,
          file_id: effectiveScope.fileId,
          subject_key: subjectKey,
          criteria: payloadCriteria,
        },
        effectiveScope.projectId,
        handle.signal
      );
      if (
        !handle.isCurrent() ||
        created.project_id !== effectiveScope.projectId ||
        created.dataset_id !== effectiveScope.datasetId
      ) {
        return null;
      }

      // Clear savingDraft BEFORE syncDraft increments draftEpoch so button never sticks disabled
      setSavingDraft(false);
      setComparing(false);
      setCompareResult(null);
      applyDraftDetailToState(created, `已保存入排草案「${created.name}」`);
      await refreshDraftListInBackground(
        effectiveScope.projectId,
        effectiveScope.datasetId,
        created.file_id
      );
      return created;
    } catch (err) {
      if (!handle.isCurrent() || isAbortError(err)) return null;
      setErrorBanner(err instanceof Error ? err.message : '保存入排草案失败');
      return null;
    } finally {
      if (handle.shouldClearLoading()) {
        setSavingDraft(false);
      }
      handle.release();
    }
  };

  const handleUpdateActiveDraft = async () => {
    if (!activeDraftId || !effectiveScope.projectId || !effectiveScope.datasetId) {
      await handleCreateNewDraft();
      return;
    }
    const targetDraftId = activeDraftId;
    const payloadCriteria = builderRowsToCriteriaPayload(builderRows, variablesByCol);

    const handle = guardRef.current.begin(
      'draftMutation',
      effectiveScope,
      projectEpochCoordinator,
      { draftId: targetDraftId }
    );
    setSavingDraft(true);
    setErrorBanner(null);
    setSuccessBanner(null);

    try {
      const updated = await api.updateCohortDraft(
        targetDraftId,
        {
          name: draftNameInput.trim() || undefined,
          description: draftDescInput.trim() || undefined,
          nl_prompt: nlPrompt.trim() || undefined,
          file_id: effectiveScope.fileId,
          subject_key: subjectKey,
          criteria: payloadCriteria,
        },
        effectiveScope.projectId,
        handle.signal
      );
      if (
        !handle.isCurrent() ||
        updated.id !== targetDraftId ||
        updated.project_id !== effectiveScope.projectId ||
        updated.dataset_id !== effectiveScope.datasetId
      ) {
        return;
      }

      setSavingDraft(false);
      setComparing(false);
      setCompareResult(null);
      applyDraftDetailToState(
        updated,
        `已更新草案「${updated.name}」（若修改了日期条件阈值，对应旧裁定已自动失效回退至待评估组）`
      );
      await refreshDraftListInBackground(
        effectiveScope.projectId,
        effectiveScope.datasetId,
        updated.file_id
      );
    } catch (err) {
      if (!handle.isCurrent() || isAbortError(err)) return;
      setErrorBanner(err instanceof Error ? err.message : '更新入排草案失败');
    } finally {
      if (handle.shouldClearLoading()) {
        setSavingDraft(false);
      }
      handle.release();
    }
  };

  const handleDeleteActiveDraft = async () => {
    if (!activeDraftId || !effectiveScope.projectId || !effectiveScope.datasetId) return;
    const targetDraftId = activeDraftId;
    const deletingName = activeDraftDetail?.name ?? targetDraftId;

    const handle = guardRef.current.begin(
      'draftMutation',
      effectiveScope,
      projectEpochCoordinator,
      { draftId: targetDraftId }
    );
    setSavingDraft(true);
    setErrorBanner(null);

    try {
      await api.deleteCohortDraft(targetDraftId, effectiveScope.projectId, handle.signal);
      if (!handle.isCurrent()) return;

      setSavingDraft(false);
      setComparing(false);
      setCompareResult(null);
      guardRef.current.syncDraft(null);
      setActiveDraftId('');
      setActiveDraftDetail(null);
      setSuccessBanner(`已删除入排草案「${deletingName}」`);
      await refreshDraftListInBackground(
        effectiveScope.projectId,
        effectiveScope.datasetId,
        effectiveScope.fileId
      );
    } catch (err) {
      if (!handle.isCurrent() || isAbortError(err)) return;
      setErrorBanner(err instanceof Error ? err.message : '删除入排草案失败');
    } finally {
      if (handle.shouldClearLoading()) {
        setSavingDraft(false);
      }
      handle.release();
    }
  };

  const handleAddCriterionRow = (criterionType: CohortCriterionType) => {
    rowSeqRef.current += 1;
    const newRow = createDefaultBuilderRow(
      criterionType,
      variables,
      subjectKey,
      rowSeqRef.current
    );
    setBuilderRows((prev) => normalizeBuilderRowsOrder([...prev, newRow]));
  };

  const handleUpdateCriterionRow = (
    localId: string,
    patch: Partial<BuilderCriterionRow>
  ) => {
    setBuilderRows((prev) =>
      normalizeBuilderRowsOrder(
        prev.map((row) => {
          if (row.localId !== localId) return row;
          const updated: BuilderCriterionRow = { ...row, ...patch };
          if (patch.columnName && patch.columnName !== row.columnName) {
            const targetVar = variablesByCol[patch.columnName];
            const allowedOps = getAllowedOperatorsForDataType(targetVar?.effective_data_type);
            if (!allowedOps.some((o) => o.value === updated.operator)) {
              updated.operator = allowedOps[0]?.value ?? 'eq';
            }
          }
          return updated;
        })
      )
    );
  };

  const handleRemoveCriterionRow = (localId: string) => {
    const nextRows = builderRows.filter((r) => r.localId !== localId);
    setBuilderRows(nextRows);
    void handlePreviewCurrentRows(nextRows);
  };

  const handleSubmitAdjudication = async (params: {
    stepId: string;
    subjectId: string;
    rawDateValue: string;
    columnName: string;
    decision: CohortAdjudicationDecision;
    note?: string;
  }) => {
    if (!activeDraftId) {
      setErrorBanner('请先将当前入排条件保存为草案后再提交逐例人工裁定');
      return;
    }
    setSuccessBanner(null);
    await runCohortAdjudicateFlow({
      scope: effectiveScope,
      draftId: activeDraftId,
      items: [
        {
          step_id: params.stepId,
          subject_id: params.subjectId,
          raw_date_value: params.rawDateValue,
          column_name: params.columnName,
          decision: params.decision,
          note: params.note || null,
        },
      ],
      coordinator: projectEpochCoordinator,
      guard: guardRef.current,
      api,
      onLoading: setAdjudicating,
      onError: setErrorBanner,
      onResolved: (updatedDetail) => {
        setComparing(false);
        setCompareResult(null);
        applyDraftDetailToState(
          updatedDetail,
          `已记录受试者 ${params.subjectId} 的人工裁定（${
            params.decision === 'pass_step' ? '通过本步继续流转' : '本步人工筛除'
          }）`
        );
      },
    });
  };

  const handleChangeCompareV1 = (nextV1Id: string) => {
    setCompareV1Id(nextV1Id);
    guardRef.current.syncComparePair(nextV1Id, compareV2Id);
    setComparing(false);
    setCompareResult(null);
    setErrorBanner(null);
  };

  const handleChangeCompareV2 = (nextV2Id: string) => {
    setCompareV2Id(nextV2Id);
    guardRef.current.syncComparePair(compareV1Id, nextV2Id);
    setComparing(false);
    setCompareResult(null);
    setErrorBanner(null);
  };

  const handleRunCompare = async () => {
    if (!compareV1Id || !compareV2Id) return;
    setCompareResult(null);
    await runCohortCompareFlow({
      scope: effectiveScope,
      v1DraftId: compareV1Id,
      v2DraftId: compareV2Id,
      coordinator: projectEpochCoordinator,
      guard: guardRef.current,
      api,
      onLoading: setComparing,
      onError: setErrorBanner,
      onResolved: (diff) => {
        setCompareResult(diff);
      },
    });
  };

  const handleOpenConfirmModal = async () => {
    setErrorBanner(null);
    let targetDraft = activeDraftDetail;
    if (!activeDraftId) {
      targetDraft = await handleCreateNewDraft();
      if (!targetDraft) return;
    }
    const baseDataset = datasetName || 'SYN_COHORT';
    const baseDraft = (targetDraft?.name ?? draftNameInput).replace(/\s+/g, '_');
    setOutputDatasetName(`${baseDataset}_${baseDraft}`);
    setOutputScriptName(`derive_${baseDraft.toLowerCase().replace(/[^a-z0-9_]/g, '_')}`);
    setConfirmDescription(
      `Confirmed CONSORT cohort from ${baseDataset} (${targetDraft?.name ?? draftNameInput})`
    );
    setConfirmModalOpen(true);
  };

  const handleConfirmCohort = async () => {
    if (!activeDraftId) return;
    const confirmed = await runCohortConfirmFlow({
      scope: effectiveScope,
      draftId: activeDraftId,
      payload: {
        output_dataset_name: outputDatasetName.trim() || undefined,
        script_name: outputScriptName.trim() || undefined,
        description: confirmDescription.trim() || undefined,
      },
      coordinator: projectEpochCoordinator,
      guard: guardRef.current,
      api,
      onLoading: setConfirming,
      onError: setErrorBanner,
      onResolved: (resp) => {
        setConfirmModalOpen(false);
        setConfirmedOutcome(resp);
        applyDraftDetailToState(
          resp.draft,
          `已成功固化派生数据集「${resp.derived_dataset.name}」（N=${
            resp.derived_dataset.row_count ?? resp.draft.consort.n_final
          }）及可复现 Python 脚本「${resp.script.name}」`
        );
      },
    });

    if (confirmed && effectiveScope.projectId && effectiveScope.datasetId) {
      await Promise.all([
        refreshDatasets(),
        refreshDraftListInBackground(
          effectiveScope.projectId,
          effectiveScope.datasetId,
          confirmed.draft.file_id
        ),
      ]);
    }
  };

  const inclusionRows = builderRows.filter((r) => r.criterionType === 'inclusion');
  const exclusionRows = builderRows.filter((r) => r.criterionType === 'exclusion');

  const activeDrawerStep: CohortStepConsortResult | null = useMemo(() => {
    if (!drawerState || !consort) return null;
    return consort.steps.find((s) => s.step_id === drawerState.stepId) ?? null;
  }, [consort, drawerState]);

  const pendingCount = consort?.total_pending_adjudication_count ?? 0;

  const renderBuilderRow = (row: BuilderCriterionRow) => {
    const colProfile = variablesByCol[row.columnName];
    const allowedOps = getAllowedOperatorsForDataType(colProfile?.effective_data_type);
    const hideValue = row.operator === 'is_null' || row.operator === 'not_null';
    const isBetween = row.operator === 'between';
    const valueLabels = colProfile?.value_labels ?? null;
    const hasCodedOptions =
      valueLabels !== null &&
      Object.keys(valueLabels).length > 0 &&
      (row.operator === 'eq' || row.operator === 'neq');

    return (
      <div
        key={row.localId}
        data-testid={`builder-row-${row.localId}`}
        className="rounded-md border border-border bg-surface/60 p-2.5 space-y-2"
      >
        <div className="grid grid-cols-1 sm:grid-cols-12 gap-2 items-center">
          {/* Column Selector (Free-text columns explicitly disabled per Locked Rule 4) */}
          <div className="sm:col-span-6">
            <select
              value={row.columnName}
              onChange={(e) =>
                handleUpdateCriterionRow(row.localId, { columnName: e.target.value })
              }
              aria-label="选择结构化变量列"
              className="w-full h-8 px-2 rounded border border-border text-xs bg-white text-foreground"
            >
              {!row.columnName && <option value="">选择结构化列...</option>}
              {variables.map((v) => {
                const disabled = isFreeTextVariableDisabled(v);
                const labelSuffix = v.label ? ` — ${v.label}` : '';
                return (
                  <option key={v.column_name} value={v.column_name} disabled={disabled}>
                    {v.column_name}
                    {labelSuffix} [{v.effective_data_type}
                    {disabled ? ' · 自由文本不可直接筛选' : ''}]
                  </option>
                );
              })}
            </select>
          </div>

          {/* Closed-Set Operator Selector */}
          <div className="sm:col-span-5">
            <select
              value={row.operator}
              onChange={(e) =>
                handleUpdateCriterionRow(row.localId, {
                  operator: e.target.value as CohortOperator,
                })
              }
              aria-label="选择闭集比较算子"
              className="w-full h-8 px-2 rounded border border-border text-xs bg-white text-foreground"
            >
              {allowedOps.map((op) => (
                <option key={op.value} value={op.value}>
                  {op.label}
                </option>
              ))}
            </select>
          </div>

          {/* Delete Row */}
          <div className="sm:col-span-1 flex justify-end">
            <button
              type="button"
              onClick={() => handleRemoveCriterionRow(row.localId)}
              title="移除此条条件"
              className="p-1.5 rounded text-muted hover:text-rose-600 hover:bg-rose-50 cursor-pointer"
            >
              <Trash2 size={14} />
            </button>
          </div>
        </div>

        {/* Threshold / Value Input */}
        {!hideValue && (
          <div className="flex items-center gap-2">
            {isBetween ? (
              <>
                <input
                  type="text"
                  value={row.valueText}
                  onChange={(e) =>
                    handleUpdateCriterionRow(row.localId, { valueText: e.target.value })
                  }
                  placeholder={
                    colProfile?.effective_data_type === 'date' ? '起始 YYYY-MM-DD' : '下界'
                  }
                  className="flex-1 h-8 px-2.5 rounded border border-border text-xs bg-white font-mono"
                />
                <span className="text-xs text-muted">至</span>
                <input
                  type="text"
                  value={row.secondValueText}
                  onChange={(e) =>
                    handleUpdateCriterionRow(row.localId, { secondValueText: e.target.value })
                  }
                  placeholder={
                    colProfile?.effective_data_type === 'date' ? '截止 YYYY-MM-DD' : '上界'
                  }
                  className="flex-1 h-8 px-2.5 rounded border border-border text-xs bg-white font-mono"
                />
              </>
            ) : hasCodedOptions && valueLabels ? (
              <select
                value={row.valueText}
                onChange={(e) =>
                  handleUpdateCriterionRow(row.localId, { valueText: e.target.value })
                }
                className="flex-1 h-8 px-2 rounded border border-border text-xs bg-white"
              >
                {!Object.prototype.hasOwnProperty.call(valueLabels, row.valueText) && (
                  <option value={row.valueText}>{row.valueText || '选择码值...'}</option>
                )}
                {Object.entries(valueLabels).map(([code, meaning]) => (
                  <option key={code} value={code}>
                    {code} ({meaning})
                  </option>
                ))}
              </select>
            ) : (
              <input
                type="text"
                value={row.valueText}
                onChange={(e) =>
                  handleUpdateCriterionRow(row.localId, { valueText: e.target.value })
                }
                placeholder={
                  row.operator === 'in' || row.operator === 'not_in'
                    ? '多个取值用英文逗号分隔，如 Y, M'
                    : colProfile?.effective_data_type === 'date'
                    ? '完整日期 YYYY-MM-DD（如 2025-01-01）'
                    : '输入筛选阈值'
                }
                className="flex-1 h-8 px-2.5 rounded border border-border text-xs bg-white font-mono"
              />
            )}
            {colProfile?.unit && (
              <span className="text-xs text-muted shrink-0">{colProfile.unit}</span>
            )}
          </div>
        )}

        {colProfile && colProfile.missing_codes.length > 0 && (
          <div className="text-[11px] text-muted">
            #17 已声明缺失码（自动归入「因缺失未评估」）：
            <span className="font-mono text-foreground ml-1">
              {colProfile.missing_codes.join(', ')}
            </span>
          </div>
        )}
      </div>
    );
  };

  return (
    <div
      data-testid="cohort-consort-view"
      className="flex-1 bg-surface overflow-y-auto flex flex-col"
    >
      {/* Top Action & Draft Bar */}
      <div className="bg-white border-b border-border px-6 py-3.5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-9 h-9 rounded-lg bg-primary/10 text-primary flex items-center justify-center shrink-0">
              <ListFilter size={18} />
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h2 className="font-display font-semibold text-base text-foreground truncate">
                  结构化人群入排与 CONSORT 瀑布流
                </h2>
                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[11px] font-mono bg-surface border border-border text-muted">
                  <KeyRound size={11} />
                  PK: {subjectKey}
                </span>
              </div>
              <p className="text-xs text-muted truncate">
                {datasetName || '加载数据集中...'} · 先全纳入 → 后全排除 · 闭集零代码执行
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {availableFiles.length > 1 && (
              <div className="inline-flex items-center gap-1.5">
                <FileSpreadsheet size={14} className="text-muted" />
                <select
                  value={selectedFileId ?? ''}
                  onChange={(e) =>
                    setSelectedFileOverride({
                      datasetKey: currentDatasetKey,
                      fileId: e.target.value || undefined,
                    })
                  }
                  className="h-8 px-2 rounded border border-border text-xs bg-white"
                >
                  {availableFiles.map((f) => (
                    <option key={f.id} value={f.id}>
                      {f.original_name}
                    </option>
                  ))}
                </select>
              </div>
            )}

            <button
              type="button"
              onClick={() => setCompareOpen((prev) => !prev)}
              disabled={drafts.length < 1}
              data-testid="toggle-compare-panel-btn"
              className="h-8 px-3 rounded-md border border-border bg-white text-xs font-medium text-foreground hover:bg-surface disabled:opacity-40 inline-flex items-center gap-1.5 cursor-pointer"
            >
              <ArrowLeftRight size={13} />
              <span>草案对比 ({drafts.length})</span>
            </button>

            <button
              type="button"
              onClick={() => void handleOpenConfirmModal()}
              disabled={
                loadingBootstrap ||
                confirming ||
                builderRows.length === 0 ||
                pendingCount > 0
              }
              title={
                pendingCount > 0
                  ? `仍有 ${pendingCount} 例不完整日期受试者处于「待评估组」，须先逐例人工裁定后方可固化`
                  : builderRows.length === 0
                  ? '请至少添加 1 条纳入或排除条件后再固化'
                  : '生成可复现 Python 脚本并固化为 DERIVED 分析集'
              }
              data-testid="confirm-cohort-btn"
              className={`h-8 px-3.5 rounded-md text-xs font-semibold inline-flex items-center gap-1.5 transition-colors ${
                pendingCount > 0 || builderRows.length === 0
                  ? 'bg-amber-100 text-amber-900 border border-amber-300 cursor-not-allowed opacity-80'
                  : 'bg-primary text-white hover:bg-primary-hover cursor-pointer'
              }`}
            >
              {confirming ? (
                <Loader2 size={13} className="animate-spin" />
              ) : pendingCount > 0 ? (
                <AlertTriangle size={13} />
              ) : (
                <ShieldCheck size={13} />
              )}
              <span>
                {pendingCount > 0
                  ? `待裁定 (${pendingCount}) 后可固化`
                  : '固化人群 (Confirm Cohort)'}
              </span>
            </button>
          </div>
        </div>

        {/* Draft Version Bar */}
        <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-border/60">
          <select
            value={activeDraftId}
            onChange={(e) => void handleSelectSavedDraft(e.target.value)}
            data-testid="cohort-draft-select"
            className="h-8 px-2.5 rounded border border-border text-xs bg-surface text-foreground min-w-[190px]"
          >
            <option value="">+ 新建未保存草稿</option>
            {drafts.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name} ({d.step_count} 步 · {d.status === 'confirmed' ? '已固化' : '草稿'})
              </option>
            ))}
          </select>

          <input
            type="text"
            value={draftNameInput}
            onChange={(e) => setDraftNameInput(e.target.value)}
            placeholder="输入草案版本名称，如 SYN-FAS-v1"
            data-testid="cohort-draft-name-input"
            className="h-8 px-2.5 rounded border border-border text-xs bg-white w-52"
          />

          <button
            type="button"
            onClick={() => void handleCreateNewDraft()}
            disabled={savingDraft || loadingBootstrap}
            data-testid="save-new-draft-btn"
            className="h-8 px-3 rounded border border-border bg-white hover:bg-surface text-xs font-medium text-foreground inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-40"
          >
            <Save size={13} />
            <span>{activeDraftId ? '另存为新版本' : '保存为草案'}</span>
          </button>

          {activeDraftId && (
            <>
              <button
                type="button"
                onClick={() => void handleUpdateActiveDraft()}
                disabled={savingDraft || loadingBootstrap}
                data-testid="update-active-draft-btn"
                className="h-8 px-3 rounded bg-foreground text-white hover:opacity-90 text-xs font-medium inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-40"
              >
                <Save size={13} />
                <span>保存更新</span>
              </button>

              <button
                type="button"
                onClick={() => void handleDeleteActiveDraft()}
                disabled={savingDraft}
                data-testid="delete-active-draft-btn"
                className="h-8 px-2.5 rounded border border-border text-xs text-muted hover:text-rose-600 hover:border-rose-200 hover:bg-rose-50 inline-flex items-center gap-1 cursor-pointer"
              >
                <Trash2 size={13} />
                <span>删除</span>
              </button>
            </>
          )}
        </div>
      </div>

      {/* Status & Error Banners */}
      <div className="px-6 pt-4 space-y-2.5">
        {errorBanner && (
          <div
            data-testid="cohort-error-banner"
            className="rounded-lg border border-rose-300 bg-rose-50 px-4 py-2.5 text-xs text-rose-900 flex items-start justify-between gap-3"
          >
            <div className="flex items-start gap-2">
              <AlertCircle size={15} className="text-rose-600 shrink-0 mt-0.5" />
              <span className="break-words">{errorBanner}</span>
            </div>
            <button
              type="button"
              onClick={() => setErrorBanner(null)}
              className="text-rose-700 hover:text-rose-950"
            >
              <X size={14} />
            </button>
          </div>
        )}

        {successBanner && (
          <div
            data-testid="cohort-success-banner"
            className="rounded-lg border border-emerald-300 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-900 flex items-center justify-between gap-3"
          >
            <div className="flex items-center gap-2">
              <CheckCircle2 size={15} className="text-emerald-600 shrink-0" />
              <span>{successBanner}</span>
            </div>
            <button
              type="button"
              onClick={() => setSuccessBanner(null)}
              className="text-emerald-700 hover:text-emerald-950"
            >
              <X size={14} />
            </button>
          </div>
        )}

        {confirmedOutcome && (
          <div
            data-testid="cohort-confirmed-card"
            className="rounded-lg border border-emerald-300 bg-white px-4 py-3 text-xs flex flex-wrap items-center justify-between gap-3"
          >
            <div>
              <span className="font-semibold text-emerald-800">
                已生成 DERIVED 分析集：
              </span>{' '}
              <code className="font-mono font-semibold text-foreground">
                {confirmedOutcome.derived_dataset.name}
              </code>{' '}
              <span className="text-muted">
                (脚本: <code className="font-mono">{confirmedOutcome.script.name}</code>)
              </span>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() =>
                  void viewDatasetMetadata(
                    confirmedOutcome.derived_dataset.id,
                    confirmedOutcome.derived_dataset.project_id
                  )
                }
                className="px-2.5 py-1 rounded border border-border bg-surface hover:bg-white text-foreground font-medium inline-flex items-center gap-1 cursor-pointer"
              >
                <GitBranch size={12} />
                <span>查看血缘图 (Lineage)</span>
              </button>
              <button
                type="button"
                onClick={() => viewScript(confirmedOutcome.script.id)}
                className="px-2.5 py-1 rounded border border-border bg-surface hover:bg-white text-foreground font-medium inline-flex items-center gap-1 cursor-pointer"
              >
                <Code2 size={12} />
                <span>查看可复现 .py 脚本</span>
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Main Split Workspace */}
      {loadingBootstrap && !consort ? (
        <div className="flex-1 flex items-center justify-center py-16 text-sm text-muted gap-2">
          <Loader2 size={18} className="animate-spin text-primary" />
          <span>正在加载 #17 临床变量字典与 CONSORT 基线受试者池...</span>
        </div>
      ) : (
        <div className="p-6 grid grid-cols-1 xl:grid-cols-12 gap-5 flex-1">
          {/* Left Column: NL-to-Draft Bar + Structured Inclusion / Exclusion Builder */}
          <div className="xl:col-span-5 space-y-4">
            {/* Optional Natural Language -> Structured Criteria Card */}
            <div className="rounded-lg border border-border bg-white p-4 space-y-2.5">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-foreground">
                  <Sparkles size={14} className="text-primary" />
                  <span>自然语言转结构化入排草稿（可选 · 确定性 #17 字典解析）</span>
                </div>
              </div>
              <div className="flex gap-2">
                <input
                  type="text"
                  value={nlPrompt}
                  onChange={(e) => setNlPrompt(e.target.value)}
                  placeholder="示例：纳入 RANDFL = Y，AGE >= 18；排除 PPROTFL = Y"
                  data-testid="cohort-nl-input"
                  className="flex-1 h-8 px-2.5 rounded border border-border text-xs bg-surface focus:bg-white focus:outline-none"
                />
                <button
                  type="button"
                  onClick={() => void handleParseNaturalLanguage()}
                  disabled={parsingNl}
                  data-testid="cohort-nl-parse-btn"
                  className="h-8 px-3 rounded bg-foreground text-white text-xs font-semibold hover:opacity-90 disabled:opacity-40 inline-flex items-center gap-1.5 cursor-pointer shrink-0"
                >
                  {parsingNl ? (
                    <Loader2 size={12} className="animate-spin" />
                  ) : (
                    <Sparkles size={12} />
                  )}
                  <span>解析草稿</span>
                </button>
              </div>
              {nlNotice && <p className="text-[11px] text-muted">{nlNotice}</p>}
            </div>

            {/* Structured Inclusion & Exclusion Builder */}
            <div className="rounded-lg border border-border bg-white p-4 space-y-4">
              <div className="flex items-center justify-between gap-2 pb-2.5 border-b border-border">
                <h3 className="text-sm font-semibold text-foreground">
                  结构化条件构建器（100% 闭集算子）
                </h3>
                <button
                  type="button"
                  onClick={() => void handlePreviewCurrentRows()}
                  disabled={previewing}
                  data-testid="run-consort-preview-btn"
                  className="h-8 px-3 rounded bg-primary text-white text-xs font-semibold hover:bg-primary-hover disabled:opacity-40 inline-flex items-center gap-1.5 cursor-pointer"
                >
                  {previewing ? (
                    <Loader2 size={12} className="animate-spin" />
                  ) : (
                    <Play size={12} />
                  )}
                  <span>刷新 CONSORT 核算</span>
                </button>
              </div>

              {/* Section 1: Inclusions */}
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-emerald-800">
                    1. 纳入标准 Inclusion ({inclusionRows.length})
                  </span>
                  <button
                    type="button"
                    onClick={() => handleAddCriterionRow('inclusion')}
                    data-testid="add-inclusion-btn"
                    className="inline-flex items-center gap-1 px-2 py-1 rounded text-xs font-medium bg-emerald-50 text-emerald-800 border border-emerald-200 hover:bg-emerald-100 cursor-pointer"
                  >
                    <Plus size={12} />
                    <span>添加纳入条件</span>
                  </button>
                </div>
                {inclusionRows.length === 0 ? (
                  <div className="text-xs text-muted py-2 px-3 rounded bg-surface border border-dashed border-border">
                    暂无纳入标准（默认全量受试者进入排除阶段）。
                  </div>
                ) : (
                  <div className="space-y-2">{inclusionRows.map(renderBuilderRow)}</div>
                )}
              </div>

              {/* Section 2: Exclusions */}
              <div className="space-y-2 pt-3 border-t border-border">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-rose-800">
                    2. 排除标准 Exclusion ({exclusionRows.length})
                  </span>
                  <button
                    type="button"
                    onClick={() => handleAddCriterionRow('exclusion')}
                    data-testid="add-exclusion-btn"
                    className="inline-flex items-center gap-1 px-2 py-1 rounded text-xs font-medium bg-rose-50 text-rose-800 border border-rose-200 hover:bg-rose-100 cursor-pointer"
                  >
                    <Plus size={12} />
                    <span>添加排除条件</span>
                  </button>
                </div>
                {exclusionRows.length === 0 ? (
                  <div className="text-xs text-muted py-2 px-3 rounded bg-surface border border-dashed border-border">
                    暂无排除标准。
                  </div>
                ) : (
                  <div className="space-y-2">{exclusionRows.map(renderBuilderRow)}</div>
                )}
              </div>
            </div>
          </div>

          {/* Right Column: Draft Compare Panel + Dual-Track CONSORT Waterfall */}
          <div className="xl:col-span-7 space-y-4">
            {compareOpen && (
              <CohortComparePanel
                drafts={drafts}
                v1Id={compareV1Id}
                v2Id={compareV2Id}
                comparing={comparing}
                compareResult={compareResult}
                onChangeV1={handleChangeCompareV1}
                onChangeV2={handleChangeCompareV2}
                onRunCompare={() => void handleRunCompare()}
                onClose={() => {
                  guardRef.current.syncComparePair('', '');
                  setComparing(false);
                  setCompareOpen(false);
                }}
              />
            )}

            {consort && (
              <ConsortWaterfallCard
                consort={consort}
                onInspectStepBranch={(step, branch) =>
                  setDrawerState({ stepId: step.step_id, branch })
                }
              />
            )}

            <div className="text-[11px] text-muted px-1 leading-relaxed">
              {COHORT_GOVERNANCE_FOOTNOTE}
            </div>
          </div>
        </div>
      )}

      {/* Step Subject Breakdown & Partial-Date Manual Adjudication Drawer */}
      {activeDrawerStep && drawerState && (
        <CohortStepDrawer
          step={activeDrawerStep}
          activeBranch={drawerState.branch}
          onSelectBranch={(branch) =>
            setDrawerState((prev) => (prev ? { ...prev, branch } : null))
          }
          onClose={() => setDrawerState(null)}
          hasSavedDraft={Boolean(activeDraftId)}
          adjudicating={adjudicating || savingDraft}
          onSaveDraftBeforeAdjudication={async () => {
            await handleCreateNewDraft();
          }}
          onSubmitAdjudication={handleSubmitAdjudication}
        />
      )}

      {/* Confirm Cohort Materialization Modal */}
      {confirmModalOpen && consort && (
        <div
          data-testid="confirm-cohort-modal"
          className="fixed inset-0 z-50 bg-black/40 flex items-center justify-center p-4"
        >
          <div className="bg-white rounded-xl border border-border shadow-xl w-full max-w-md p-5 space-y-4">
            <div className="flex items-center justify-between pb-3 border-b border-border">
              <h3 className="font-display font-semibold text-base text-foreground">
                固化 DERIVED 分析集与可复现 Python 脚本
              </h3>
              <button
                type="button"
                onClick={() => setConfirmModalOpen(false)}
                className="text-muted hover:text-foreground"
              >
                <X size={18} />
              </button>
            </div>

            <div className="rounded-lg bg-surface border border-border p-3 text-xs space-y-1 tabular-nums">
              <div>
                源数据集：<strong>{consort.dataset_name}</strong> (RAW 保持 0o444 只读不可变)
              </div>
              <div>
                最终入选受试者：<strong>{consort.n_final}</strong> / {consort.n0} 例（未决部分日期：
                <strong>{consort.total_pending_adjudication_count}</strong> 例）
              </div>
            </div>

            <div className="space-y-3 text-xs">
              <div>
                <label className="block font-medium text-foreground mb-1">
                  派生数据集名称 (DERIVED Dataset Name)
                </label>
                <input
                  type="text"
                  value={outputDatasetName}
                  onChange={(e) => setOutputDatasetName(e.target.value)}
                  data-testid="confirm-output-dataset-input"
                  className="w-full h-9 px-3 rounded border border-border bg-white font-mono"
                />
              </div>

              <div>
                <label className="block font-medium text-foreground mb-1">
                  可复现转换脚本标识 (Script Name)
                </label>
                <input
                  type="text"
                  value={outputScriptName}
                  onChange={(e) => setOutputScriptName(e.target.value)}
                  data-testid="confirm-script-name-input"
                  className="w-full h-9 px-3 rounded border border-border bg-white font-mono"
                />
              </div>

              <div>
                <label className="block font-medium text-foreground mb-1">临床人群说明 (可选)</label>
                <input
                  type="text"
                  value={confirmDescription}
                  onChange={(e) => setConfirmDescription(e.target.value)}
                  className="w-full h-9 px-3 rounded border border-border bg-white"
                />
              </div>
            </div>

            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setConfirmModalOpen(false)}
                className="h-9 px-4 rounded-md border border-border text-xs font-medium text-foreground hover:bg-surface cursor-pointer"
              >
                取消
              </button>
              <button
                type="button"
                onClick={() => void handleConfirmCohort()}
                disabled={confirming || !outputDatasetName.trim()}
                data-testid="confirm-cohort-submit-btn"
                className="h-9 px-4 rounded-md bg-primary text-white text-xs font-semibold hover:bg-primary-hover disabled:opacity-40 inline-flex items-center gap-1.5 cursor-pointer"
              >
                {confirming ? (
                  <Loader2 size={14} className="animate-spin" />
                ) : (
                  <ShieldCheck size={14} />
                )}
                <span>确认执行并落库</span>
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
