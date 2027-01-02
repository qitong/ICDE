import React, { useState, useRef, useCallback, useEffect } from 'react';
import { X, Upload, FileSpreadsheet, AlertCircle, CheckCircle2, Loader2, FolderOpen, RotateCcw } from 'lucide-react';
import { api } from '../../services/api';
import { TablePreview } from './TablePreview';
import { DatasetRelationModal } from '../modals';
import { useApp } from '../../contexts/AppContext';
import {
  DATASET_UPLOAD_ACCEPT_ATTR,
  formatDatasetFormatBadge,
  isAllowedDatasetUploadFilename,
} from '../../utils/datasetPreviewPagination';
import {
  resolveCatalogStudyLabel,
  resolveCatalogVersionLabel,
} from '../../utils/studyLockCatalog';
import {
  getOwnedTemporaryUploadShellToken,
  isOwnedTemporaryUploadShell,
  revokeOwnedTemporaryUploadShell,
  runDatasetUploadFlow,
  type PendingUploadCleanupState,
  type PostCommitCatalogRecoveryState,
  type UploadFileDraft,
} from '../../utils/workspaceAsyncFlows';
import type { Dataset, DatasetCatalogUpdateRequest } from '../../types';

interface UploadModalProps {
  isOpen: boolean;
  onClose: () => void;
  onUploadComplete: () => void;
}

type FileWithPreview = UploadFileDraft<File>;

type UploadStep = 'input' | 'uploading' | 'preview';

