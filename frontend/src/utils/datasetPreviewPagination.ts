import type { ColumnInfo, FilePreview } from '../types';
import { isAbortError, ProjectEpochCoordinator } from './workspaceState';

export const ALLOWED_DATASET_UPLOAD_EXTENSIONS = [
  '.csv',
  '.xlsx',
  '.xls',
  '.sas7bdat',
  '.xpt',
  '.parquet',
  '.json',
  '.ndjson',
] as const;

export const DATASET_UPLOAD_ACCEPT_ATTR = ALLOWED_DATASET_UPLOAD_EXTENSIONS.join(',');

export const PREVIEW_PAGE_SIZE_OPTIONS = [25, 50, 100, 250, 500] as const;
export const DEFAULT_PREVIEW_PAGE_SIZE = 50;
export const MAX_PREVIEW_PAGE_SIZE = 500;
export const PREVIEW_COLUMN_WIDTH = 180;
export const PREVIEW_ROW_HEIGHT = 34;

export function previewViewportWindow(params: {
  rowCount: number;
  columnCount: number;
  scrollTop: number;
  scrollLeft: number;
  width: number;
  height: number;
}) {
  const rowCount = Math.max(0, params.rowCount);
  const columnCount = Math.max(0, params.columnCount);
  const rowWindow = Math.min(32, Math.ceil((params.height || 560) / PREVIEW_ROW_HEIGHT) + 5);
  const columnWindow = Math.min(20, Math.ceil((params.width || 900) / PREVIEW_COLUMN_WIDTH) + 5);
  const rowStart = Math.min(Math.max(0, Math.floor(params.scrollTop / PREVIEW_ROW_HEIGHT) - 2), Math.max(0, rowCount - rowWindow));
  const columnStart = Math.min(Math.max(0, Math.floor(params.scrollLeft / PREVIEW_COLUMN_WIDTH) - 2), Math.max(0, columnCount - columnWindow));
  const rowEnd = Math.min(rowCount, rowStart + rowWindow);
  const columnEnd = Math.min(columnCount, columnStart + columnWindow);
  return { rowStart, rowEnd, columnStart, columnEnd };
}

export interface DualHeaderColumnMeta {
  code: string;
  label: string | null;
  hasLabel: boolean;
  dataType: ColumnInfo['data_type'];
  nonNullCount: number;
  uniqueCount: number;
  column: ColumnInfo;
}

export interface PreviewPaginationSummary {
  totalRows: number;
  offset: number;
  limit: number;
  currentPage: number;
  totalPages: number;
  rangeStart: number;
  rangeEnd: number;
  rangeLabel: string;
  canGoFirst: boolean;
  canGoPrev: boolean;
  canGoNext: boolean;
  canGoLast: boolean;
  firstOffset: number;
  prevOffset: number;
  nextOffset: number;
  lastOffset: number;
}

export interface DatasetPreviewTargetScope {
  projectId: string;
  datasetId: string;
  fileId?: string;
}

export interface DatasetPreviewRequestHandle {
  ticket: number;
  signal: AbortSignal;
  scope: DatasetPreviewTargetScope;
  isCurrent: () => boolean;
  finish: () => boolean;
}

export function extractDatasetFileExtension(filename: string): string {
  const trimmed = (filename || '').trim();
  const dotIndex = trimmed.lastIndexOf('.');
  if (dotIndex <= 0 || dotIndex === trimmed.length - 1) {
    return '';
  }
  return trimmed.slice(dotIndex).toLowerCase();
}

export function isAllowedDatasetUploadFilename(filename: string): boolean {
  const ext = extractDatasetFileExtension(filename);
  return (ALLOWED_DATASET_UPLOAD_EXTENSIONS as readonly string[]).includes(ext);
}

export function formatDatasetFormatBadge(fileTypeOrName: string | null | undefined): string {
  const raw = (fileTypeOrName || '').trim().toLowerCase();
  if (!raw) return 'DATA';
  const token = raw.includes('.') ? raw.split('.').pop() || raw : raw;
  switch (token) {
    case 'csv':
      return 'CSV';
    case 'xlsx':
    case 'xls':
      return 'Excel';
    case 'sas7bdat':
      return 'SAS7BDAT';
    case 'xpt':
      return 'CDISC XPT';
    case 'json':
    case 'ndjson':
      return 'Dataset-JSON v1.1';
    case 'parquet':
      return 'Parquet';
    default:
      return token.toUpperCase();
  }
}

