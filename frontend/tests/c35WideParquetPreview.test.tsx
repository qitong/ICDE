import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { FilePreviewView } from '../src/components/workspace/FilePreviewView';
import { api } from '../src/services/api';
import { ProjectEpochCoordinator } from '../src/utils/workspaceState';
import { previewViewportWindow } from '../src/utils/datasetPreviewPagination';
import type { FilePreview } from '../src/types';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;
const mockContext = vi.hoisted(() => ({ value: null as unknown, listeners: new Set<() => void>() }));
vi.mock('../src/contexts/AppContext', async () => {
  const { useSyncExternalStore } = await import('react');
  return { useApp: () => useSyncExternalStore(
    (listener) => { mockContext.listeners.add(listener); return () => mockContext.listeners.delete(listener); },
    () => mockContext.value
  ) };
});
vi.mock('../src/services/api', () => ({ api: {
  getDatasetPreview: vi.fn(), downloadDatasetFile: vi.fn(), reparseFile: vi.fn(),
} }));

afterEach(() => { document.body.innerHTML = ''; mockContext.value = null; vi.clearAllMocks(); });

describe('SYN-PERF-POS-02 two-dimensional preview', () => {
  it('requests only the first visible Parquet column window after metadata-only load', async () => {
    const columns = Array.from({ length: 200 }, (_, index) => ({
      name: `SYN_C${String(index).padStart(3, '0')}`, label: null,
      data_type: 'numeric' as const, non_null_count: 0, unique_count: 0, sample_values: [],
    }));
    const metadata: FilePreview = {
      file_id: 'SYN-FILE', file_name: 'SYN-WIDE.parquet', file_type: 'parquet',
      row_count: 500, total_rows: 500, column_count: 200, total_columns: 200,
      offset: 0, limit: 50, has_more: true, columns, all_columns: columns,
      metadata_only: true, rows: [], sample_rows: [],
    };
    vi.mocked(api.getDatasetPreview).mockResolvedValue({ ...metadata, metadata_only: false });
    mockContext.value = {
      state: {
        selectedFilePreview: { datasetId: 'SYN-DS', fileId: 'SYN-FILE', fileName: 'SYN-WIDE.parquet', fileType: 'parquet' },
        filePreviewData: metadata, filePreviewLoading: false, currentProjectId: 'SYN-P',
      },
      dispatch: vi.fn(), viewFile: vi.fn(), projectEpochCoordinator: new ProjectEpochCoordinator('SYN-P'),
    };
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<FilePreviewView />));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 130)); });
    expect(api.getDatasetPreview).toHaveBeenCalledWith(
      'SYN-DS', 'SYN-P', expect.objectContaining({
        fileId: 'SYN-FILE', offset: 0, limit: 50,
        projectedColumns: columns.slice(0, 10).map((col) => col.name),
      }), expect.any(AbortSignal)
    );
    await act(async () => root.unmount());
  });

  it('keeps a 500 by 200 page below 800 cells and shows the correct scrolled/search cell', async () => {
    const columns = Array.from({ length: 200 }, (_, index) => ({
      name: `SYN_C${String(index).padStart(3, '0')}`,
      label: index === 150 ? '合成目标列' : null,
      data_type: 'numeric' as const, non_null_count: 500, unique_count: 500, sample_values: [],
    }));
    const rows = Array.from({ length: 500 }, (_, row) =>
      Object.fromEntries(columns.map((col, column) => [col.name, row * 1000 + column]))
    );
    const preview: FilePreview = {
      dataset_id: 'SYN-DS', file_id: 'SYN-FILE', file_name: 'SYN-WIDE.parquet',
      file_type: 'parquet', parse_status: 'parsed', row_count: 500, total_rows: 500,
      column_count: 200, total_columns: 200, offset: 0, limit: 500, has_more: false,
      columns, all_columns: columns, rows, sample_rows: rows,
    };
    mockContext.value = {
      state: {
        selectedFilePreview: { datasetId: 'SYN-DS', fileId: 'SYN-FILE', fileName: 'SYN-WIDE.parquet', fileType: 'parquet' },
        filePreviewData: preview, filePreviewLoading: false, currentProjectId: 'SYN-P',
      },
      dispatch: vi.fn(), viewFile: vi.fn(), projectEpochCoordinator: new ProjectEpochCoordinator('SYN-P'),
    };
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<FilePreviewView />));
    const initialCells = host.querySelectorAll('td').length;
    console.info(`SYN-PERF-POS-02 initial viewport td=${initialCells} / 800`);
    expect(initialCells).toBeLessThanOrEqual(800);
    expect(host.querySelectorAll('[data-testid^="preview-col-header-"]').length).toBeLessThan(200);
    const viewport = host.querySelector<HTMLElement>('[data-testid="preview-viewport"]')!;
    await act(async () => {
      viewport.scrollLeft = 180 * 80;
      viewport.scrollTop = 34 * 300;
      viewport.dispatchEvent(new Event('scroll', { bubbles: true }));
    });
    expect(host.querySelectorAll('td').length).toBeLessThanOrEqual(800);
    expect(host.textContent).toContain('SYN_C080');
    expect(host.textContent).toContain('300080');
    const search = host.querySelector<HTMLInputElement>('[data-testid="preview-column-filter-input"]')!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(search, '合成目标列');
      search.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 180));
    });
    expect(host.textContent).toContain('SYN_C150');
    expect(host.querySelectorAll('td').length).toBeLessThanOrEqual(800);
    await act(async () => root.unmount());
  });
});

