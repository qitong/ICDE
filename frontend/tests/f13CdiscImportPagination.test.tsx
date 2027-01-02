import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { UploadModal } from '../src/components/upload/UploadModal';
import { ExportBar } from '../src/components/workspace/ExportBar';
import { FilePreviewView } from '../src/components/workspace/FilePreviewView';
import { AppProvider, useApp } from '../src/contexts/AppContext';
import { api, setTrialAuthToken, TRIAL_AUTH_SESSION_STORAGE_KEY } from '../src/services/api';
import type { ColumnInfo, Dataset, FilePreview, Project } from '../src/types';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const SYN_PROJECT_ID = 'syn-proj-f13';
const SYN_DATASET_ID = 'syn-ds-f13-xpt';
const SYN_FILE_ID = 'syn-file-f13-xpt';
const SYN_DATASET_B_ID = 'syn-ds-f13-parquet-b';
const SYN_FILE_B_ID = 'syn-file-f13-parquet-b';

const SYN_PROJECT: Project = {
  id: SYN_PROJECT_ID,
  name: 'SYN-ONCO-F13-CDISC',
  description: 'Synthetic CDISC multi-format & pagination verification workspace',
  dataset_count: 1,
  script_count: 0,
  conversation_count: 0,
  created_at: '2026-12-16T00:00:00Z',
  updated_at: '2026-12-16T00:00:00Z',
};

const SYN_COLUMNS: ColumnInfo[] = [
  {
    name: 'SUBJID',
    label: 'Subject ID',
    data_type: 'text',
    non_null_count: 250,
    unique_count: 250,
    sample_values: [],
  },
  {
    name: 'AGE',
    label: 'Age (Years)',
    data_type: 'numeric',
    non_null_count: 250,
    unique_count: 45,
    sample_values: [],
  },
  {
    name: 'AVAL',
    label: 'Analysis Value',
    data_type: 'numeric',
    non_null_count: 250,
    unique_count: 180,
    sample_values: [],
  },
  {
    name: 'RAW_UNLABELED_FLAG',
    label: null,
    data_type: 'categorical',
    non_null_count: 250,
    unique_count: 2,
    sample_values: [],
  },
];

const SYN_DATASET: Dataset = {
  id: SYN_DATASET_ID,
  name: 'SYN_F13_DM_XPT',
  description: 'Synthetic 250-row CDISC XPT dataset',
  type: 'RAW',
  file_count: 1,
  total_size: 24576,
  row_count: 250,
  column_count: 4,
  column_labels: {
    SUBJID: 'Subject ID',
    AGE: 'Age (Years)',
    AVAL: 'Analysis Value',
    RAW_UNLABELED_FLAG: null,
  },
  parse_status: 'parsed',
  parse_error: null,
  files: [
    {
      id: SYN_FILE_ID,
      file_name: `${SYN_FILE_ID}.xpt`,
      original_name: 'SYN_F13_DM.xpt',
      file_type: 'xpt',
      file_size: 24576,
      row_count: 250,
      column_count: 4,
      parse_status: 'parsed',
      parse_error: null,
      created_at: '2026-12-16T00:00:00Z',
    },
  ],
  parent_dataset_id: null,
  crf_version: null,
  source_dataset_id: null,
  script_id: null,
  patient_id_column: 'SUBJID',
  is_stale: false,
  stale_reason: null,
  is_manual: false,
  project_id: SYN_PROJECT_ID,
  study_name: 'SYN-TRIAL-13',
  version_name: 'v1.0',
  created_at: '2026-12-16T00:00:00Z',
  updated_at: '2026-12-16T00:00:00Z',
};

const SYN_DATASET_B: Dataset = {
  ...SYN_DATASET,
  id: SYN_DATASET_B_ID,
  name: 'SYN_F13_ADLB_PQ',
  description: 'Synthetic secondary Parquet dataset for A -> B -> A race verification',
  files: [
    {
      id: SYN_FILE_B_ID,
      file_name: `${SYN_FILE_B_ID}.parquet`,
      original_name: 'SYN_F13_ADLB.parquet',
      file_type: 'parquet',
      file_size: 16384,
      row_count: 120,
      column_count: 4,
      parse_status: 'parsed',
      parse_error: null,
      created_at: '2026-12-16T00:00:00Z',
    },
  ],
};

