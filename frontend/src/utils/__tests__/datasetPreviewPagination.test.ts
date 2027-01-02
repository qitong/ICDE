import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type { ColumnInfo, FilePreview } from '../../types';
import {
  authenticatedFetch,
  configureEnvTrialAuthToken,
  getTrialAuthToken,
  setTrialAuthToken,
  TRIAL_AUTH_SESSION_STORAGE_KEY,
} from '../clientAuth';
import { isCohortTabAvailable } from '../cohortConsort';
import {
  clampPreviewPageSize,
  computePaginationSummary,
  DatasetPreviewRequestGuard,
  filterPreviewColumns,
  formatDatasetFormatBadge,
  isAllowedDatasetUploadFilename,
  parseContentDispositionFilename,
  resolveDualHeaderColumn,
  runPaginatedPreviewLoadFlow,
} from '../datasetPreviewPagination';
import { isTabularFileType, isVariablesTabAvailable } from '../variablesCodebook';
import { appReducer, createInitialAppState, ProjectEpochCoordinator } from '../workspaceState';

function makeColumn(
  name: string,
  dataType: ColumnInfo['data_type'],
  label?: string | null
): ColumnInfo {
  return {
    name,
    label: label ?? null,
    data_type: dataType,
    non_null_count: 250,
    unique_count: 50,
    sample_values: [],
  };
}

function makePreviewPage(
  fileId: string,
  offset: number,
  limit: number,
  totalRows: number
): FilePreview {
  const count = Math.max(0, Math.min(limit, totalRows - offset));
  const rows = Array.from({ length: count }, (_, idx) => ({
    SUBJID: `SYN-SUBJ-${String(offset + idx + 1).padStart(4, '0')}`,
    AGE: 40 + ((offset + idx) % 30),
  }));
  return {
    dataset_id: 'syn-ds-f13',
    file_id: fileId,
    file_name: 'SYN_F13_DM.xpt',
    file_type: 'xpt',
    parse_status: 'parsed',
    parse_error: null,
    row_count: totalRows,
    total_rows: totalRows,
    column_count: 2,
    total_columns: 2,
    offset,
    limit,
    has_more: offset + count < totalRows,
    columns: [
      makeColumn('SUBJID', 'text', 'Subject ID'),
      makeColumn('AGE', 'numeric', 'Age (Years)'),
    ],
    column_labels: {
      SUBJID: 'Subject ID',
      AGE: 'Age (Years)',
    },
    rows,
    sample_rows: rows,
  };
}