export function clampPreviewPageSize(limit: number): number {
  if (!Number.isFinite(limit)) {
    return DEFAULT_PREVIEW_PAGE_SIZE;
  }
  const rounded = Math.trunc(limit);
  if (rounded < 1) return 1;
  if (rounded > MAX_PREVIEW_PAGE_SIZE) return MAX_PREVIEW_PAGE_SIZE;
  return rounded;
}

export function normalizeVariableLabel(rawLabel: unknown): string | null {
  if (typeof rawLabel !== 'string') {
    return null;
  }
  const trimmed = rawLabel.trim();
  if (!trimmed) {
    return null;
  }
  const lowered = trimmed.toLowerCase();
  if (lowered === 'null' || lowered === 'undefined' || lowered === 'none') {
    return null;
  }
  return trimmed;
}

export function resolveDualHeaderColumn(
  col: ColumnInfo,
  columnLabels?: Record<string, string | null> | null,
  preserveLabel = false
): DualHeaderColumnMeta {
  const mapCandidate =
    columnLabels && Object.prototype.hasOwnProperty.call(columnLabels, col.name)
      ? columnLabels[col.name]
      : undefined;
  const resolvedLabel =
    preserveLabel
      ? mapCandidate ?? col.label ?? null
      : normalizeVariableLabel(mapCandidate) ?? normalizeVariableLabel(col.label);

  return {
    code: col.name,
    label: resolvedLabel,
    hasLabel: resolvedLabel !== null,
    dataType: col.data_type,
    nonNullCount: col.non_null_count,
    uniqueCount: col.unique_count,
    column: col,
  };
}

export function filterPreviewColumns(
  columns: ColumnInfo[],
  columnLabels: Record<string, string | null> | null | undefined,
  query: string,
  preserveLabels = false
): DualHeaderColumnMeta[] {
  const dualCols = columns.map((col) => resolveDualHeaderColumn(col, columnLabels, preserveLabels));
  const needle = (query || '').trim().toLowerCase();
  if (!needle) {
    return dualCols;
  }
  return dualCols.filter(
    (item) =>
      item.code.toLowerCase().includes(needle) ||
      (item.label !== null && item.label.toLowerCase().includes(needle))
  );
}

export function getPreviewRows(preview: FilePreview | null | undefined): Record<string, unknown>[] {
  if (!preview) return [];
  if (Array.isArray(preview.rows)) {
    return preview.rows;
  }
  if (Array.isArray(preview.sample_rows)) {
    return preview.sample_rows;
  }
  return [];
}

export function computePaginationSummary(params: {
  totalRows: number;
  offset: number;
  limit: number;
  returnedRowCount: number;
  hasMore?: boolean;
}): PreviewPaginationSummary {
  const safeTotal = Math.max(0, Math.trunc(params.totalRows || 0));
  const safeLimit = clampPreviewPageSize(params.limit || DEFAULT_PREVIEW_PAGE_SIZE);
  const safeOffset = Math.max(0, Math.trunc(params.offset || 0));
  const safeReturned = Math.max(0, Math.trunc(params.returnedRowCount || 0));

  if (safeTotal === 0) {
    return {
      totalRows: 0,
      offset: 0,
      limit: safeLimit,
      currentPage: 1,
      totalPages: 1,
      rangeStart: 0,
      rangeEnd: 0,
      rangeLabel: '0 of 0',
      canGoFirst: false,
      canGoPrev: false,
      canGoNext: false,
      canGoLast: false,
      firstOffset: 0,
      prevOffset: 0,
      nextOffset: 0,
      lastOffset: 0,
    };
  }

  const totalPages = Math.max(1, Math.ceil(safeTotal / safeLimit));
  const currentPage = Math.min(totalPages, Math.floor(safeOffset / safeLimit) + 1);
  const rangeStart = safeReturned > 0 ? Math.min(safeTotal, safeOffset + 1) : 0;
  const rangeEnd =
    safeReturned > 0
      ? Math.min(safeTotal, safeOffset + safeReturned)
      : Math.min(safeTotal, safeOffset);

  const lastOffset = (totalPages - 1) * safeLimit;
  const prevOffset = Math.max(0, safeOffset - safeLimit);
  const nextOffset = Math.min(lastOffset, safeOffset + safeLimit);
  const canGoPrev = safeOffset > 0;
  const canGoFirst = safeOffset > 0;
  const computedHasMore =
    typeof params.hasMore === 'boolean'
      ? params.hasMore
      : safeOffset + safeReturned < safeTotal;
  const canGoNext = computedHasMore && safeOffset < lastOffset;
  const canGoLast = safeOffset < lastOffset && computedHasMore;

  const rangeLabel =
    safeReturned > 0
      ? `${rangeStart.toLocaleString('en-US')}–${rangeEnd.toLocaleString('en-US')} of ${safeTotal.toLocaleString('en-US')}`
      : `0 of ${safeTotal.toLocaleString('en-US')}`;

  return {
    totalRows: safeTotal,
    offset: safeOffset,
    limit: safeLimit,
    currentPage,
    totalPages,
    rangeStart,
    rangeEnd,
    rangeLabel,
    canGoFirst,
    canGoPrev,
    canGoNext,
    canGoLast,
    firstOffset: 0,
    prevOffset,
    nextOffset,
    lastOffset,
  };
}