function buildSynPreviewPage(
  offset: number,
  limit: number,
  totalRows = 250,
  opts?: {
    datasetId?: string;
    fileId?: string;
    fileName?: string;
    fileType?: string;
    subjPrefix?: string;
  }
): FilePreview {
  const dsId = opts?.datasetId ?? SYN_DATASET_ID;
  const fId = opts?.fileId ?? SYN_FILE_ID;
  const fName = opts?.fileName ?? 'SYN_F13_DM.xpt';
  const fType = opts?.fileType ?? 'xpt';
  const prefix = opts?.subjPrefix ?? 'SYN-SUBJ';
  const count = Math.max(0, Math.min(limit, totalRows - offset));
  const rows = Array.from({ length: count }, (_, idx) => {
    const rowNum = offset + idx + 1;
    return {
      SUBJID: `${prefix}-${String(rowNum).padStart(4, '0')}`,
      AGE: 35 + (rowNum % 40),
      AVAL: Number((10 + rowNum * 0.25).toFixed(2)),
      RAW_UNLABELED_FLAG: rowNum % 2 === 0 ? 'Y' : 'N',
    };
  });
  return {
    dataset_id: dsId,
    file_id: fId,
    file_name: fName,
    file_type: fType,
    parse_status: 'parsed',
    parse_error: null,
    row_count: totalRows,
    total_rows: totalRows,
    column_count: 4,
    total_columns: 4,
    offset,
    limit,
    has_more: offset + count < totalRows,
    columns: SYN_COLUMNS,
    column_labels: {
      SUBJID: 'Subject ID',
      AGE: 'Age (Years)',
      AVAL: 'Analysis Value',
      RAW_UNLABELED_FLAG: null,
    },
    rows,
    sample_rows: rows,
  };
}

function PreviewHarness({
  initialPreview,
  fileType = 'xpt',
  fileName = 'SYN_F13_DM.xpt',
  showUploadModal = false,
}: {
  initialPreview: FilePreview | null;
  fileType?: string;
  fileName?: string;
  showUploadModal?: boolean;
}) {
  const { state, dispatch } = useApp();
  const seededRef = React.useRef(false);

  React.useEffect(() => {
    // Wait until AppProvider's initial loadProjects -> switchProject finishes populating datasets
    if (seededRef.current || state.datasets.length === 0) {
      return;
    }
    seededRef.current = true;
    dispatch({ type: 'SET_SELECTED_DATASET', payload: SYN_DATASET_ID });
    dispatch({
      type: 'SET_SELECTED_FILE_PREVIEW',
      payload: {
        datasetId: SYN_DATASET_ID,
        fileId: SYN_FILE_ID,
        fileName,
        fileType,
      },
    });
    dispatch({ type: 'SET_FILE_PREVIEW_DATA', payload: initialPreview });
    if (showUploadModal) {
      dispatch({ type: 'SET_UPLOAD_MODAL_OPEN', payload: true });
    }
  }, [dispatch, fileName, fileType, initialPreview, showUploadModal, state.datasets.length]);

  return (
    <div>
      <button
        type="button"
        data-testid="harness-switch-dataset-b"
        onClick={() => {
          dispatch({ type: 'SET_SELECTED_DATASET', payload: SYN_DATASET_B_ID });
          dispatch({
            type: 'SET_SELECTED_FILE_PREVIEW',
            payload: {
              datasetId: SYN_DATASET_B_ID,
              fileId: SYN_FILE_B_ID,
              fileName: 'SYN_F13_ADLB.parquet',
              fileType: 'parquet',
            },
          });
          dispatch({
            type: 'SET_FILE_PREVIEW_DATA',
            payload: buildSynPreviewPage(0, 50, 120, {
              datasetId: SYN_DATASET_B_ID,
              fileId: SYN_FILE_B_ID,
              fileName: 'SYN_F13_ADLB.parquet',
              fileType: 'parquet',
              subjPrefix: 'SYN-DSB',
            }),
          });
        }}
      >
        Switch Dataset B
      </button>
      <button
        type="button"
        data-testid="harness-switch-dataset-a-p1"
        onClick={() => {
          dispatch({ type: 'SET_SELECTED_DATASET', payload: SYN_DATASET_ID });
          dispatch({
            type: 'SET_SELECTED_FILE_PREVIEW',
            payload: {
              datasetId: SYN_DATASET_ID,
              fileId: SYN_FILE_ID,
              fileName,
              fileType,
            },
          });
          dispatch({ type: 'SET_FILE_PREVIEW_DATA', payload: buildSynPreviewPage(0, 50) });
        }}
      >
        Switch Dataset A
      </button>
      <FilePreviewView />
      <ExportBar />
      <UploadModal
        isOpen={state.uploadModalOpen}
        onClose={() => dispatch({ type: 'SET_UPLOAD_MODAL_OPEN', payload: false })}
        onUploadComplete={() => {}}
      />
    </div>
  );
}