export function UploadModal({ isOpen, onClose, onUploadComplete }: UploadModalProps) {
  const {
    state,
    projectEpochCoordinator,
    refreshDatasets,
    loadProjectTree,
    viewDatasetMetadata,
  } = useApp();
  const [step, setStep] = useState<UploadStep>('input');
  const [datasetName, setDatasetName] = useState('');
  const [studyName, setStudyName] = useState('');
  const [versionName, setVersionName] = useState('');
  const [crfVersion, setCrfVersion] = useState('');
  const [patientIdColumn, setPatientIdColumn] = useState('');
  const [description, setDescription] = useState('');
  const [files, setFiles] = useState<FileWithPreview[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [pendingCleanup, setPendingCleanup] = useState<PendingUploadCleanupState | null>(null);
  const [retryingCleanup, setRetryingCleanup] = useState(false);
  const [cleanupRecoveredNotice, setCleanupRecoveredNotice] = useState<string | null>(null);
  const [postCommitCatalogRecovery, setPostCommitCatalogRecovery] =
    useState<PostCommitCatalogRecoveryState | null>(null);
  const [recoveryStudyInput, setRecoveryStudyInput] = useState('');
  const [recoveryVersionInput, setRecoveryVersionInput] = useState('');
  const [recoveryCrfInput, setRecoveryCrfInput] = useState('');
  const [recoveryPkInput, setRecoveryPkInput] = useState('');
  const [retryingCatalog, setRetryingCatalog] = useState(false);
  const [catalogRecoveredNotice, setCatalogRecoveredNotice] = useState<string | null>(null);
  const [uploadProgress, setUploadProgress] = useState(0);
  const [createdDataset, setCreatedDataset] = useState<Dataset | null>(null);
  const [showRelationModal, setShowRelationModal] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const activeProject = state.projects.find((p) => p.id === state.currentProjectId);

  const resetLocalModalState = useCallback(() => {
    setStep('input');
    setDatasetName('');
    setStudyName('');
    setVersionName('');
    setCrfVersion('');
    setPatientIdColumn('');
    setDescription('');
    setFiles([]);
    setError(null);
    setPendingCleanup(null);
    setRetryingCleanup(false);
    setCleanupRecoveredNotice(null);
    setPostCommitCatalogRecovery(null);
    setRecoveryStudyInput('');
    setRecoveryVersionInput('');
    setRecoveryCrfInput('');
    setRecoveryPkInput('');
    setRetryingCatalog(false);
    setCatalogRecoveredNotice(null);
    setUploadProgress(0);
    setCreatedDataset(null);
    setShowRelationModal(false);
  }, []);

  // Immediately abort in-flight upload and purge local modal state on project switch or modal close
  const prevProjectIdRef = useRef<string | null>(state.currentProjectId);
  useEffect(() => {
    if (prevProjectIdRef.current !== state.currentProjectId) {
      prevProjectIdRef.current = state.currentProjectId;
      projectEpochCoordinator.abortKeys(['datasetUpload']);
      resetLocalModalState();
      if (isOpen) {
        onClose();
      }
      return;
    }
    if (!isOpen) {
      projectEpochCoordinator.abortKeys(['datasetUpload']);
      resetLocalModalState();
    }
  }, [state.currentProjectId, isOpen, onClose, projectEpochCoordinator, resetLocalModalState]);

  const handleFileSelect = useCallback((selectedFiles: FileList | null) => {
    if (!selectedFiles) return;

    const validFiles: FileWithPreview[] = [];
    const invalidFiles: string[] = [];

    Array.from(selectedFiles).forEach((file) => {
      if (isAllowedDatasetUploadFilename(file.name)) {
        validFiles.push({ file });
      } else {
        invalidFiles.push(file.name);
      }
    });

    if (invalidFiles.length > 0) {
      setError(`Unsupported files: ${invalidFiles.join(', ')}`);
    } else {
      setError(null);
    }

    setFiles((prev) => [...prev, ...validFiles]);
  }, []);

  const handleDrop = useCallback(
    (e: React.DragEvent) => {
      e.preventDefault();
      handleFileSelect(e.dataTransfer.files);
    },
    [handleFileSelect]
  );

  const handleDragOver = (e: React.DragEvent) => {
    e.preventDefault();
  };

  const removeFile = (index: number) => {
    setFiles((prev) => prev.filter((_, i) => i !== index));
  };

  const formatFileSize = (bytes: number): string => {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  };

  const handleUpload = async () => {
    setCleanupRecoveredNotice(null);
    setCatalogRecoveredNotice(null);
    await runDatasetUploadFlow({
      activeProjectId: state.currentProjectId,
      datasetName,
      studyName,
      versionName,
      crfVersion,
      patientIdColumn,
      pendingCleanup:
        pendingCleanup &&
        pendingCleanup.ownedByUploadFlow === true &&
        pendingCleanup.projectId === state.currentProjectId
          ? pendingCleanup
          : null,
      description,
      files,
      coordinator: projectEpochCoordinator,
      api,
      onStep: setStep,
      onProgress: setUploadProgress,
      onError: setError,
      onCleanupFailure: (nextCleanupState) => {
        setPendingCleanup(nextCleanupState);
        if (nextCleanupState) {
          setCleanupRecoveredNotice(null);
        }
      },
      onCatalogRecovery: (nextCatalogRecovery) => {
        setPostCommitCatalogRecovery(nextCatalogRecovery);
        if (nextCatalogRecovery) {
          setRecoveryStudyInput(nextCatalogRecovery.attemptedCatalog.study_name ?? '');
          setRecoveryVersionInput(nextCatalogRecovery.attemptedCatalog.version_name ?? '');
          setRecoveryCrfInput(nextCatalogRecovery.attemptedCatalog.crf_version ?? '');
          setRecoveryPkInput(nextCatalogRecovery.attemptedCatalog.patient_id_column ?? '');
          setCatalogRecoveredNotice(null);
          if (state.currentProjectId === nextCatalogRecovery.projectId) {
            void refreshDatasets();
            void loadProjectTree();
          }
        }
      },
      onUncertainResponse: () => {
        void refreshDatasets();
        void loadProjectTree();
      },
      onPreviewReady: ({ dataset, files: updatedFiles }) => {
        setCreatedDataset(dataset);
        setFiles(updatedFiles);
      },
    });
  };

  const handleRetryCatalogUpdate = async () => {
    if (!postCommitCatalogRecovery || retryingCatalog) return;
    const target = postCommitCatalogRecovery;
    if (target.projectId !== state.currentProjectId) {
      setPostCommitCatalogRecovery(null);
      return;
    }

    const payload: DatasetCatalogUpdateRequest = {
      study_name: recoveryStudyInput.trim() || null,
      version_name: recoveryVersionInput.trim() || null,
      crf_version: recoveryCrfInput.trim() || null,
      patient_id_column: recoveryPkInput.trim() || null,
      ...(target.attemptedCatalog.description !== undefined
        ? { description: target.attemptedCatalog.description }
        : {}),
    };

    setRetryingCatalog(true);
    setCatalogRecoveredNotice(null);
    try {
      const updated = await api.updateDatasetCatalog(target.datasetId, payload, target.projectId);
      if (state.currentProjectId !== target.projectId) {
        return;
      }
      setCreatedDataset(updated);
      setPostCommitCatalogRecovery(null);
      setCatalogRecoveredNotice('编目元数据已成功恢复并保存，已落库数据文件完好保留。');
      await Promise.all([refreshDatasets(), loadProjectTree()]);
    } catch (catalogErr) {
      const nextMsg =
        catalogErr instanceof Error ? catalogErr.message : 'Failed to update dataset catalog';
      setPostCommitCatalogRecovery({
        ...target,
        attemptedCatalog: payload,
        catalogError: nextMsg,
      });
    } finally {
      setRetryingCatalog(false);
    }
  };

  const handleOpenMetaEditor = () => {
    const targetDatasetId = createdDataset?.id ?? postCommitCatalogRecovery?.datasetId ?? null;
    const targetProjectId =
      createdDataset?.project_id ?? postCommitCatalogRecovery?.projectId ?? null;
    if (!targetDatasetId || targetProjectId !== state.currentProjectId) {
      return;
    }
    onUploadComplete();
    void viewDatasetMetadata(targetDatasetId);
    resetLocalModalState();
    onClose();
  };

  const handleRetryCleanup = async () => {
    if (!pendingCleanup || retryingCleanup) return;
    const target = pendingCleanup;
    if (
      target.ownedByUploadFlow !== true ||
      target.projectId !== state.currentProjectId ||
      !isOwnedTemporaryUploadShell(target.projectId, target.datasetId)
    ) {
      setPendingCleanup(null);
      return;
    }
    const token =
      getOwnedTemporaryUploadShellToken(target.projectId, target.datasetId) ??
      target.uploadCleanupToken ??
      null;

    setRetryingCleanup(true);
    setCleanupRecoveredNotice(null);
    try {
      if (token) {
        await api.deleteDataset(target.datasetId, target.projectId, {
          uploadCleanupToken: token,
        });
      } else {
        const latest = await api.getDataset(target.datasetId, target.projectId);
        if ((latest.file_count ?? 0) > 0 || (latest.files?.length ?? 0) > 0) {
          revokeOwnedTemporaryUploadShell(target.projectId, target.datasetId);
          setPendingCleanup(null);
          setCleanupRecoveredNotice(
            `数据集「${target.datasetName}」已完成数据落库提交，系统已自动保全该数据集且未执行删除。`
          );
          if (state.currentProjectId === target.projectId) {
            await Promise.all([refreshDatasets(), loadProjectTree()]);
          }
          return;
        }
        await api.deleteDataset(target.datasetId, target.projectId);
      }
      revokeOwnedTemporaryUploadShell(target.projectId, target.datasetId);
      setPendingCleanup(null);
      setError(target.primaryError);
      setCleanupRecoveredNotice(
        `已成功清理残留的临时数据集「${target.datasetName}」，请修正受试者主键列名后重新上传。`
      );
      if (state.currentProjectId === target.projectId) {
        await Promise.all([refreshDatasets(), loadProjectTree()]);
      }
    } catch (cleanupErr) {
      const status =
        cleanupErr && typeof cleanupErr === 'object' && 'status' in cleanupErr
          ? (cleanupErr as { status?: unknown }).status
          : undefined;
      const errCode =
        cleanupErr && typeof cleanupErr === 'object' && 'code' in cleanupErr
          ? (cleanupErr as { code?: unknown }).code
          : cleanupErr &&
              typeof cleanupErr === 'object' &&
              'details' in cleanupErr &&
              cleanupErr.details &&
              typeof cleanupErr.details === 'object' &&
              'code' in cleanupErr.details
            ? (cleanupErr.details as { code?: unknown }).code
            : undefined;
      if (status === 404) {
        revokeOwnedTemporaryUploadShell(target.projectId, target.datasetId);
        setPendingCleanup(null);
        setError(target.primaryError);
        setCleanupRecoveredNotice(
          `残留临时数据集「${target.datasetName}」已不存在（无需重复清理），请修正受试者主键列名后重新上传。`
        );
        if (state.currentProjectId === target.projectId) {
          await Promise.all([refreshDatasets(), loadProjectTree()]);
        }
      } else if (status === 409 && errCode === 'EPHEMERAL_UPLOAD_OWNERSHIP_REQUIRED') {
        revokeOwnedTemporaryUploadShell(target.projectId, target.datasetId);
        setPendingCleanup(null);
        setCleanupRecoveredNotice(
          `数据集「${target.datasetName}」已完成数据落库提交，系统已自动保全该数据集且未执行删除。`
        );
        if (state.currentProjectId === target.projectId) {
          await Promise.all([refreshDatasets(), loadProjectTree()]);
        }
      } else {
        const nextCleanupMsg =
          cleanupErr instanceof Error ? cleanupErr.message : 'Failed to delete temporary dataset';
        setPendingCleanup({
          ...target,
          cleanupError: nextCleanupMsg,
        });
        setError(
          `${target.primaryError}（清理失败警告：未能自动删除临时数据集「${target.datasetName}」[${target.datasetId}]：${nextCleanupMsg}。请重试清理后再上传。）`
        );
      }
    } finally {
      setRetryingCleanup(false);
    }
  };

  const handleClose = () => {
    projectEpochCoordinator.abortKeys(['datasetUpload']);
    if (
      step === 'preview' &&
      createdDataset &&
      createdDataset.project_id === state.currentProjectId
    ) {
      onUploadComplete();
    } else if (pendingCleanup && pendingCleanup.projectId === state.currentProjectId) {
      void refreshDatasets();
      void loadProjectTree();
    }
    resetLocalModalState();
    onClose();
  };

  const handleSetRelationship = () => {
    if (!createdDataset || createdDataset.project_id !== state.currentProjectId) {
      return;
    }
    setShowRelationModal(true);
  };

  const handleRelationComplete = () => {
    setShowRelationModal(false);
    if (createdDataset && createdDataset.project_id === state.currentProjectId) {
      onUploadComplete();
    }
    resetLocalModalState();
    onClose();
  };

  if (!isOpen) return null;

  return (
    <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50">
      <div className="bg-background rounded-xl shadow-2xl w-full max-w-2xl max-h-[90vh] flex flex-col">
        {/* Header */}
        <div className="flex items-center justify-between px-6 py-4 border-b border-border">
          <h2 className="text-lg font-semibold text-foreground">
            {step === 'input' && 'Upload Dataset'}
            {step === 'uploading' && 'Uploading...'}
            {step === 'preview' && 'Upload Complete'}
          </h2>
          <button
            onClick={handleClose}
            className="p-1.5 text-muted hover:text-foreground hover:bg-surface rounded-md transition-colors"
          >
            <X size={18} />
          </button>
        </div>

        {/* Content */}
        <div className="flex-1 overflow-y-auto p-6">
          {step === 'input' && (
            <div className="space-y-6">
              {/* Active Project Attribution Badge */}
              <div className="flex items-center justify-between px-3.5 py-2.5 rounded-lg bg-primary/5 border border-primary/20 text-xs">
                <div className="flex items-center gap-2 text-foreground">
                  <FolderOpen size={15} className="text-primary shrink-0" />
                  <span>当前归属课题项目：</span>
                  {activeProject ? (
                    <strong className="text-primary font-semibold">{activeProject.name}</strong>
                  ) : (
                    <span className="text-red-600 font-medium">未选择课题项目（请先新建或选择课题）</span>
                  )}
                </div>
              </div>

              {/* Dataset name */}
              <div>
                <label className="block text-sm font-medium text-foreground mb-2">
                  Dataset Name
                </label>
                <input
                  type="text"
                  data-testid="upload-dataset-name-input"
                  value={datasetName}
                  onChange={(e) => setDatasetName(e.target.value)}
                  placeholder="e.g., SYNTH_ADSL"
                  className="w-full h-10 px-3 bg-surface border border-border rounded-lg
                    placeholder:text-muted focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary/20"
                />
              </div>

              {/* Clinical Study & Lock Version Catalog Grid */}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 p-3.5 rounded-lg bg-surface/60 border border-border">
                <div>
                  <label className="block text-xs font-medium text-foreground mb-1.5">
                    Study ID <span className="text-muted">(研究编号，可选)</span>
                  </label>
                  <input
                    type="text"
                    data-testid="upload-study-name-input"
                    value={studyName}
                    onChange={(e) => setStudyName(e.target.value)}
                    placeholder="e.g., SYNTH-NSCLC-301"
                    className="w-full h-9 px-3 text-sm bg-background border border-border rounded-md
                      placeholder:text-muted focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary/20"
                  />
                </div>
                <div>
                  <label className="block text-xs font-medium text-foreground mb-1.5">
                    Lock Version / Cut <span className="text-muted">(锁库分期，可选)</span>
                  </label>
                  <input
                    type="text"
                    data-testid="upload-version-name-input"
                    value={versionName}
                    onChange={(e) => setVersionName(e.target.value)}
                    placeholder="e.g., IA1-Cut / Final-DBL"
                    className="w-full h-9 px-3 text-sm bg-background border border-border rounded-md
                      placeholder:text-muted focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary/20"
                  />
                </div>
                <div>
                  <label className="block text-xs font-medium text-foreground mb-1.5">
                    CRF Version <span className="text-muted">(CRF 版本，可选)</span>
                  </label>
                  <input
                    type="text"
                    data-testid="upload-crf-version-input"
                    value={crfVersion}
                    onChange={(e) => setCrfVersion(e.target.value)}
                    placeholder="e.g., CRF v1.0"
                    className="w-full h-9 px-3 text-sm bg-background border border-border rounded-md
                      placeholder:text-muted focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary/20"
                  />
                </div>
                <div>
                  <label className="block text-xs font-medium text-foreground mb-1.5">
                    Subject Primary Key <span className="text-muted">(单列主键，默认 SUBJID)</span>
                  </label>
                  <input
                    type="text"
                    data-testid="upload-patient-id-column-input"
                    value={patientIdColumn}
                    onChange={(e) => setPatientIdColumn(e.target.value)}
                    placeholder="SUBJID"
                    className="w-full h-9 px-3 text-sm font-mono bg-background border border-border rounded-md
                      placeholder:text-muted focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary/20"
                  />
                </div>
              </div>

              {/* Description */}
              <div>
                <label className="block text-sm font-medium text-foreground mb-2">
                  Description <span className="text-muted">(optional)</span>
                </label>
                <textarea
                  data-testid="upload-description-input"
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder="Brief description of this dataset..."
                  rows={2}
                  className="w-full px-3 py-2 bg-surface border border-border rounded-lg
                    placeholder:text-muted focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary/20 resize-none"
                />
              </div>

              {/* Drop zone */}
              <div
                onDrop={handleDrop}
                onDragOver={handleDragOver}
                onClick={() => fileInputRef.current?.click()}
                className="border-2 border-dashed border-border rounded-lg p-8
                  hover:border-primary/50 hover:bg-surface/50 transition-colors cursor-pointer"
              >
                <div className="flex flex-col items-center text-center">
                  <Upload size={32} className="text-muted mb-3" />
                  <p className="text-foreground font-medium">
                    Drop files here or click to browse
                  </p>
                  <p className="text-sm text-muted mt-1">
                    Supports CSV, Excel (.xlsx, .xls), CDISC SAS (.sas7bdat, .xpt), Parquet (.parquet), and Dataset-JSON v1.1 (.json, .ndjson) · up to 50 MB
                  </p>
                  <div className="mt-2.5 flex flex-wrap items-center justify-center gap-1.5">
                    {['CSV', 'Excel', 'SAS7BDAT', 'CDISC XPT', 'Parquet', 'Dataset-JSON v1.1'].map((badge) => (
                      <span
                        key={badge}
                        className="px-2 py-0.5 text-[11px] font-medium rounded bg-surface border border-border text-muted"
                      >
                        {badge}
                      </span>
                    ))}
                  </div>
                </div>
                <input
                  ref={fileInputRef}
                  data-testid="dataset-upload-file-input"
                  type="file"
                  multiple
                  accept={DATASET_UPLOAD_ACCEPT_ATTR}
                  onChange={(e) => handleFileSelect(e.target.files)}
                  className="hidden"
                />
              </div>

              {/* Error message */}
              {error && (
                <div
                  role="alert"
                  data-testid="upload-error-banner"
                  className="flex items-start gap-2 px-4 py-3 bg-error/10 text-error rounded-lg"
                >
                  <AlertCircle size={18} className="shrink-0 mt-0.5" />
                  <span className="text-sm break-words">{error}</span>
                </div>
              )}

              {/* Recoverable cleanup failure banner when temporary dataset deletion failed */}
              {pendingCleanup && (
                <div
                  role="status"
                  data-testid="upload-cleanup-recovery-banner"
                  className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 px-4 py-3 rounded-lg bg-amber-50 border border-amber-300 text-amber-900 text-xs"
                >
                  <div className="space-y-1">
                    <p className="font-semibold">
                      临时数据集「{pendingCleanup.datasetName}」（ID:{' '}
                      <code className="font-mono">{pendingCleanup.datasetId}</code>）清理未完成
                    </p>
                    <p className="text-amber-800">
                      失败原因：{pendingCleanup.cleanupError}。可点击右侧按钮重试删除，或修正主键后直接点击
                      Upload（系统会先清理残留项再重建，不会叠加半成品）。
                    </p>
                  </div>
                  <button
                    type="button"
                    data-testid="upload-retry-cleanup-btn"
                    disabled={retryingCleanup}
                    onClick={() => void handleRetryCleanup()}
                    className="shrink-0 inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-amber-800 text-white hover:bg-amber-900 disabled:opacity-50 font-medium transition-colors cursor-pointer"
                  >
                    <RotateCcw size={13} className={retryingCleanup ? 'animate-spin' : ''} />
                    <span>{retryingCleanup ? '清理中...' : '重试清理残留数据集'}</span>
                  </button>
                </div>
              )}

              {cleanupRecoveredNotice && !pendingCleanup && (
                <div
                  role="status"
                  data-testid="upload-cleanup-recovered-banner"
                  className="flex items-center gap-2 px-4 py-2.5 rounded-lg bg-emerald-50 border border-emerald-200 text-emerald-800 text-xs"
                >
                  <CheckCircle2 size={15} className="shrink-0" />
                  <span>{cleanupRecoveredNotice}</span>
                </div>
              )}

              {/* File list */}
              {files.length > 0 && (
                <div className="space-y-2">
                  <h4 className="text-sm font-medium text-foreground">
                    Selected Files ({files.length})
                  </h4>
                  <div className="space-y-2">
                    {files.map((f, idx) => (
                      <div
                        key={idx}
                        className="flex items-center justify-between px-3 py-2 bg-surface rounded-lg"
                      >
                        <div className="flex items-center gap-3">
                          <FileSpreadsheet size={18} className="text-primary" />
                          <div>
                            <div className="flex items-center gap-2">
                              <p className="text-sm text-foreground">{f.file.name}</p>
                              <span className="px-1.5 py-0.5 text-[10px] font-semibold uppercase rounded bg-primary/10 text-primary">
                                {formatDatasetFormatBadge(f.file.name)}
                              </span>
                            </div>
                            <p className="text-xs text-muted">{formatFileSize(f.file.size)}</p>
                          </div>
                        </div>
                        <button
                          onClick={() => removeFile(idx)}
                          className="p-1 text-muted hover:text-error rounded transition-colors"
                        >
                          <X size={16} />
                        </button>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}

          {step === 'uploading' && (
            <div className="flex flex-col items-center py-12">
              <Loader2 size={48} className="text-primary animate-spin mb-4" />
              <p className="text-foreground font-medium">Processing files...</p>
              <div className="w-64 h-2 bg-surface rounded-full mt-4 overflow-hidden">
                <div
                  className="h-full bg-primary rounded-full transition-all duration-300"
                  style={{ width: `${uploadProgress}%` }}
                />
              </div>
              <p className="text-sm text-muted mt-2">{Math.round(uploadProgress)}%</p>
            </div>
          )}

          {step === 'preview' && (
            <div className="space-y-4">
              {postCommitCatalogRecovery ? (
                <div
                  role="alert"
                  data-testid="upload-postcommit-catalog-recovery-banner"
                  className="p-4 rounded-lg bg-amber-50 border border-amber-300 text-amber-950 space-y-3"
                >
                  <div className="flex items-start gap-2.5">
                    <AlertCircle size={18} className="shrink-0 mt-0.5 text-amber-700" />
                    <div className="space-y-1 text-xs">
                      <p className="font-semibold text-sm text-amber-950">
                        数据文件已安全落库并锁定只读（未执行删除），但编目元数据更新失败
                      </p>
                      <p className="text-amber-900 break-words">
                        失败原因：{postCommitCatalogRecovery.catalogError}
                      </p>
                      <p className="text-amber-800">
                        系统已完整保留数据集「{postCommitCatalogRecovery.datasetName}」（ID:{' '}
                        <code className="font-mono">{postCommitCatalogRecovery.datasetId}</code>
                        ）。您可在下方直接修正并重试保存编目，或前往数据集详情面板继续编辑编目。
                      </p>
                    </div>
                  </div>

                  {postCommitCatalogRecovery.availableColumns.length > 0 && (
                    <div className="text-xs space-y-1">
                      <span className="text-amber-900 font-medium">
                        已解析表头列（点击可快速填入受试者主键）：
                      </span>
                      <div className="flex flex-wrap gap-1.5">
                        {postCommitCatalogRecovery.availableColumns.slice(0, 16).map((col) => (
                          <button
                            key={col}
                            type="button"
                            data-testid={`upload-postcommit-column-chip-${col}`}
                            onClick={() => setRecoveryPkInput(col)}
                            className={`px-2 py-0.5 rounded font-mono text-[11px] border transition-colors cursor-pointer ${
                              recoveryPkInput.trim() === col
                                ? 'bg-amber-800 text-white border-amber-900'
                                : 'bg-white text-amber-950 border-amber-300 hover:bg-amber-100'
                            }`}
                          >
                            {col}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 pt-1">
                    <div>
                      <label className="block text-[11px] font-medium text-amber-900 mb-1">
                        Study ID
                      </label>
                      <input
                        type="text"
                        data-testid="upload-postcommit-study-input"
                        value={recoveryStudyInput}
                        onChange={(e) => setRecoveryStudyInput(e.target.value)}
                        placeholder="e.g., SYNTH-NSCLC-301"
                        className="w-full h-8 px-2.5 text-xs bg-white text-gray-900 border border-amber-300 rounded focus:outline-none focus:border-amber-700"
                      />
                    </div>
                    <div>
                      <label className="block text-[11px] font-medium text-amber-900 mb-1">
                        Lock Version / Cut
                      </label>
                      <input
                        type="text"
                        data-testid="upload-postcommit-version-input"
                        value={recoveryVersionInput}
                        onChange={(e) => setRecoveryVersionInput(e.target.value)}
                        placeholder="e.g., IA1-Cut"
                        className="w-full h-8 px-2.5 text-xs bg-white text-gray-900 border border-amber-300 rounded focus:outline-none focus:border-amber-700"
                      />
                    </div>
                    <div>
                      <label className="block text-[11px] font-medium text-amber-900 mb-1">
                        CRF Version
                      </label>
                      <input
                        type="text"
                        data-testid="upload-postcommit-crf-input"
                        value={recoveryCrfInput}
                        onChange={(e) => setRecoveryCrfInput(e.target.value)}
                        placeholder="e.g., CRF v1.0"
                        className="w-full h-8 px-2.5 text-xs bg-white text-gray-900 border border-amber-300 rounded focus:outline-none focus:border-amber-700"
                      />
                    </div>
                    <div>
                      <label className="block text-[11px] font-medium text-amber-900 mb-1">
                        Subject Primary Key (单列主键)
                      </label>
                      <input
                        type="text"
                        list="upload-postcommit-pk-datalist"
                        data-testid="upload-postcommit-pk-input"
                        value={recoveryPkInput}
                        onChange={(e) => setRecoveryPkInput(e.target.value)}
                        placeholder="SUBJID"
                        className="w-full h-8 px-2.5 text-xs font-mono bg-white text-gray-900 border border-amber-300 rounded focus:outline-none focus:border-amber-700"
                      />
                      <datalist id="upload-postcommit-pk-datalist">
                        {postCommitCatalogRecovery.availableColumns.map((col) => (
                          <option key={col} value={col} />
                        ))}
                      </datalist>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
                    <button
                      type="button"
                      data-testid="upload-open-meta-editor-btn"
                      onClick={handleOpenMetaEditor}
                      className="px-3 py-1.5 rounded-md text-xs font-medium bg-white text-amber-950 border border-amber-400 hover:bg-amber-100 transition-colors cursor-pointer"
                    >
                      前往详情面板编辑编目
                    </button>
                    <button
                      type="button"
                      data-testid="upload-retry-catalog-btn"
                      disabled={retryingCatalog}
                      onClick={() => void handleRetryCatalogUpdate()}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium bg-amber-800 text-white hover:bg-amber-900 disabled:opacity-50 transition-colors cursor-pointer"
                    >
                      <RotateCcw size={13} className={retryingCatalog ? 'animate-spin' : ''} />
                      <span>{retryingCatalog ? '保存中...' : '重试保存编目'}</span>
                    </button>
                  </div>
                </div>
              ) : files.every((f) => f.uploaded?.parse_status === 'error') ? (
                <div
                  data-testid="upload-parse-error-summary"
                  className="flex items-center gap-2 text-amber-700 bg-amber-50 border border-amber-200 px-4 py-3 rounded-lg mb-4"
                >
                  <AlertCircle size={20} className="shrink-0" />
                  <span className="text-sm font-medium">
                    File stored with read-only lock, but tabular parsing encountered an error.
                  </span>
                </div>
              ) : (
                <div className="flex items-center gap-2 text-success mb-4">
                  <CheckCircle2 size={20} />
                  <span className="font-medium">Dataset uploaded successfully!</span>
                </div>
              )}

              {catalogRecoveredNotice && !postCommitCatalogRecovery && (
                <div
                  role="status"
                  data-testid="upload-postcommit-catalog-recovered-banner"
                  className="flex items-center gap-2 px-4 py-2.5 rounded-lg bg-emerald-50 border border-emerald-200 text-emerald-800 text-xs"
                >
                  <CheckCircle2 size={15} className="shrink-0" />
                  <span>{catalogRecoveredNotice}</span>
                </div>
              )}

              {createdDataset && (
                <div
                  data-testid="upload-catalog-summary"
                  className="px-3.5 py-2.5 rounded-lg bg-surface border border-border text-xs flex flex-wrap items-center gap-x-4 gap-y-1.5"
                >
                  <span>
                    <span className="text-muted">Study: </span>
                    <strong className="text-foreground">
                      {resolveCatalogStudyLabel(createdDataset.study_name)}
                    </strong>
                  </span>
                  <span>
                    <span className="text-muted">Lock Version: </span>
                    <strong className="text-foreground">
                      {resolveCatalogVersionLabel(createdDataset.version_name)}
                    </strong>
                  </span>
                  {createdDataset.crf_version && (
                    <span>
                      <span className="text-muted">CRF: </span>
                      <strong className="text-foreground">{createdDataset.crf_version}</strong>
                    </span>
                  )}
                  {createdDataset.patient_id_column && (
                    <span>
                      <span className="text-muted">Subject PK: </span>
                      <code className="font-mono font-semibold text-primary">
                        {createdDataset.patient_id_column}
                      </code>
                    </span>
                  )}
                </div>
              )}

              {files.map((f, idx) => (
                <div key={idx}>
                  {f.uploaded?.parse_status === 'parsed' &&
                    f.columns &&
                    typeof f.uploaded.row_count === 'number' && (
                      <TablePreview
                        fileName={f.file.name}
                        rowCount={f.uploaded.row_count}
                        columnCount={f.uploaded.column_count || 0}
                        columns={f.columns}
                      />
                    )}
                  {f.uploaded?.parse_status === 'error' && (
                    <div
                      role="alert"
                      data-testid="upload-file-parse-error"
                      className="flex items-start gap-2.5 px-4 py-3 bg-error/10 border border-error/20 text-error rounded-lg"
                    >
                      <AlertCircle size={18} className="shrink-0 mt-0.5" />
                      <div className="text-sm">
                        <div className="font-medium flex items-center gap-2">
                          <span>{f.file.name}</span>
                          <span className="px-1.5 py-0.5 text-[10px] uppercase rounded bg-error/15">
                            {formatDatasetFormatBadge(f.file.name)}
                          </span>
                        </div>
                        <p className="text-xs mt-1 opacity-90">
                          {f.uploaded.parse_error || 'Failed to parse dataset file structure.'}
                        </p>
                      </div>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex justify-end gap-3 px-6 py-4 border-t border-border">
          {step === 'input' && (
            <>
              <button
                onClick={handleClose}
                className="px-4 py-2 text-sm font-medium text-muted hover:text-foreground
                  hover:bg-surface rounded-lg transition-colors"
              >
                Cancel
              </button>
              <button
                data-testid="upload-submit-btn"
                onClick={handleUpload}
                disabled={!state.currentProjectId || !datasetName.trim() || files.length === 0}
                className="px-4 py-2 text-sm font-medium text-white bg-primary
                  hover:bg-primary/90 rounded-lg transition-colors
                  disabled:opacity-50 disabled:cursor-not-allowed"
              >
                Upload
              </button>
            </>
          )}
          {step === 'preview' && (
            <>
              <button
                onClick={handleClose}
                className="px-4 py-2 text-sm font-medium text-muted hover:text-foreground
                  hover:bg-surface rounded-lg transition-colors"
              >
                Skip
              </button>
              <button
                onClick={handleSetRelationship}
                className="px-4 py-2 text-sm font-medium text-white bg-primary
                  hover:bg-primary/90 rounded-lg transition-colors"
              >
                Set Relationship
              </button>
            </>
          )}
        </div>
      </div>

      {/* Dataset Relation Modal */}
      <DatasetRelationModal
        isOpen={showRelationModal}
        onClose={() => setShowRelationModal(false)}
        onComplete={handleRelationComplete}
        dataset={createdDataset}
        allDatasets={state.datasets}
      />
    </div>
  );
}