describe('datasetPreviewPagination (PIS-F13): CDISC formats, dual headers, pagination math & ticket race guard', () => {
  it('recognizes Dataset-JSON uploads and preserves exact UTF-8 metadata labels', () => {
    for (const type of ['json', 'ndjson']) {
      assert.equal(isAllowedDatasetUploadFilename(`SYN_ADLB.${type.toUpperCase()}`), true);
      assert.equal(isTabularFileType(type), true);
      assert.equal(formatDatasetFormatBadge(type), 'Dataset-JSON v1.1');
    }
    const label = '  ' + '合成精密测量'.repeat(50) + '  ';
    const column: ColumnInfo = {
      name: 'AVAL_HIGH_PRECISION', label, data_type: 'numeric',
      non_null_count: 4, unique_count: 3, sample_values: [],
    };
    assert.equal(filterPreviewColumns([column], {}, '合成精密', true)[0].label, label);
  });

  it('validates CDISC upload extensions, format badges, and unlocks Variables & Cohort tabs for .sas7bdat/.xpt/.parquet', () => {
    for (const allowed of [
      'SYN_DM.sas7bdat',
      'SYN_TRIAL.XPT',
      'SYN_LB.parquet',
      'SYN_BASE.csv',
      'SYN_VISIT.xlsx',
      'SYN_LEGACY.xls',
    ]) {
      assert.equal(isAllowedDatasetUploadFilename(allowed), true, `Expected ${allowed} allowed`);
    }

    for (const blocked of [
      'SYN_PAYLOAD.exe',
      'SYN_DROPPER.sh',
      'SYN_SCRIPT.py',
      'SYN_PROTOCOL.pdf',
      'no_extension',
      '.sas7bdat',
    ]) {
      assert.equal(isAllowedDatasetUploadFilename(blocked), false, `Expected ${blocked} rejected`);
    }

    assert.equal(formatDatasetFormatBadge('sas7bdat'), 'SAS7BDAT');
    assert.equal(formatDatasetFormatBadge('SYN_TRIAL.xpt'), 'CDISC XPT');
    assert.equal(formatDatasetFormatBadge('SYN_LB.parquet'), 'Parquet');
    assert.equal(formatDatasetFormatBadge('xlsx'), 'Excel');
    assert.equal(formatDatasetFormatBadge('csv'), 'CSV');

    for (const cdiscFmt of ['sas7bdat', 'xpt', 'parquet']) {
      assert.equal(isTabularFileType(cdiscFmt), true);
      let state = createInitialAppState({ persistedProjectId: 'syn-proj-f13' });
      state = appReducer(state, {
        type: 'SET_SELECTED_FILE_PREVIEW',
        payload: {
          datasetId: 'syn-ds-f13',
          fileId: `syn-file-${cdiscFmt}`,
          fileName: `SYN_TABLE.${cdiscFmt}`,
          fileType: cdiscFmt,
        },
      });
      assert.equal(isVariablesTabAvailable(state), true);
      assert.equal(isCohortTabAvailable(state), true);
    }
  });

  it('computes exact pagination bounds for Page 1, Page 3 (101–150 of 250), partial final page (241–250 of 250), empty tables, and limit <= 500 clamping', () => {
    assert.equal(clampPreviewPageSize(0), 1);
    assert.equal(clampPreviewPageSize(-25), 1);
    assert.equal(clampPreviewPageSize(50), 50);
    assert.equal(clampPreviewPageSize(500), 500);
    assert.equal(clampPreviewPageSize(501), 500);
    assert.equal(clampPreviewPageSize(99999), 500);

    const p1 = computePaginationSummary({
      totalRows: 250,
      offset: 0,
      limit: 50,
      returnedRowCount: 50,
    });
    assert.equal(p1.currentPage, 1);
    assert.equal(p1.totalPages, 5);
    assert.equal(p1.rangeLabel, '1–50 of 250');
    assert.equal(p1.canGoFirst, false);
    assert.equal(p1.canGoPrev, false);
    assert.equal(p1.canGoNext, true);
    assert.equal(p1.canGoLast, true);
    assert.equal(p1.nextOffset, 50);
    assert.equal(p1.lastOffset, 200);

    const p3 = computePaginationSummary({
      totalRows: 250,
      offset: 100,
      limit: 50,
      returnedRowCount: 50,
    });
    assert.equal(p3.currentPage, 3);
    assert.equal(p3.totalPages, 5);
    assert.equal(p3.rangeLabel, '101–150 of 250');
    assert.equal(p3.prevOffset, 50);
    assert.equal(p3.nextOffset, 150);
    assert.equal(p3.canGoPrev, true);
    assert.equal(p3.canGoNext, true);

    const partialLast = computePaginationSummary({
      totalRows: 250,
      offset: 240,
      limit: 50,
      returnedRowCount: 10,
      hasMore: false,
    });
    assert.equal(partialLast.rangeLabel, '241–250 of 250');
    assert.equal(partialLast.canGoNext, false);
    assert.equal(partialLast.canGoLast, false);
    assert.equal(partialLast.canGoPrev, true);

    const empty = computePaginationSummary({
      totalRows: 0,
      offset: 0,
      limit: 50,
      returnedRowCount: 0,
    });
    assert.equal(empty.rangeLabel, '0 of 0');
    assert.equal(empty.currentPage, 1);
    assert.equal(empty.totalPages, 1);
    assert.equal(empty.canGoPrev, false);
    assert.equal(empty.canGoNext, false);
  });

  it('formats dual-line CDISC headers cleanly without null/undefined leakage and filters columns by code or Chinese/English label', () => {
    const cols: ColumnInfo[] = [
      makeColumn('SUBJID', 'text', 'Subject ID'),
      makeColumn('AVAL', 'numeric', null),
      makeColumn('RAW_FLAG', 'categorical', '   '),
      makeColumn('BAD_NULL_STR', 'text', 'undefined'),
    ];
    const labelMap: Record<string, string | null> = {
      SUBJID: 'Subject ID',
      AVAL: 'Analysis Value (主要终点分析值)',
      RAW_FLAG: null,
      BAD_NULL_STR: 'null',
    };

    const subjidMeta = resolveDualHeaderColumn(cols[0], labelMap);
    assert.equal(subjidMeta.code, 'SUBJID');
    assert.equal(subjidMeta.label, 'Subject ID');
    assert.equal(subjidMeta.hasLabel, true);

    const avalMeta = resolveDualHeaderColumn(cols[1], labelMap);
    assert.equal(avalMeta.label, 'Analysis Value (主要终点分析值)');
    assert.equal(avalMeta.hasLabel, true);

    const rawFlagMeta = resolveDualHeaderColumn(cols[2], labelMap);
    assert.equal(rawFlagMeta.label, null);
    assert.equal(rawFlagMeta.hasLabel, false);

    const badNullMeta = resolveDualHeaderColumn(cols[3], labelMap);
    assert.equal(badNullMeta.label, null);
    assert.equal(badNullMeta.hasLabel, false);

    const byChinese = filterPreviewColumns(cols, labelMap, '主要终点');
    assert.deepEqual(
      byChinese.map((c) => c.code),
      ['AVAL']
    );

    const byCode = filterPreviewColumns(cols, labelMap, 'subj');
    assert.deepEqual(
      byCode.map((c) => c.code),
      ['SUBJID']
    );
  });

  it('decodes RFC 5987 UTF-8 Content-Disposition download filenames safely', () => {
    assert.equal(
      parseContentDispositionFilename(
        `attachment; filename="SYN_DM__.xpt"; filename*=UTF-8''SYN_DM_%E5%90%88%E6%88%90.xpt`,
        'fallback.xpt'
      ),
      'SYN_DM_合成.xpt'
    );
    assert.equal(
      parseContentDispositionFilename('attachment; filename="SYN_F13_RAW.parquet"', 'fallback.bin'),
      'SYN_F13_RAW.parquet'
    );
    assert.equal(parseContentDispositionFilename(null, 'SYN_FALLBACK.sas7bdat'), 'SYN_FALLBACK.sas7bdat');
  });

  it('guards rapid Page 1 -> Page 3 -> Page 2 flips, Dataset A -> B switches, and Project A -> B epoch transitions without stale overwrites or stuck spinners', async () => {
    const guard = new DatasetPreviewRequestGuard();
    const coordinator = new ProjectEpochCoordinator('syn-proj-a');

    let activeLoading = false;
    let committedPreview: FilePreview | null = null;
    let committedError: string | null = null;

    const resolvers = new Map<
      number,
      {
        resolve: (value: FilePreview) => void;
        reject: (reason: Error) => void;
        signal: AbortSignal;
      }
    >();

    const launchPage = (offset: number, datasetId = 'syn-ds-1') =>
      runPaginatedPreviewLoadFlow({
        guard,
        scope: { projectId: 'syn-proj-a', datasetId, fileId: `file-${datasetId}` },
        offset,
        limit: 50,
        coordinator,
        fetchPreview: (_scope, query, signal) =>
          new Promise<FilePreview>((resolve, reject) => {
            resolvers.set(query.offset, { resolve, reject, signal });
          }),
        onLoadingChange: (loading) => {
          activeLoading = loading;
        },
        onSuccess: (preview) => {
          committedPreview = preview;
        },
        onError: (msg) => {
          committedError = msg;
        },
      });

    // Rapid page flips: offset=0 (Page 1) -> offset=100 (Page 3) -> offset=50 (Page 2)
    const p1Promise = launchPage(0);
    const p3Promise = launchPage(100);
    const p2Promise = launchPage(50);

    assert.equal(resolvers.get(0)?.signal.aborted, true);
    assert.equal(resolvers.get(100)?.signal.aborted, true);
    assert.equal(resolvers.get(50)?.signal.aborted, false);
    assert.equal(activeLoading, true);

    // Late Page 1 resolves and late Page 3 fails BEFORE Page 2 resolves: neither mutates state or clears loading!
    resolvers.get(0)!.resolve(makePreviewPage('file-syn-ds-1', 0, 50, 250));
    resolvers.get(100)!.reject(new Error('Stale page 3 error'));
    await Promise.all([p1Promise, p3Promise]);

    assert.equal(committedPreview, null);
    assert.equal(committedError, null);
    assert.equal(activeLoading, true);

    // Latest Page 2 resolves -> commits offset=50 and clears loading!
    resolvers.get(50)!.resolve(makePreviewPage('file-syn-ds-1', 50, 50, 250));
    const p2Res = await p2Promise;
    assert.equal(p2Res.committed, true);
    assert.equal((committedPreview as FilePreview | null)?.offset, 50);
    assert.equal(activeLoading, false);

    // Start Page 4 on Project A, then switch ProjectEpochCoordinator to Project B before it settles
    const p4Promise = launchPage(150);
    assert.equal(activeLoading, true);
    coordinator.advanceEpoch('syn-proj-b');
    guard.resetForTargetChange({
      projectId: 'syn-proj-b',
      datasetId: 'syn-ds-b',
      fileId: 'file-syn-ds-b',
    });
    resolvers.get(150)!.resolve(makePreviewPage('file-syn-ds-1', 150, 50, 250));
    const p4Res = await p4Promise;
    assert.equal(p4Res.committed, false);
    assert.equal((committedPreview as FilePreview | null)?.offset, 50);
    assert.equal(guard.isLoading, false);
  });

  it('merges Authorization: Bearer SYN-TRIAL-BEARER-TOKEN and credentials: same-origin in authenticatedFetch and omits Authorization when cleared', async () => {
    const storageMap = new Map<string, string>();
    const prevStorage = (globalThis as { sessionStorage?: unknown }).sessionStorage;
    Object.defineProperty(globalThis, 'sessionStorage', {
      configurable: true,
      writable: true,
      value: {
        getItem: (key: string) => (storageMap.has(key) ? storageMap.get(key)! : null),
        setItem: (key: string, val: string) => {
          storageMap.set(key, String(val));
        },
        removeItem: (key: string) => {
          storageMap.delete(key);
        },
      },
    });

    try {
      setTrialAuthToken(null);
      configureEnvTrialAuthToken(null);
      assert.equal(getTrialAuthToken(), null);

      const capturedCalls: Array<{ input: RequestInfo | URL; init?: RequestInit }> = [];
      const mockFetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
        capturedCalls.push({ input, init });
        return new Response('SYN-RAW-BYTES', { status: 200 });
      }) as typeof fetch;

      // 1. Unset token -> credentials: 'same-origin', NO Authorization header
      await authenticatedFetch('/api/datasets/syn-ds-1/download?project_id=syn-proj-1', undefined, mockFetch);
      assert.equal(capturedCalls.length, 1);
      assert.equal(capturedCalls[0].init?.credentials, 'same-origin');
      assert.equal(capturedCalls[0].init?.headers, undefined);

      // 2. Programmatic setTrialAuthToken -> attaches Bearer header + credentials: 'same-origin'
      setTrialAuthToken('SYN-TRIAL-BEARER-TOKEN');
      assert.equal(getTrialAuthToken(), 'SYN-TRIAL-BEARER-TOKEN');
      await authenticatedFetch(
        '/api/datasets/syn-ds-1/download?project_id=syn-proj-1',
        { headers: { Accept: 'application/octet-stream' } },
        mockFetch
      );
      assert.equal(capturedCalls.length, 2);
      assert.equal(capturedCalls[1].init?.credentials, 'same-origin');
      assert.deepEqual(capturedCalls[1].init?.headers, {
        Accept: 'application/octet-stream',
        Authorization: 'Bearer SYN-TRIAL-BEARER-TOKEN',
      });

      // 3. Clearing via setTrialAuthToken(null) omits Authorization again
      setTrialAuthToken(null);
      assert.equal(getTrialAuthToken(), null);
      await authenticatedFetch('/api/datasets/syn-ds-1/download?project_id=syn-proj-1', undefined, mockFetch);
      assert.equal(capturedCalls.length, 3);
      assert.equal(capturedCalls[2].init?.credentials, 'same-origin');
      assert.equal(capturedCalls[2].init?.headers, undefined);

      // 4. sessionStorage fallback ('icde_auth_token') attaches Bearer header and clears cleanly
      storageMap.set(TRIAL_AUTH_SESSION_STORAGE_KEY, 'SYN-TRIAL-BEARER-TOKEN');
      assert.equal(getTrialAuthToken(), 'SYN-TRIAL-BEARER-TOKEN');
      await authenticatedFetch('/api/datasets/syn-ds-1/download?project_id=syn-proj-1', undefined, mockFetch);
      assert.equal(capturedCalls.length, 4);
      assert.deepEqual(capturedCalls[3].init?.headers, {
        Authorization: 'Bearer SYN-TRIAL-BEARER-TOKEN',
      });

      setTrialAuthToken(null);
      assert.equal(storageMap.has(TRIAL_AUTH_SESSION_STORAGE_KEY), false);
      assert.equal(getTrialAuthToken(), null);
    } finally {
      setTrialAuthToken(null);
      configureEnvTrialAuthToken(null);
      if (prevStorage === undefined) {
        delete (globalThis as { sessionStorage?: unknown }).sessionStorage;
      } else {
        Object.defineProperty(globalThis, 'sessionStorage', {
          configurable: true,
          writable: true,
          value: prevStorage,
        });
      }
    }
  });
});