function synPreview(fileId: string, rowCount: number, columnCount: number, offset: number, limit: number, selected: number[], metadataOnly = false): FilePreview {
  const all = Array.from({ length: columnCount }, (_, index) => ({
    name: `SYN_C${String(index).padStart(3, '0')}`,
    label: index === 150 ? '合成目标列' : null,
    data_type: 'numeric' as const, non_null_count: rowCount, unique_count: rowCount, sample_values: [],
  }));
  const columns = selected.map((index) => all[index]);
  const rows = metadataOnly ? [] : Array.from({ length: Math.max(0, Math.min(limit, rowCount - offset)) }, (_, row) =>
    Object.fromEntries(selected.map((index) => [all[index].name, (offset + row) * 1000 + index]))
  );
  return {
    dataset_id: 'SYN-DS', file_id: fileId, file_name: `${fileId}.parquet`, file_type: 'parquet',
    parse_status: 'parsed', row_count: rowCount, total_rows: rowCount,
    column_count: columnCount, total_columns: columnCount, offset, limit,
    has_more: offset + rows.length < rowCount, columns, all_columns: all,
    metadata_only: metadataOnly, rows, sample_rows: rows,
  };
}

function controlledPreview(initial: FilePreview) {
  const host = document.createElement('div'); document.body.append(host);
  const root = createRoot(host);
  const coordinator = new ProjectEpochCoordinator('SYN-P');
  let preview = initial;
  let fileId = initial.file_id;
  const publish = () => {
    mockContext.value = {
      state: {
        selectedFilePreview: { datasetId: 'SYN-DS', fileId, fileName: `${fileId}.parquet`, fileType: 'parquet' },
        filePreviewData: preview, filePreviewLoading: false, currentProjectId: 'SYN-P',
      },
      dispatch: (action: { type: string; payload: FilePreview }) => {
        if (action.type === 'SET_FILE_PREVIEW_DATA') {
          preview = action.payload;
          publish();
        }
      },
      viewFile: vi.fn(), projectEpochCoordinator: coordinator,
    };
    for (const listener of mockContext.listeners) listener();
  };
  publish();
  return { host, root, replace: (next: FilePreview) => {
    fileId = next.file_id;
    preview = next;
    publish();
  } };
}

