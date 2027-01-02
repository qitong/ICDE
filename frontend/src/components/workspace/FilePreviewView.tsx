import {
  AlertCircle,
  ChevronLeft,
  ChevronRight,
  ChevronsLeft,
  ChevronsRight,
  Download,
  File,
  FileSpreadsheet,
  FileText,
  Loader2,
  RefreshCw,
  Search,
  X,
} from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useApp } from '../../contexts/AppContext';
import { api } from '../../services/api';
import {
  clampPreviewPageSize,
  computePaginationSummary,
  DatasetPreviewRequestGuard,
  DEFAULT_PREVIEW_PAGE_SIZE,
  filterPreviewColumns,
  formatDatasetFormatBadge,
  getPreviewRows,
  PREVIEW_PAGE_SIZE_OPTIONS,
  PREVIEW_COLUMN_WIDTH,
  PREVIEW_ROW_HEIGHT,
  previewViewportWindow,
  runPaginatedPreviewLoadFlow,
  triggerBrowserBlobDownload,
} from '../../utils/datasetPreviewPagination';
import { isTabularFileType } from '../../utils/variablesCodebook';
import { isAbortError } from '../../utils/workspaceState';

export function FilePreviewView() {
  const { state, dispatch, viewFile, projectEpochCoordinator } = useApp();
  const { selectedFilePreview, filePreviewData, filePreviewLoading, currentProjectId } = state;

  const guardRef = useRef<DatasetPreviewRequestGuard | null>(null);
  if (guardRef.current === null) {
    guardRef.current = new DatasetPreviewRequestGuard();
  }

  const [pageLoading, setPageLoading] = useState(false);
  const [pageError, setPageError] = useState<string | null>(null);
  const failedPageRef = useRef<{ offset: number; limit: number } | null>(null);
  const [pageSize, setPageSize] = useState<number>(DEFAULT_PREVIEW_PAGE_SIZE);
  const [columnQuery, setColumnQuery] = useState('');
  const [debouncedColumnQuery, setDebouncedColumnQuery] = useState('');
  const [viewport, setViewport] = useState({ scrollTop: 0, scrollLeft: 0, width: 900, height: 560 });
  const viewportRef = useRef<HTMLDivElement | null>(null);
  const [isReparsing, setIsReparsing] = useState(false);
  const [isDownloading, setIsDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const downloadGenRef = useRef(0);

  const activeDatasetId = selectedFilePreview?.datasetId ?? null;
  const activeFileId = selectedFilePreview?.fileId ?? null;

  useEffect(() => {
    downloadGenRef.current += 1;
    const nextScope =
      currentProjectId && activeDatasetId
        ? {
            projectId: currentProjectId,
            datasetId: activeDatasetId,
            fileId: activeFileId ?? undefined,
          }
        : null;
    guardRef.current?.resetForTargetChange(nextScope);
    setPageLoading(false);
    setPageError(null);
    failedPageRef.current = null;
    setColumnQuery('');
    setDebouncedColumnQuery('');
    if (viewportRef.current) {
      viewportRef.current.scrollTop = 0;
      viewportRef.current.scrollLeft = 0;
    }
    setViewport((current) => ({ ...current, scrollTop: 0, scrollLeft: 0 }));
    setIsDownloading(false);
    setDownloadError(null);
  }, [currentProjectId, activeDatasetId, activeFileId]);

  useEffect(() => {
    if (typeof filePreviewData?.limit === 'number' && filePreviewData.limit >= 1) {
      setPageSize(clampPreviewPageSize(filePreviewData.limit));
    }
  }, [filePreviewData?.limit, filePreviewData?.file_id]);

  useEffect(() => {
    const guard = guardRef.current;
    return () => {
      guard?.cancelActive();
    };
  }, []);

  useEffect(() => {
    const element = viewportRef.current;
    if (!element) return;
    const measure = () => setViewport((current) => ({
      ...current, width: element.clientWidth || 900, height: element.clientHeight || 560,
    }));
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [filePreviewLoading, selectedFilePreview?.fileId]);

  useEffect(() => {
    const commitQuery = () => {
      if (viewportRef.current) {
        viewportRef.current.scrollLeft = 0;
        viewportRef.current.scrollTop = 0;
      }
      setViewport((current) => ({ ...current, scrollLeft: 0, scrollTop: 0 }));
      setDebouncedColumnQuery(columnQuery);
    };
    if (!columnQuery) {
      commitQuery();
      return;
    }
    const timer = window.setTimeout(commitQuery, 150);
    return () => window.clearTimeout(timer);
  }, [columnQuery]);

  const isParquetPreview = selectedFilePreview?.fileType.toLowerCase() === 'parquet';
  const datasetJSON = filePreviewData?.dataset_json_metadata;
  const visibleColumns = useMemo(() => {
    if (!filePreviewData) return [];
    return filterPreviewColumns(
      filePreviewData.all_columns?.length ? filePreviewData.all_columns : filePreviewData.columns || [],
      filePreviewData.column_labels,
      isParquetPreview ? debouncedColumnQuery : columnQuery,
      Boolean(datasetJSON)
    );
  }, [columnQuery, datasetJSON, debouncedColumnQuery, filePreviewData, isParquetPreview]);

  const currentWindow = previewViewportWindow({
    rowCount: getPreviewRows(filePreviewData).length,
    columnCount: visibleColumns.length,
    ...viewport,
  });

  const handleFetchPage = useCallback(
    async (nextOffset: number, nextLimit: number, resetRows = false) => {
      if (!selectedFilePreview || !currentProjectId || !guardRef.current) {
        return;
      }
      const clampedLimit = clampPreviewPageSize(nextLimit);
      if (resetRows) {
        if (viewportRef.current) viewportRef.current.scrollTop = 0;
        setViewport((current) => ({ ...current, scrollTop: 0 }));
      }
      const projectedColumns = isParquetPreview
        ? visibleColumns.slice(currentWindow.columnStart, currentWindow.columnEnd).map((column) => column.code)
        : undefined;
      setPageSize(clampedLimit);
      setPageError(null);

      await runPaginatedPreviewLoadFlow({
        guard: guardRef.current,
        scope: {
          projectId: currentProjectId,
          datasetId: selectedFilePreview.datasetId,
          fileId: selectedFilePreview.fileId,
        },
        offset: nextOffset,
        limit: clampedLimit,
        columnFilter: isParquetPreview ? debouncedColumnQuery : undefined,
        projectedColumns: projectedColumns?.length ? projectedColumns : undefined,
        coordinator: projectEpochCoordinator,
        fetchPreview: (scope, query, signal) =>
          api.getDatasetPreview(
            scope.datasetId,
            scope.projectId,
            {
              fileId: scope.fileId,
              offset: query.offset,
              limit: query.limit,
              columnFilter: query.columnFilter,
              projectedColumns: query.projectedColumns,
            },
            signal
          ),
        onLoadingChange: setPageLoading,
        onSuccess: (preview) => {
          failedPageRef.current = null;
          dispatch({ type: 'SET_FILE_PREVIEW_DATA', payload: preview });
        },
        onError: (msg) => {
          failedPageRef.current = { offset: nextOffset, limit: clampedLimit };
          setPageError(msg);
        },
      });
    },
    [currentProjectId, currentWindow.columnEnd, currentWindow.columnStart, debouncedColumnQuery, dispatch, isParquetPreview, projectEpochCoordinator, selectedFilePreview, visibleColumns]
  );

  useEffect(() => {
    if (!isParquetPreview || !filePreviewData || !selectedFilePreview ||
        filePreviewData.file_id !== selectedFilePreview.fileId || !visibleColumns.length) return;
    const needed = visibleColumns.slice(currentWindow.columnStart, currentWindow.columnEnd).map((col) => col.code);
    const available = new Set(filePreviewData.columns.map((col) => col.name));
    if (!filePreviewData.metadata_only && needed.every((name) => available.has(name))) return;
    const timer = window.setTimeout(() => {
      void handleFetchPage(filePreviewData.offset || 0, filePreviewData.limit || pageSize);
    }, 100);
    return () => window.clearTimeout(timer);
  }, [currentWindow.columnStart, currentWindow.columnEnd, filePreviewData, handleFetchPage, isParquetPreview, pageSize, selectedFilePreview, visibleColumns]);

  const handleDownloadRaw = useCallback(async () => {
    if (!selectedFilePreview || !currentProjectId || isDownloading) {
      return;
    }
    const gen = ++downloadGenRef.current;
    const capturedEpoch = projectEpochCoordinator.currentEpoch;
    const targetProjectId = currentProjectId;
    const targetDatasetId = selectedFilePreview.datasetId;
    const targetFileId = selectedFilePreview.fileId;
    const targetFileName = selectedFilePreview.fileName;

    setIsDownloading(true);
    setDownloadError(null);

    try {
      const result = await api.downloadDatasetFile(targetDatasetId, targetProjectId, {
        fileId: targetFileId,
        fallbackFilename: targetFileName,
      });
      if (
        downloadGenRef.current !== gen ||
        projectEpochCoordinator.currentEpoch !== capturedEpoch ||
        projectEpochCoordinator.currentProjectId !== targetProjectId
      ) {
        return;
      }
      triggerBrowserBlobDownload(result.blob, result.filename);
    } catch (err) {
      if (
        downloadGenRef.current !== gen ||
        projectEpochCoordinator.currentEpoch !== capturedEpoch ||
        isAbortError(err)
      ) {
        return;
      }
      setDownloadError(
        err instanceof Error && err.message.trim()
          ? err.message.trim()
          : 'Failed to download raw dataset file'
      );
    } finally {
      if (downloadGenRef.current === gen) {
        setIsDownloading(false);
      }
    }
  }, [currentProjectId, isDownloading, projectEpochCoordinator, selectedFilePreview]);

  const handleReparse = async () => {
    if (!selectedFilePreview || !currentProjectId) return;

    setIsReparsing(true);
    setPageError(null);
    try {
      await api.reparseFile(
        selectedFilePreview.datasetId,
        selectedFilePreview.fileId,
        currentProjectId
      );
      await viewFile(
        selectedFilePreview.datasetId,
        selectedFilePreview.fileId,
        selectedFilePreview.fileName,
        selectedFilePreview.fileType
      );
    } catch (error) {
      setPageError(error instanceof Error ? error.message : 'Failed to reparse file');
    } finally {
      setIsReparsing(false);
    }
  };

  // Empty state when no file is selected
  if (!selectedFilePreview) {
    return (
      <div className="h-full flex flex-col items-center justify-center bg-surface text-center p-8">
        <div className="w-16 h-16 rounded-full bg-gray-100 flex items-center justify-center mb-4">
          <File className="w-8 h-8 text-muted" />
        </div>
        <h3 className="text-lg font-semibold text-primary mb-2">No File Selected</h3>
        <p className="text-muted text-sm max-w-md">
          Select a file from the sidebar to view its contents.
        </p>
      </div>
    );
  }

  const { fileName, fileType } = selectedFilePreview;
  const isTabular = isTabularFileType(fileType);
  const formatBadge = formatDatasetFormatBadge(fileType || fileName);

  const getFileIcon = () => {
    const type = fileType.toLowerCase();
    if (isTabularFileType(type)) {
      return <FileSpreadsheet size={18} className="text-green-600" />;
    }
    if (['md', 'txt'].includes(type)) {
      return <FileText size={18} className="text-blue-500" />;
    }
    if (type === 'pdf') {
      return <File size={18} className="text-red-500" />;
    }
    return <File size={18} className="text-gray-500" />;
  };

  // Initial loading state
  if (filePreviewLoading) {
    return (
      <div className="h-full flex flex-col bg-background">
        <div className="flex-shrink-0 bg-surface border-b border-border px-4 py-3">
          <div className="flex items-center gap-2">
            {getFileIcon()}
            <span className="text-sm font-medium text-foreground">{fileName}</span>
            <span className="text-xs text-muted px-2 py-0.5 bg-gray-100 rounded font-medium">
              {formatBadge}
            </span>
          </div>
        </div>

        <div className="flex-1 flex items-center justify-center">
          <div className="flex flex-col items-center gap-3">
            <Loader2 className="w-8 h-8 text-primary animate-spin" />
            <span className="text-sm text-muted">Loading file preview...</span>
          </div>
        </div>
      </div>
    );
  }

  // Non-tabular file types
  if (!isTabular) {
    return (
      <div className="h-full flex flex-col bg-background">
        <div className="flex-shrink-0 bg-surface border-b border-border px-4 py-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              {getFileIcon()}
              <span className="text-sm font-medium text-foreground">{fileName}</span>
              <span className="text-xs text-muted px-2 py-0.5 bg-gray-100 rounded font-medium">
                {formatBadge}
              </span>
            </div>
            <button
              type="button"
              data-testid="preview-download-raw-btn"
              disabled={!currentProjectId || isDownloading}
              onClick={() => {
                void handleDownloadRaw();
              }}
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs text-muted hover:text-foreground hover:bg-gray-100 rounded transition-colors disabled:opacity-50"
              title="Download original file"
            >
              {isDownloading ? <Loader2 size={14} className="animate-spin" /> : <Download size={14} />}
              Download
            </button>
          </div>
        </div>

        <div className="flex-1 flex flex-col items-center justify-center p-8 text-center">
          <div className="w-20 h-20 rounded-full bg-gray-100 flex items-center justify-center mb-4">
            {fileType.toLowerCase() === 'pdf' ? (
              <File className="w-10 h-10 text-red-500" />
            ) : fileType.toLowerCase() === 'md' ? (
              <FileText className="w-10 h-10 text-blue-500" />
            ) : (
              <File className="w-10 h-10 text-gray-400" />
            )}
          </div>
          <h3 className="text-lg font-semibold text-foreground mb-2">
            Preview not available
          </h3>
          <p className="text-muted text-sm max-w-md mb-4">
            {`File type "${fileType}" cannot be previewed as a table. You can download the original file directly.`}
          </p>
          <button
            type="button"
            disabled={!currentProjectId || isDownloading}
            onClick={() => {
              void handleDownloadRaw();
            }}
            className="flex items-center gap-2 px-4 py-2 bg-primary text-white text-sm rounded hover:bg-primary/90 transition-colors disabled:opacity-50"
          >
            {isDownloading ? <Loader2 size={16} className="animate-spin" /> : <Download size={16} />}
            Download File
          </button>
        </div>
      </div>
    );
  }

  // Corrupted / unparseable tabular file (`parse_status === 'error'`) or missing preview data
  if (!filePreviewData || filePreviewData.parse_status === 'error') {
    const parseErrDetail =
      filePreviewData?.parse_error ||
      pageError ||
      'There was an error parsing the dataset file structure.';

    return (
      <div className="h-full flex flex-col bg-background">
        <div className="flex-shrink-0 bg-surface border-b border-border px-4 py-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              {getFileIcon()}
              <span className="text-sm font-medium text-foreground">{fileName}</span>
              <span className="text-xs text-muted px-2 py-0.5 bg-gray-100 rounded font-medium">
                {formatBadge}
              </span>
              {filePreviewData?.parse_status === 'error' && (
                <span className="text-[11px] font-medium px-2 py-0.5 rounded bg-red-100 text-red-700">
                  Parse Error
                </span>
              )}
            </div>
            <button
              type="button"
              data-testid="preview-download-raw-btn"
              disabled={!currentProjectId || isDownloading}
              onClick={() => {
                void handleDownloadRaw();
              }}
              className="flex items-center gap-1.5 px-2.5 py-1.5 text-xs text-muted hover:text-foreground hover:bg-gray-100 rounded transition-colors disabled:opacity-50"
              title="Download original raw file"
            >
              {isDownloading ? <Loader2 size={14} className="animate-spin" /> : <Download size={14} />}
              Download
            </button>
          </div>
        </div>

        <div className="flex-1 flex flex-col items-center justify-center p-8 text-center">
          <div
            role="alert"
            data-testid="file-preview-parse-error-banner"
            className="max-w-lg w-full rounded-xl border border-red-200 bg-red-50/70 p-6 text-center"
          >
            <div className="w-12 h-12 mx-auto rounded-full bg-red-100 flex items-center justify-center mb-3">
              <AlertCircle className="w-6 h-6 text-red-600" />
            </div>
            <h3 className="text-base font-semibold text-red-900 mb-1.5">
              Unable to Parse Tabular Dataset File
            </h3>
            <p className="text-red-800 text-xs leading-relaxed mb-4 break-words">
              {parseErrDetail}
            </p>
            {downloadError && (
              <p className="text-xs text-red-700 mb-3">{downloadError}</p>
            )}
            <div className="flex items-center justify-center gap-3">
              <button
                type="button"
                onClick={() => {
                  void handleReparse();
                }}
                disabled={isReparsing}
                className="flex items-center gap-1.5 px-3.5 py-1.5 bg-primary text-white text-xs font-medium rounded-lg hover:bg-primary/90 transition-colors disabled:opacity-50"
              >
                {isReparsing ? (
                  <>
                    <Loader2 size={14} className="animate-spin" />
                    Re-parsing...
                  </>
                ) : (
                  <>
                    <RefreshCw size={14} />
                    Retry Re-parse
                  </>
                )}
              </button>
              <button
                type="button"
                disabled={!currentProjectId || isDownloading}
                onClick={() => {
                  void handleDownloadRaw();
                }}
                className="flex items-center gap-1.5 px-3.5 py-1.5 bg-white border border-border text-foreground text-xs font-medium rounded-lg hover:bg-surface transition-colors disabled:opacity-50"
              >
                {isDownloading ? <Loader2 size={14} className="animate-spin" /> : <Download size={14} />}
                Download Raw File
              </button>
            </div>
          </div>
        </div>
      </div>
    );
  }

  const rows = getPreviewRows(filePreviewData);
  const totalRows =
    typeof filePreviewData.total_rows === 'number'
      ? filePreviewData.total_rows
      : filePreviewData.row_count;
  const totalColumns =
    typeof filePreviewData.total_columns === 'number' && filePreviewData.total_columns > 0
      ? filePreviewData.total_columns
      : filePreviewData.column_count;
  const activeOffset = typeof filePreviewData.offset === 'number' ? filePreviewData.offset : 0;
  const activeLimit = clampPreviewPageSize(
    typeof filePreviewData.limit === 'number' ? filePreviewData.limit : pageSize
  );

  const pagination = computePaginationSummary({
    totalRows,
    offset: activeOffset,
    limit: activeLimit,
    returnedRowCount: rows.length,
    hasMore: filePreviewData.has_more,
  });

  const labeledColumnCount = visibleColumns.filter((c) => c.hasLabel).length;
  const displayWindow = isParquetPreview ? currentWindow : {
    rowStart: 0, rowEnd: rows.length, columnStart: 0, columnEnd: visibleColumns.length,
  };
  const renderedColumns = visibleColumns.slice(displayWindow.columnStart, displayWindow.columnEnd);
  const renderedRows = rows.slice(displayWindow.rowStart, displayWindow.rowEnd);
  const leftSpacer = displayWindow.columnStart * PREVIEW_COLUMN_WIDTH;
  const rightSpacer = (visibleColumns.length - displayWindow.columnEnd) * PREVIEW_COLUMN_WIDTH;

  return (
    <div className="h-full flex flex-col bg-background overflow-hidden">
      {/* File header & column search toolbar */}
      <div className="flex-shrink-0 bg-surface border-b border-border px-4 py-2.5 space-y-2">
        <div className="flex items-center justify-between gap-3 flex-wrap">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="flex items-center gap-2 min-w-0">
              {getFileIcon()}
              <span className="text-sm font-medium text-foreground truncate">{fileName}</span>
            </div>
            <span className="text-xs text-muted px-2 py-0.5 bg-gray-100 rounded font-medium shrink-0">
              {formatBadge}
            </span>
            <span className="text-xs text-muted shrink-0">
              {totalRows.toLocaleString('en-US')} rows &times; {totalColumns} columns
            </span>
            {labeledColumnCount > 0 && (
              <span
                data-testid="preview-cdisc-label-badge"
                className="text-[11px] font-medium px-2 py-0.5 rounded bg-emerald-50 text-emerald-700 border border-emerald-200 shrink-0"
              >
                CDISC Labels ({labeledColumnCount})
              </span>
            )}
          </div>

          <div className="flex items-center gap-2 shrink-0">
            {/* Column code / CDISC label quick filter */}
            <div className="relative flex items-center">
              <Search size={13} className="absolute left-2.5 text-muted pointer-events-none" />
              <input
                type="text"
                value={columnQuery}
                onChange={(e) => setColumnQuery(e.target.value)}
                data-testid="preview-column-filter-input"
                placeholder="Filter columns or labels..."
                className="h-7 pl-7 pr-6 w-48 text-xs bg-background border border-border rounded-md placeholder:text-muted focus:outline-none focus:border-primary"
              />
              {columnQuery && (
                <button
                  type="button"
                  aria-label="Clear column filter"
                  onClick={() => setColumnQuery('')}
                  className="absolute right-1.5 text-muted hover:text-foreground"
                >
                  <X size={12} />
                </button>
              )}
            </div>

            {columnQuery.trim() && (
              <span className="text-[11px] text-muted">
                {visibleColumns.length}/{filePreviewData.all_columns?.length || filePreviewData.columns.length} cols
              </span>
            )}

            <button
              type="button"
              data-testid="preview-download-raw-btn"
              disabled={!currentProjectId || isDownloading}
              onClick={() => {
                void handleDownloadRaw();
              }}
              className="flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium text-foreground bg-background border border-border hover:bg-gray-100 rounded-md transition-colors disabled:opacity-50"
              title="Download original raw dataset file"
            >
              {isDownloading ? <Loader2 size={13} className="animate-spin" /> : <Download size={13} />}
              <span>{isDownloading ? 'Downloading...' : 'Download'}</span>
            </button>
          </div>
        </div>

        {(pageError || downloadError) && (
          <div
            role="alert"
            data-testid="preview-inline-error"
            className="flex items-center justify-between gap-2 px-3 py-1.5 rounded bg-red-50 border border-red-200 text-xs text-red-700"
          >
            <div className="flex items-center gap-1.5 min-w-0">
              <AlertCircle size={13} className="shrink-0" />
              <span className="truncate">{pageError || downloadError}</span>
            </div>
            <button
              type="button"
              aria-label={pageError ? 'Retry preview page' : 'Dismiss preview error'}
              onClick={() => pageError
                ? void handleFetchPage(failedPageRef.current?.offset ?? filePreviewData.offset ?? 0,
                    failedPageRef.current?.limit ?? filePreviewData.limit ?? pageSize)
                : setDownloadError(null)}
              className="text-red-500 hover:text-red-800"
            >
              {pageError ? <RefreshCw size={12} /> : <X size={12} />}
            </button>
          </div>
        )}
      </div>

      {datasetJSON && (
        <details open className="shrink-0 border-b border-border bg-surface px-4 py-2 text-xs">
          <summary className="cursor-pointer font-medium">{datasetJSON.name} · Dataset-JSON {datasetJSON.datasetJSONVersion}</summary>
          <div className="mt-1 whitespace-pre-wrap break-all text-foreground">{datasetJSON.label}</div>
          <dl className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-muted">
            <div><dt className="inline font-medium">Item Group OID </dt><dd className="inline">{datasetJSON.itemGroupOID}</dd></div>
            <div><dt className="inline font-medium">Records </dt><dd className="inline">{datasetJSON.records}</dd></div>
            {datasetJSON.studyOID && <div><dt className="inline font-medium">Study OID </dt><dd className="inline">{datasetJSON.studyOID}</dd></div>}
            {datasetJSON.sourceSystem && (
              <div><dt className="inline font-medium">Source system </dt>
                <dd className="inline">{datasetJSON.sourceSystem.name} ({datasetJSON.sourceSystem.version})</dd>
              </div>
            )}
          </dl>
          <p className="mt-1 text-muted">Preview preserves decimal values. Statistical summaries use float64 precision.</p>
        </details>
      )}

      {/* Table content */}
      <div
        ref={viewportRef}
        data-testid="preview-viewport"
        className="flex-1 overflow-auto relative"
        onScroll={(event) => {
          const element = event.currentTarget;
          setViewport((current) => ({
            ...current, scrollTop: element.scrollTop, scrollLeft: element.scrollLeft,
            width: element.clientWidth || 900, height: element.clientHeight || 560,
          }));
        }}
      >
        {pageLoading && (
          <div
            data-testid="preview-page-loading-indicator"
            className="sticky top-0 left-0 right-0 z-20 flex items-center justify-center gap-1.5 py-1 bg-primary/10 text-primary text-xs font-medium border-b border-primary/20"
          >
            <Loader2 size={12} className="animate-spin" />
            <span>Loading page...</span>
          </div>
        )}

        {visibleColumns.length === 0 ? (
          <div className="h-48 flex flex-col items-center justify-center text-xs text-muted p-6">
            <p>No columns match &ldquo;{columnQuery}&rdquo;.</p>
          </div>
        ) : (
          <table className="text-sm border-collapse" style={{ width: visibleColumns.length * PREVIEW_COLUMN_WIDTH + 56, tableLayout: 'fixed' }}>
            <thead className="sticky top-0 z-10">
              <tr className="bg-gray-100">
                <th style={{ width: 56 }} className="px-3 py-2 text-left text-xs font-medium text-gray-500 border-b border-r border-gray-200 bg-gray-50">
                  #
                </th>
                {leftSpacer > 0 && <th aria-hidden="true" style={{ width: leftSpacer }} />}
                {renderedColumns.map((colMeta) => (
                  <th
                    key={colMeta.code}
                    style={{ width: PREVIEW_COLUMN_WIDTH }}
                    data-testid={`preview-col-header-${colMeta.code}`}
                    className="px-3 py-2 text-left text-xs font-medium text-gray-700 border-b border-r border-gray-200 bg-gray-100 whitespace-nowrap align-top"
                    title={
                      colMeta.hasLabel
                        ? `${colMeta.code} — ${colMeta.label} (${colMeta.dataType}, ${colMeta.nonNullCount} non-null, ${colMeta.uniqueCount} unique)`
                        : `${colMeta.code} (${colMeta.dataType}, ${colMeta.nonNullCount} non-null, ${colMeta.uniqueCount} unique)`
                    }
                  >
                    <div className="flex flex-col gap-0.5">
                      <div className="flex items-center gap-1.5">
                        <span
                          data-testid={`preview-col-code-${colMeta.code}`}
                          className={`font-semibold font-mono text-gray-900 ${datasetJSON ? 'whitespace-normal break-all' : ''}`}
                        >
                          {colMeta.code}
                        </span>
                        <span className="font-normal text-gray-400 text-[10px] px-1 py-0.2 bg-white/80 rounded border border-gray-200">
                          {colMeta.dataType}
                        </span>
                        {colMeta.column.key_sequence != null && (
                          <span className="text-primary text-[10px]" title="Dataset-JSON key sequence">
                            Key {colMeta.column.key_sequence}
                          </span>
                        )}
                      </div>
                      {colMeta.hasLabel && (
                        <span
                          data-testid={`preview-col-label-${colMeta.code}`}
                          className={`font-normal text-gray-600 text-[11px] leading-tight max-w-[240px] ${
                            datasetJSON ? 'whitespace-pre-wrap break-all' : 'truncate'
                          }`}
                        >
                          {colMeta.label}
                        </span>
                      )}
                    </div>
                  </th>
                ))}
                {rightSpacer > 0 && <th aria-hidden="true" style={{ width: rightSpacer }} />}
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr>
                  <td
                    colSpan={renderedColumns.length + 1 + Number(leftSpacer > 0) + Number(rightSpacer > 0)}
                    className="px-4 py-8 text-center text-xs text-muted"
                  >
                    {pageError ? 'Preview page failed. Use Retry preview page above.'
                      : filePreviewData.metadata_only && pageLoading ? 'Loading page...'
                      : filePreviewData.metadata_only ? 'Preview page is ready to load.'
                      : 'No rows in this page window.'}
                  </td>
                </tr>
              ) : (
                <>
                {displayWindow.rowStart > 0 && <tr aria-hidden="true" style={{ height: displayWindow.rowStart * PREVIEW_ROW_HEIGHT }}><td colSpan={renderedColumns.length + 1 + Number(leftSpacer > 0) + Number(rightSpacer > 0)} /></tr>}
                {renderedRows.map((row, rowIdx) => (
                  <tr
                    key={activeOffset + displayWindow.rowStart + rowIdx}
                    style={{ height: PREVIEW_ROW_HEIGHT }}
                    className="hover:bg-blue-50/50 border-b border-gray-100"
                  >
                    <td className="px-3 py-1.5 text-xs text-gray-400 border-r border-gray-100 bg-gray-50/50 font-mono">
                      {activeOffset + displayWindow.rowStart + rowIdx + 1}
                    </td>
                    {leftSpacer > 0 && <td aria-hidden="true" style={{ width: leftSpacer }} />}
                    {renderedColumns.map((colMeta) => {
                      const pendingProjection = isParquetPreview && !Object.prototype.hasOwnProperty.call(row, colMeta.code);
                      const value = row[colMeta.code];
                      const displayValue =
                        value === null || value === undefined ? '' : String(value);

                      return (
                        <td
                          key={colMeta.code}
                          className="px-3 py-1.5 text-xs text-gray-700 border-r border-gray-100 max-w-xs truncate"
                          title={displayValue}
                        >
                          {pendingProjection ? (
                            <span className="text-gray-300">…</span>
                          ) : displayValue === '' ? (
                            <span className="text-gray-300 italic">null</span>
                          ) : (
                            displayValue
                          )}
                        </td>
                      );
                    })}
                    {rightSpacer > 0 && <td aria-hidden="true" style={{ width: rightSpacer }} />}
                  </tr>
                ))}
                {displayWindow.rowEnd < rows.length && <tr aria-hidden="true" style={{ height: (rows.length - displayWindow.rowEnd) * PREVIEW_ROW_HEIGHT }}><td colSpan={renderedColumns.length + 1 + Number(leftSpacer > 0) + Number(rightSpacer > 0)} /></tr>}
                </>
              )}
            </tbody>
          </table>
        )}
      </div>

      {/* Server-side Pagination bar */}
      <div
        data-testid="preview-pagination-bar"
        className="flex-shrink-0 min-h-[36px] py-1 bg-gray-100 border-t border-border flex items-center justify-between px-4 gap-3 text-xs text-muted flex-wrap"
      >
        <div className="flex items-center gap-3">
          <span data-testid="preview-range-indicator" className="font-medium text-gray-700">
            Rows {pagination.rangeLabel}
          </span>
          <label className="flex items-center gap-1.5 text-xs text-muted">
            <span>Rows/page:</span>
            <select
              data-testid="preview-page-size-select"
              value={activeLimit}
              onChange={(e) => {
                const nextSize = clampPreviewPageSize(Number(e.target.value));
                void handleFetchPage(0, nextSize, true);
              }}
              className="h-6 px-1.5 bg-white border border-gray-300 rounded text-xs text-gray-700 focus:outline-none focus:border-primary"
            >
              {PREVIEW_PAGE_SIZE_OPTIONS.map((sizeOpt) => (
                <option key={sizeOpt} value={sizeOpt}>
                  {sizeOpt}
                </option>
              ))}
            </select>
          </label>
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            data-testid="preview-page-first"
            aria-label="First page"
            onClick={() => {
              void handleFetchPage(pagination.firstOffset, activeLimit, true);
            }}
            disabled={!pagination.canGoFirst}
            className="p-1 hover:bg-gray-200 rounded disabled:opacity-40 disabled:cursor-not-allowed"
            title="First page"
          >
            <ChevronsLeft size={14} />
          </button>
          <button
            type="button"
            data-testid="preview-page-prev"
            aria-label="Previous page"
            onClick={() => {
              void handleFetchPage(pagination.prevOffset, activeLimit, true);
            }}
            disabled={!pagination.canGoPrev}
            className="p-1 hover:bg-gray-200 rounded disabled:opacity-40 disabled:cursor-not-allowed"
            title="Previous page"
          >
            <ChevronLeft size={14} />
          </button>
          <span data-testid="preview-page-indicator" className="px-1.5">
            Page {pagination.currentPage} of {pagination.totalPages}
          </span>
          <button
            type="button"
            data-testid="preview-page-next"
            aria-label="Next page"
            onClick={() => {
              void handleFetchPage(pagination.nextOffset, activeLimit, true);
            }}
            disabled={!pagination.canGoNext}
            className="p-1 hover:bg-gray-200 rounded disabled:opacity-40 disabled:cursor-not-allowed"
            title="Next page"
          >
            <ChevronRight size={14} />
          </button>
          <button
            type="button"
            data-testid="preview-page-last"
            aria-label="Last page"
            onClick={() => {
              void handleFetchPage(pagination.lastOffset, activeLimit, true);
            }}
            disabled={!pagination.canGoLast}
            className="p-1 hover:bg-gray-200 rounded disabled:opacity-40 disabled:cursor-not-allowed"
            title="Last page"
          >
            <ChevronsRight size={14} />
          </button>
        </div>
      </div>
    </div>
  );
}
