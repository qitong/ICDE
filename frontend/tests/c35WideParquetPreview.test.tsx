import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { FilePreviewView } from '../src/components/workspace/FilePreviewView';
import { api } from '../src/services/api';
import { ProjectEpochCoordinator } from '../src/utils/workspaceState';
import type { FilePreview } from '../src/types';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;
const mockContext = vi.hoisted(() => ({ value: null as unknown }));
vi.mock('../src/contexts/AppContext', () => ({ useApp: () => mockContext.value }));
vi.mock('../src/services/api', () => ({ api: {
  getDatasetPreview: vi.fn(), downloadDatasetFile: vi.fn(), reparseFile: vi.fn(),
} }));

afterEach(() => { document.body.innerHTML = ''; mockContext.value = null; });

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