describe('C35 review regressions', () => {
  it('clamps stale viewport offsets for short pages, narrow files and zero-size containers', () => {
    expect(previewViewportWindow({ rowCount: 50, columnCount: 10, scrollTop: 10200, scrollLeft: 14400, width: 900, height: 560 }))
      .toEqual({ rowStart: 28, rowEnd: 50, columnStart: 0, columnEnd: 10 });
    const empty = previewViewportWindow({ rowCount: 0, columnCount: 0, scrollTop: 10200, scrollLeft: 14400, width: 0, height: 0 });
    expect(empty).toEqual({ rowStart: 0, rowEnd: 0, columnStart: 0, columnEnd: 0 });
    const huge = previewViewportWindow({ rowCount: 500, columnCount: 200, scrollTop: 0, scrollLeft: 0, width: 3840, height: 2160 });
    expect((huge.rowEnd - huge.rowStart + 2) * (huge.columnEnd - huge.columnStart + 3)).toBeLessThanOrEqual(800);
  });

  it('fetches actual new column windows and resets offsets on short tail and file switch', async () => {
    const initial = synPreview('SYN-FILE-A', 550, 200, 0, 500, Array.from({ length: 10 }, (_, i) => i));
    vi.mocked(api.getDatasetPreview).mockImplementation(async (_dataset, _project, options) => {
      const selected = (options?.projectedColumns || []).map((name) => Number(name.slice(-3)));
      return synPreview('SYN-FILE-A', 550, 200, options?.offset || 0, options?.limit || 500, selected);
    });
    const { host, root, replace } = controlledPreview(initial);
    await act(async () => root.render(<FilePreviewView />));
    const viewport = host.querySelector<HTMLElement>('[data-testid="preview-viewport"]')!;
    await act(async () => {
      viewport.scrollLeft = 180 * 80;
      viewport.scrollTop = 34 * 300;
      viewport.dispatchEvent(new Event('scroll', { bubbles: true }));
    });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 140)); });
    expect(api.getDatasetPreview).toHaveBeenCalledWith('SYN-DS', 'SYN-P', expect.objectContaining({
      projectedColumns: expect.arrayContaining(['SYN_C080']),
    }), expect.any(AbortSignal));
    expect(host.textContent).toContain('300080');

    const pageSize = host.querySelector<HTMLSelectElement>('[data-testid="preview-page-size-select"]')!;
    await act(async () => {
      pageSize.value = '50';
      pageSize.dispatchEvent(new Event('change', { bubbles: true }));
    });
    expect(viewport.scrollTop).toBe(0);
    expect(host.textContent).toContain('Rows 1–50 of 550');

    const last = host.querySelector<HTMLButtonElement>('[data-testid="preview-page-last"]')!;
    await act(async () => { last.click(); });
    expect(viewport.scrollTop).toBe(0);
    expect(host.textContent).toContain('501080');
    expect(host.querySelectorAll('td').length).toBeLessThanOrEqual(800);

    await act(async () => replace(synPreview('SYN-FILE-B', 50, 10, 0, 50, Array.from({ length: 10 }, (_, i) => i))));
    expect(viewport.scrollTop).toBe(0);
    expect(viewport.scrollLeft).toBe(0);
    expect(host.textContent).toContain('SYN_C000');
    expect(host.textContent).toContain('1000');
    expect(host.querySelectorAll('td').length).toBeLessThanOrEqual(800);
    await act(async () => root.unmount());
  });

  it('exits initial loading on 503 and recovers with Retry preview page', async () => {
    const metadata = synPreview('SYN-FILE-503', 50, 200, 0, 50, Array.from({ length: 200 }, (_, i) => i), true);
    vi.mocked(api.getDatasetPreview)
      .mockRejectedValueOnce(new Error('503 PREVIEW_BUSY'))
      .mockImplementation(async (_dataset, _project, options) =>
        synPreview('SYN-FILE-503', 50, 200, 0, 50,
          (options?.projectedColumns || []).map((name) => Number(name.slice(-3)))));
    const { host, root } = controlledPreview(metadata);
    await act(async () => root.render(<FilePreviewView />));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 140)); });
    expect(host.textContent).toContain('503 PREVIEW_BUSY');
    expect(host.textContent).toContain('Preview page failed');
    expect(host.querySelector('[data-testid="preview-page-loading-indicator"]')).toBeNull();
    const retry = host.querySelector<HTMLButtonElement>('button[aria-label="Retry preview page"]')!;
    await act(async () => { retry.click(); });
    expect(host.textContent).toContain('SYN_C000');
    expect(host.textContent).toContain('1000');
    expect(host.textContent).not.toContain('Preview page failed');
    await act(async () => root.unmount());
  });
});