async function flushUi(): Promise<void> {
  await act(async () => {
    await Promise.resolve();
    await new Promise((r) => setTimeout(r, 0));
  });
}

describe('PIS-F13 (ICDE#13) CDISC Dual-Label Preview, Server-Side Pagination, Error Banner & Raw Download UI', () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    setTrialAuthToken(null);
    sessionStorage.clear();
    localStorage.clear();
    localStorage.setItem('icde_current_project_id', SYN_PROJECT_ID);
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);

    // Silence initial boot loadProjects network calls in isolated unit environment
    vi.spyOn(api, 'listProjects').mockResolvedValue([SYN_PROJECT]);
    vi.spyOn(api, 'listDatasets').mockResolvedValue([SYN_DATASET, SYN_DATASET_B]);
    vi.spyOn(api, 'listScripts').mockResolvedValue([]);
    vi.spyOn(api, 'listReferences').mockResolvedValue([]);
    vi.spyOn(api, 'listConversations').mockResolvedValue([]);
    vi.spyOn(api, 'listUnassignedAssets').mockResolvedValue({
      dataset_count: 0,
      script_count: 0,
      datasets: [],
      scripts: [],
    });
    vi.spyOn(api, 'getProjectTree').mockResolvedValue({
      project_id: SYN_PROJECT_ID,
      project_name: SYN_PROJECT.name,
      studies: [],
    });
  });

  afterEach(async () => {
    setTrialAuthToken(null);
    sessionStorage.clear();
    await act(async () => {
      root.unmount();
    });
    container.remove();
    vi.restoreAllMocks();
  });

  it('renders dual-line CDISC variable code + label headers, keeps unlabeled columns clean without null/undefined, and filters columns by CDISC label', async () => {
    await act(async () => {
      root.render(
        <AppProvider>
          <PreviewHarness initialPreview={buildSynPreviewPage(0, 50)} />
        </AppProvider>
      );
    });
    await flushUi();

    expect(container.querySelector('[data-testid="preview-col-code-SUBJID"]')?.textContent).toBe(
      'SUBJID'
    );
    expect(container.querySelector('[data-testid="preview-col-label-SUBJID"]')?.textContent).toBe(
      'Subject ID'
    );
    expect(container.querySelector('[data-testid="preview-col-label-AVAL"]')?.textContent).toBe(
      'Analysis Value'
    );

    // Unlabeled column renders code cleanly with zero second-line label or "null"/"undefined" string
    const unlabeledHeader = container.querySelector(
      '[data-testid="preview-col-header-RAW_UNLABELED_FLAG"]'
    );
    expect(unlabeledHeader).not.toBeNull();
    expect(
      container.querySelector('[data-testid="preview-col-label-RAW_UNLABELED_FLAG"]')
    ).toBeNull();
    expect(unlabeledHeader?.textContent).toContain('RAW_UNLABELED_FLAG');
    expect(unlabeledHeader?.textContent).not.toContain('null');
    expect(unlabeledHeader?.textContent).not.toContain('undefined');

    // Filter columns by CDISC label substring "Analysis Value"
    const filterInput = container.querySelector(
      '[data-testid="preview-column-filter-input"]'
    ) as HTMLInputElement;
    expect(filterInput).not.toBeNull();

    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(
        window.HTMLInputElement.prototype,
        'value'
      )?.set;
      setter?.call(filterInput, 'Analysis Value');
      filterInput.dispatchEvent(new Event('input', { bubbles: true }));
      filterInput.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await flushUi();

    expect(container.querySelector('[data-testid="preview-col-header-AVAL"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="preview-col-header-SUBJID"]')).toBeNull();
  });

  it('navigates server-side pages (Page 1 -> Page 3 101–150 of 250 -> partial final page) and guards rapid out-of-order page switches', async () => {
    const deferredByOffset = new Map<
      number,
      { resolve: (val: FilePreview) => void; reject: (err: Error) => void }
    >();

    const previewSpy = vi
      .spyOn(api, 'getDatasetPreview')
      .mockImplementation(async (_dsId, _pid, opts) => {
        const off = opts?.offset ?? 0;
        const lim = opts?.limit ?? 50;
        if (off === 50 || off === 100) {
          return new Promise<FilePreview>((resolve, reject) => {
            deferredByOffset.set(off, { resolve, reject });
          });
        }
        return buildSynPreviewPage(off, lim);
      });

    await act(async () => {
      root.render(
        <AppProvider>
          <PreviewHarness initialPreview={buildSynPreviewPage(0, 50)} />
        </AppProvider>
      );
    });
    await flushUi();

    expect(container.querySelector('[data-testid="preview-range-indicator"]')?.textContent).toContain(
      'Rows 1–50 of 250'
    );
    expect(container.textContent).toContain('SYN-SUBJ-0001');

    const nextBtn = container.querySelector('[data-testid="preview-page-next"]') as HTMLButtonElement;
    const lastBtn = container.querySelector('[data-testid="preview-page-last"]') as HTMLButtonElement;

    // Click Next (offset=50, held pending) then immediately click Last (offset=200, resolves immediately!)
    await act(async () => {
      nextBtn.click();
    });
    expect(previewSpy).toHaveBeenCalledWith(
      SYN_DATASET_ID,
      SYN_PROJECT_ID,
      expect.objectContaining({ fileId: SYN_FILE_ID, offset: 50, limit: 50 }),
      expect.any(AbortSignal)
    );

    await act(async () => {
      lastBtn.click();
    });
    await flushUi();

    // Last page (201–250 of 250) is displayed
    expect(container.querySelector('[data-testid="preview-range-indicator"]')?.textContent).toContain(
      'Rows 201–250 of 250'
    );
    expect(container.textContent).toContain('SYN-SUBJ-0201');
    expect(container.textContent).toContain('SYN-SUBJ-0250');

    // Now the stale offset=50 request resolves late -> MUST be dropped and NEVER overwrite Page 5!
    await act(async () => {
      deferredByOffset.get(50)?.resolve(buildSynPreviewPage(50, 50));
    });
    await flushUi();

    expect(container.querySelector('[data-testid="preview-range-indicator"]')?.textContent).toContain(
      'Rows 201–250 of 250'
    );
    expect(container.textContent).not.toContain('SYN-SUBJ-0051');

    // Navigate Prev twice to Page 3 (offset=100 -> 101–150 of 250)
    previewSpy.mockImplementation(async (_dsId, _pid, opts) =>
      buildSynPreviewPage(opts?.offset ?? 0, opts?.limit ?? 50)
    );
    const prevBtn = container.querySelector('[data-testid="preview-page-prev"]') as HTMLButtonElement;
    await act(async () => {
      prevBtn.click();
    });
    await flushUi();
    await act(async () => {
      prevBtn.click();
    });
    await flushUi();

    expect(container.querySelector('[data-testid="preview-range-indicator"]')?.textContent).toContain(
      'Rows 101–150 of 250'
    );
    expect(container.textContent).toContain('SYN-SUBJ-0101');
    expect(container.textContent).toContain('SYN-SUBJ-0150');
  });

  it('renders graceful non-crashing parse_status="error" banner on corrupted binary preview and accepts .sas7bdat/.xpt/.parquet in UploadModal', async () => {
    const corruptedPreview: FilePreview = {
      dataset_id: SYN_DATASET_ID,
      file_id: SYN_FILE_ID,
      file_name: 'SYN_CORRUPT.sas7bdat',
      file_type: 'sas7bdat',
      parse_status: 'error',
      parse_error: 'Failed to parse SAS7BDAT file: Invalid file, or file has unsupported features',
      row_count: 0,
      total_rows: 0,
      column_count: 0,
      total_columns: 0,
      offset: 0,
      limit: 50,
      has_more: false,
      columns: [],
      column_labels: {},
      rows: [],
      sample_rows: [],
    };

    await act(async () => {
      root.render(
        <AppProvider>
          <PreviewHarness
            initialPreview={corruptedPreview}
            fileType="sas7bdat"
            fileName="SYN_CORRUPT.sas7bdat"
            showUploadModal={true}
          />
        </AppProvider>
      );
    });
    await flushUi();

    const errBanner = container.querySelector('[data-testid="file-preview-parse-error-banner"]');
    expect(errBanner).not.toBeNull();
    expect(errBanner?.textContent).toContain('Failed to parse SAS7BDAT file');

    const uploadInput = document.querySelector(
      '[data-testid="dataset-upload-file-input"]'
    ) as HTMLInputElement;
    expect(uploadInput).not.toBeNull();
    expect(uploadInput.getAttribute('accept')).toContain('.sas7bdat');
    expect(uploadInput.getAttribute('accept')).toContain('.xpt');
    expect(uploadInput.getAttribute('accept')).toContain('.parquet');
    expect(uploadInput.getAttribute('accept')).toContain('.json');
    expect(uploadInput.getAttribute('accept')).toContain('.ndjson');
    const dropZone = uploadInput.parentElement;
    expect(Array.from(dropZone?.querySelectorAll('span') ?? []).map((badge) => badge.textContent))
      .toContain('Dataset-JSON v1.1');
  });

  it('drops stale in-flight page responses across Dataset A -> Dataset B -> Dataset A transitions', async () => {
    let resolveStaleDatasetAPage2: ((val: FilePreview) => void) | null = null;
    let capturedSignal: AbortSignal | undefined;

    vi.spyOn(api, 'getDatasetPreview').mockImplementation(async (_dsId, _pid, _opts, signal) => {
      capturedSignal = signal;
      return new Promise<FilePreview>((resolve) => {
        resolveStaleDatasetAPage2 = resolve;
      });
    });

    await act(async () => {
      root.render(
        <AppProvider>
          <PreviewHarness initialPreview={buildSynPreviewPage(0, 50)} />
        </AppProvider>
      );
    });
    await flushUi();

    expect(container.textContent).toContain('SYN-SUBJ-0001');

    // Trigger Page 2 (offset=50) fetch on Dataset A, leaving it in-flight
    const nextBtn = container.querySelector('[data-testid="preview-page-next"]') as HTMLButtonElement;
    await act(async () => {
      nextBtn.click();
    });
    expect(capturedSignal?.aborted).toBe(false);

    // Switch Dataset A -> Dataset B: aborts in-flight Dataset A request immediately
    const switchB = container.querySelector(
      '[data-testid="harness-switch-dataset-b"]'
    ) as HTMLButtonElement;
    await act(async () => {
      switchB.click();
    });
    await flushUi();

    expect(capturedSignal?.aborted).toBe(true);
    expect(container.textContent).toContain('SYN-DSB-0001');

    // Switch Dataset B -> Dataset A (fresh Page 1)
    const switchA = container.querySelector(
      '[data-testid="harness-switch-dataset-a-p1"]'
    ) as HTMLButtonElement;
    await act(async () => {
      switchA.click();
    });
    await flushUi();
    expect(container.textContent).toContain('SYN-SUBJ-0001');

    // Now the stale Dataset A Page 2 (offset=50) promise resolves late -> MUST NOT overwrite Page 1!
    await act(async () => {
      resolveStaleDatasetAPage2?.(buildSynPreviewPage(50, 50));
    });
    await flushUi();

    expect(container.querySelector('[data-testid="preview-range-indicator"]')?.textContent).toContain(
      'Rows 1–50 of 250'
    );
    expect(container.textContent).toContain('SYN-SUBJ-0001');
    expect(container.textContent).not.toContain('SYN-SUBJ-0051');
  });

  it('triggers authenticated raw Blob file download from FilePreviewView and ExportBar with Bearer token in trial mode and omits Authorization when cleared', async () => {
    const createObjectUrlSpy = vi.fn(() => 'blob:http://localhost/syn-raw-xpt');
    const revokeObjectUrlSpy = vi.fn();
    Object.defineProperty(URL, 'createObjectURL', {
      configurable: true,
      writable: true,
      value: createObjectUrlSpy,
    });
    Object.defineProperty(URL, 'revokeObjectURL', {
      configurable: true,
      writable: true,
      value: revokeObjectUrlSpy,
    });

    const recordedFetchCalls: Array<{ url: string; init?: RequestInit }> = [];
    const fetchSpy = vi
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
        recordedFetchCalls.push({ url: String(input), init });
        return new Response(new Uint8Array([83, 89, 78, 45, 88, 80, 84]), {
          status: 200,
          headers: {
            'Content-Type': 'application/x-sas-xport',
            'Content-Disposition': `attachment; filename="SYN_F13_DM.xpt"; filename*=UTF-8''SYN_F13_DM.xpt`,
          },
        });
      });

    await act(async () => {
      root.render(
        <AppProvider>
          <PreviewHarness initialPreview={buildSynPreviewPage(0, 50)} />
        </AppProvider>
      );
    });
    await flushUi();
    recordedFetchCalls.length = 0;

    // 1. Token set via setTrialAuthToken('SYN-TRIAL-BEARER-TOKEN') -> FilePreviewView Download attaches Bearer + same-origin
    setTrialAuthToken('SYN-TRIAL-BEARER-TOKEN');
    const previewDownloadBtn = container.querySelector(
      '[data-testid="preview-download-raw-btn"]'
    ) as HTMLButtonElement;
    expect(previewDownloadBtn).not.toBeNull();
    await act(async () => {
      previewDownloadBtn.click();
    });
    await flushUi();

    expect(recordedFetchCalls.length).toBe(1);
    expect(recordedFetchCalls[0].url).toContain(
      `/api/datasets/${SYN_DATASET_ID}/files/${SYN_FILE_ID}/download?project_id=${SYN_PROJECT_ID}`
    );
    expect(recordedFetchCalls[0].init?.credentials).toBe('same-origin');
    expect(new Headers(recordedFetchCalls[0].init?.headers).get('Authorization')).toBe(
      'Bearer SYN-TRIAL-BEARER-TOKEN'
    );

    // 2. Token configured via sessionStorage ('icde_auth_token') -> ExportBar Download attaches Bearer + same-origin
    setTrialAuthToken(null);
    sessionStorage.setItem(TRIAL_AUTH_SESSION_STORAGE_KEY, 'SYN-TRIAL-BEARER-TOKEN');
    const exportBarDownloadBtn = container.querySelector(
      '[data-testid="export-bar-download-raw-btn"]'
    ) as HTMLButtonElement;
    expect(exportBarDownloadBtn).not.toBeNull();
    await act(async () => {
      exportBarDownloadBtn.click();
    });
    await flushUi();

    expect(recordedFetchCalls.length).toBe(2);
    expect(recordedFetchCalls[1].init?.credentials).toBe('same-origin');
    expect(new Headers(recordedFetchCalls[1].init?.headers).get('Authorization')).toBe(
      'Bearer SYN-TRIAL-BEARER-TOKEN'
    );

    // 3. Clearing token omits Authorization header while keeping credentials: 'same-origin' for HTTP Basic Auth
    setTrialAuthToken(null);
    await act(async () => {
      previewDownloadBtn.click();
    });
    await flushUi();

    expect(recordedFetchCalls.length).toBe(3);
    expect(recordedFetchCalls[2].init?.credentials).toBe('same-origin');
    expect(new Headers(recordedFetchCalls[2].init?.headers).get('Authorization')).toBeNull();
    expect(fetchSpy).toHaveBeenCalledTimes(3);
    expect(createObjectUrlSpy).toHaveBeenCalledTimes(3);
  });
});
