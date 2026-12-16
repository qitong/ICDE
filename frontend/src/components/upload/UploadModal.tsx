import React, { useState, useRef, useCallback, useEffect } from 'react';
import { X, Upload, FileSpreadsheet, AlertCircle, CheckCircle2, Loader2, FolderOpen } from 'lucide-react';
import { api } from '../../services/api';
import { TablePreview } from './TablePreview';
import { DatasetRelationModal } from '../modals';
import { useApp } from '../../contexts/AppContext';
import {
  DATASET_UPLOAD_ACCEPT_ATTR,
  formatDatasetFormatBadge,
  isAllowedDatasetUploadFilename,
} from '../../utils/datasetPreviewPagination';
import { runDatasetUploadFlow, type UploadFileDraft } from '../../utils/workspaceAsyncFlows';
import type { Dataset } from '../../types';

interface UploadModalProps {
  isOpen: boolean;
  onClose: () => void;
  onUploadComplete: () => void;
}

type FileWithPreview = UploadFileDraft<File>;

type UploadStep = 'input' | 'uploading' | 'preview';

export function UploadModal({ isOpen, onClose, onUploadComplete }: UploadModalProps) {
  const { state, projectEpochCoordinator } = useApp();
  const [step, setStep] = useState<UploadStep>('input');
  const [datasetName, setDatasetName] = useState('');
  const [description, setDescription] = useState('');
  const [files, setFiles] = useState<FileWithPreview[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [uploadProgress, setUploadProgress] = useState(0);
  const [createdDataset, setCreatedDataset] = useState<Dataset | null>(null);
  const [showRelationModal, setShowRelationModal] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const activeProject = state.projects.find((p) => p.id === state.currentProjectId);

  const resetLocalModalState = useCallback(() => {
    setStep('input');
    setDatasetName('');
    setDescription('');
    setFiles([]);
    setError(null);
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
    await runDatasetUploadFlow({
      activeProjectId: state.currentProjectId,
      datasetName,
      description,
      files,
      coordinator: projectEpochCoordinator,
      api,
      onStep: setStep,
      onProgress: setUploadProgress,
      onError: setError,
      onPreviewReady: ({ dataset, files: updatedFiles }) => {
        setCreatedDataset(dataset);
        setFiles(updatedFiles);
      },
    });
  };

  const handleClose = () => {
    projectEpochCoordinator.abortKeys(['datasetUpload']);
    if (
      step === 'preview' &&
      createdDataset &&
      createdDataset.project_id === state.currentProjectId
    ) {
      onUploadComplete();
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
                  value={datasetName}
                  onChange={(e) => setDatasetName(e.target.value)}
                  placeholder="e.g., Study ABC-123 Data"
                  className="w-full h-10 px-3 bg-surface border border-border rounded-lg
                    placeholder:text-muted focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary/20"
                />
              </div>

              {/* Description */}
              <div>
                <label className="block text-sm font-medium text-foreground mb-2">
                  Description <span className="text-muted">(optional)</span>
                </label>
                <textarea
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
                    Supports CSV, Excel (.xlsx, .xls), CDISC SAS (.sas7bdat, .xpt), and Parquet (.parquet) · up to 50 MB
                  </p>
                  <div className="mt-2.5 flex flex-wrap items-center justify-center gap-1.5">
                    {['CSV', 'Excel', 'SAS7BDAT', 'CDISC XPT', 'Parquet'].map((badge) => (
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
                <div className="flex items-center gap-2 px-4 py-3 bg-error/10 text-error rounded-lg">
                  <AlertCircle size={18} />
                  <span className="text-sm">{error}</span>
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
              {files.every((f) => f.uploaded?.parse_status === 'error') ? (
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
                <div className="flex items-center gap-2 text-success mb-6">
                  <CheckCircle2 size={20} />
                  <span className="font-medium">Dataset uploaded successfully!</span>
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