export function parseContentDispositionFilename(
  contentDisposition: string | null | undefined,
  fallbackName: string
): string {
  const fallback = (fallbackName || '').trim() || 'dataset_download';
  if (!contentDisposition || !contentDisposition.trim()) {
    return fallback;
  }

  // RFC 5987 `filename*=UTF-8''...`
  const starMatch = contentDisposition.match(/filename\*\s*=\s*UTF-8''([^;\r\n]+)/i);
  if (starMatch && starMatch[1]) {
    try {
      const decoded = decodeURIComponent(starMatch[1].trim().replace(/^"|"$/g, ''));
      if (decoded.trim()) {
        return decoded.trim();
      }
    } catch {
      // Fall back to standard filename="..."
    }
  }

  const quotedMatch = contentDisposition.match(/filename\s*=\s*"([^"\r\n]+)"/i);
  if (quotedMatch && quotedMatch[1] && quotedMatch[1].trim()) {
    return quotedMatch[1].trim();
  }

  const unquotedMatch = contentDisposition.match(/filename\s*=\s*([^;\s\r\n]+)/i);
  if (unquotedMatch && unquotedMatch[1] && unquotedMatch[1].trim()) {
    return unquotedMatch[1].trim();
  }

  return fallback;
}

export function triggerBrowserBlobDownload(blob: Blob, filename: string): void {
  if (typeof document === 'undefined' || typeof URL === 'undefined') {
    return;
  }
  const objectUrl = URL.createObjectURL(blob);
  try {
    const anchor = document.createElement('a');
    anchor.href = objectUrl;
    anchor.download = filename;
    anchor.style.display = 'none';
    document.body.appendChild(anchor);
    anchor.click();
    document.body.removeChild(anchor);
  } finally {
    setTimeout(() => {
      try {
        URL.revokeObjectURL(objectUrl);
      } catch {
        // Ignore cleanup errors in headless DOM environments
      }
    }, 0);
  }
}

/**
 * `(projectId, datasetId, fileId, ticket)` async race guard for paginated dataset previews.
 *
 * Ensures rapid page flips (`Page 1 -> Page 3 -> Page 2`), page-size changes, dataset/file switches,
 * and `Project A -> Project B` workspace transitions abort superseded requests, drop late responses
 * and late errors, and reset loading indicators strictly on the active ticket.
 */
export class DatasetPreviewRequestGuard {
  private latestTicket = 0;
  private loadingTicket: number | null = null;
  private activeScope: DatasetPreviewTargetScope | null = null;
  private activeController: AbortController | null = null;

  get isLoading(): boolean {
    return this.loadingTicket !== null;
  }

  get currentTicket(): number {
    return this.latestTicket;
  }

  get currentScope(): DatasetPreviewTargetScope | null {
    return this.activeScope ? { ...this.activeScope } : null;
  }

  cancelActive(): void {
    this.latestTicket += 1;
    this.loadingTicket = null;
    this.activeScope = null;
    if (this.activeController) {
      this.activeController.abort();
      this.activeController = null;
    }
  }

  resetForTargetChange(nextScope: DatasetPreviewTargetScope | null): void {
    const prev = this.activeScope;
    const sameTarget =
      prev !== null &&
      nextScope !== null &&
      prev.projectId === nextScope.projectId &&
      prev.datasetId === nextScope.datasetId &&
      (prev.fileId ?? '') === (nextScope.fileId ?? '');
    if (!sameTarget) {
      this.cancelActive();
      if (nextScope) {
        this.activeScope = { ...nextScope };
      }
    }
  }

  begin(
    scope: DatasetPreviewTargetScope,
    coordinator?: ProjectEpochCoordinator
  ): DatasetPreviewRequestHandle {
    if (this.activeController) {
      this.activeController.abort();
      this.activeController = null;
    }

    this.latestTicket += 1;
    const ticket = this.latestTicket;
    const capturedScope: DatasetPreviewTargetScope = {
      projectId: scope.projectId,
      datasetId: scope.datasetId,
      fileId: scope.fileId,
    };
    this.activeScope = capturedScope;
    this.loadingTicket = ticket;

    const controller = new AbortController();
    this.activeController = controller;

    const capturedEpoch = coordinator ? coordinator.currentEpoch : null;

    const isCurrent = (): boolean => {
      if (controller.signal.aborted) return false;
      if (this.latestTicket !== ticket) return false;
      if (!this.activeScope) return false;
      if (
        this.activeScope.projectId !== capturedScope.projectId ||
        this.activeScope.datasetId !== capturedScope.datasetId ||
        (this.activeScope.fileId ?? '') !== (capturedScope.fileId ?? '')
      ) {
        return false;
      }
      if (coordinator) {
        if (
          coordinator.currentEpoch !== capturedEpoch ||
          coordinator.currentProjectId !== capturedScope.projectId
        ) {
          return false;
        }
      }
      return true;
    };

    const finish = (): boolean => {
      if (this.activeController === controller) {
        this.activeController = null;
      }
      if (this.loadingTicket === ticket) {
        this.loadingTicket = null;
        return this.latestTicket === ticket;
      }
      return false;
    };

    return {
      ticket,
      signal: controller.signal,
      scope: capturedScope,
      isCurrent,
      finish,
    };
  }
}

export async function runPaginatedPreviewLoadFlow(params: {
  guard: DatasetPreviewRequestGuard;
  scope: DatasetPreviewTargetScope;
  offset: number;
  limit: number;
  columnFilter?: string;
  projectedColumns?: string[];
  coordinator?: ProjectEpochCoordinator;
  fetchPreview: (
    scope: DatasetPreviewTargetScope,
    query: { offset: number; limit: number; columnFilter?: string; projectedColumns?: string[] },
    signal: AbortSignal
  ) => Promise<FilePreview>;
  onLoadingChange: (loading: boolean) => void;
  onSuccess: (preview: FilePreview) => void;
  onError: (errorMessage: string) => void;
}): Promise<{ committed: boolean; ticket: number }> {
  const {
    guard,
    scope,
    offset,
    limit,
    columnFilter,
    projectedColumns,
    coordinator,
    fetchPreview,
    onLoadingChange,
    onSuccess,
    onError,
  } = params;

  const safeOffset = Math.max(0, Math.trunc(offset));
  const safeLimit = clampPreviewPageSize(limit);
  const handle = guard.begin(scope, coordinator);
  onLoadingChange(true);

  try {
    const preview = await fetchPreview(
      scope,
      { offset: safeOffset, limit: safeLimit, columnFilter, projectedColumns },
      handle.signal
    );
    if (!handle.isCurrent()) {
      return { committed: false, ticket: handle.ticket };
    }
    onSuccess(preview);
    return { committed: true, ticket: handle.ticket };
  } catch (err) {
    if (!handle.isCurrent() || isAbortError(err)) {
      return { committed: false, ticket: handle.ticket };
    }
    const msg =
      err instanceof Error && err.message.trim()
        ? err.message.trim()
        : 'Failed to load dataset preview page';
    onError(msg);
    return { committed: false, ticket: handle.ticket };
  } finally {
    const wasLatest = handle.finish();
    if (wasLatest) {
      onLoadingChange(false);
    }
  }
}
