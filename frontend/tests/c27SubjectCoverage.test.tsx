// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SubjectCoverageModal } from '../src/components/modals/SubjectCoverageModal';
import type { Dataset, DatasetFile } from '../src/types';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const mocks = vi.hoisted(() => ({
  projectId: 'SYN-P-A',
  requests: [] as Array<{ payload: unknown; resolve: (value: Response) => void }>,
  close: vi.fn(),
  viewFile: vi.fn(),
  setActiveTab: vi.fn(),
}));

vi.mock('../src/contexts/AppContext', () => ({
  useApp: () => ({
    state: { currentProjectId: mocks.projectId },
    viewFile: mocks.viewFile,
    setActiveTab: mocks.setActiveTab,
  }),
}));
vi.mock('../src/services/api', () => ({ api: {
  listDatasets: () => Promise.resolve(syntheticDatasets),
} }));
vi.mock('../src/utils/clientAuth', () => ({
  authenticatedFetch: (_input: unknown, init?: RequestInit) => new Promise<Response>((resolve) => {
    mocks.requests.push({ payload: JSON.parse(String(init?.body)), resolve });
  }),
}));

function file(id: string): DatasetFile {
  return {
    id, file_name: `${id}.csv`, original_name: `${id}.csv`, file_type: 'csv',
    file_size: 10, row_count: 5, column_count: 2, column_labels: { SUBJID: null, ALTID: null },
    parse_status: 'parsed', parse_error: null, created_at: '2026-12-21T00:00:00Z',
  };
}

function dataset(id: string, project = 'SYN-P-A', version = 'SYN-FINAL'): Dataset {
  return {
    id, name: id, description: null, type: 'RAW', file_count: 1, total_size: 10,
    row_count: 5, column_count: 2, files: [file(`${id}-file`)],
    parent_dataset_id: null, crf_version: null, source_dataset_id: null, script_id: null,
    patient_id_column: 'SUBJID', is_stale: false, stale_reason: null, is_manual: false,
    project_id: project, study_name: 'SYN-TRIAL', version_name: version,
    created_at: '2026-12-21T00:00:00Z', updated_at: '2026-12-21T00:00:00Z',
  };
}

const syntheticDatasets = [
  dataset('SYN-ADSL'), dataset('SYN-ADAE'),
  dataset('SYN-OTHER-PROJECT', 'SYN-P-B'), dataset('SYN-IA1', 'SYN-P-A', 'SYN-IA1'),
];

function change(select: HTMLSelectElement, value: string) {
  select.value = value;
  select.dispatchEvent(new Event('change', { bubbles: true }));
}

function counts(datasetId: string) {
  return {
    dataset_id: datasetId, dataset_name: datasetId, file_id: `${datasetId}-file`,
    file_name: `${datasetId}-file.csv`, key_column: 'SUBJID', is_stale: false,
    row_count: 5, unique_key_count: 3, matched_count: 2, anchor_missing_count: 3,
    table_only_count: 1, empty_key_row_count: 1, duplicate_extra_row_count: 1,
    coverage_numerator: 2, coverage_denominator: 5,
  };
}

function anchorCounts() {
  return {
    dataset_id: 'SYN-ADSL', dataset_name: 'SYN-ADSL', file_id: 'SYN-ADSL-file',
    file_name: 'SYN-ADSL-file.csv', key_column: 'SUBJID', is_stale: false,
    row_count: 5, unique_key_count: 5, empty_key_row_count: 0,
    duplicate_extra_row_count: 0,
  };
}

function successResponse() {
  return new Response(JSON.stringify({
    project_id: 'SYN-P-A', anchor: anchorCounts(), tables: [counts('SYN-ADAE')],
    common_coverage_count: 2, common_coverage_denominator: 5,
  }), { status: 200, headers: { 'Content-Type': 'application/json' } });
}

afterEach(() => {
  document.body.innerHTML = '';
  mocks.requests.length = 0;
  mocks.projectId = 'SYN-P-A';
  mocks.close.mockClear();
  mocks.viewFile.mockClear();
  mocks.setActiveTab.mockClear();
});

describe('SYN-COVER-01/02 modal', () => {
  it('uses only scoped file/header metadata and drops superseded and cross-project results', async () => {
    const host = document.createElement('div');
    document.body.append(host);
    const root = createRoot(host);
    const render = () => root.render(<SubjectCoverageModal studyName="SYN-TRIAL" versionName="SYN-FINAL" onClose={mocks.close} />);
    await act(async () => render());
    const anchor = host.querySelector<HTMLSelectElement>('[data-testid="subject-coverage-anchor-file"]')!;
    const companion = host.querySelector<HTMLSelectElement>('[data-testid="subject-coverage-table-0-file"]')!;
    expect(anchor.options.length).toBe(3); // blank + two exact-scope files
    await act(async () => {
      change(anchor, 'SYN-ADSL-file');
      change(companion, 'SYN-ADAE-file');
    });
    const preview = host.querySelector<HTMLButtonElement>('[data-testid="subject-coverage-preview"]')!;
    expect(preview.disabled).toBe(false);
    await act(async () => preview.click());
    expect(mocks.requests).toHaveLength(1);
    expect(mocks.requests[0].payload).toEqual({
      project_id: 'SYN-P-A', study_name: 'SYN-TRIAL', version_name: 'SYN-FINAL',
      anchor: { dataset_id: 'SYN-ADSL', file_id: 'SYN-ADSL-file', key_column: 'SUBJID' },
      tables: [{ dataset_id: 'SYN-ADAE', file_id: 'SYN-ADAE-file', key_column: 'SUBJID' }],
    });
    await act(async () => {
      change(host.querySelector<HTMLSelectElement>('[data-testid="subject-coverage-table-0-key"]')!, 'ALTID');
    });
    await act(async () => preview.click());
    expect(mocks.requests).toHaveLength(2);
    await act(async () => mocks.requests[0].resolve(successResponse()));
    expect(host.querySelector('[data-testid="subject-coverage-results"]')).toBeNull();
    await act(async () => mocks.requests[1].resolve(successResponse()));
    const anchorSummary = host.querySelector('[data-testid="subject-coverage-anchor-summary"]');
    expect(anchorSummary?.textContent).toContain('锚表基数 5 个非缺失唯一键');
    expect(anchorSummary?.textContent).not.toContain('覆盖率');
    expect(anchorSummary?.textContent).not.toContain('100.0%');
    expect(host.textContent).toContain('2/5 = 40.0%');
    expect(host.textContent).toContain('全部伴随表共同覆盖：2/5');
    mocks.projectId = 'SYN-P-B';
    await act(async () => render());
    expect(host.querySelector('[data-testid="subject-coverage-results"]')).toBeNull();
    expect(mocks.close).toHaveBeenCalled();
    await act(async () => root.unmount());
  });

  it('shows the structured SYN-COVER-02 anchor rejection without exposing keys', async () => {
    const host = document.createElement('div');
    document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<SubjectCoverageModal studyName="SYN-TRIAL" versionName="SYN-FINAL" onClose={mocks.close} />));
    await act(async () => {
      change(host.querySelector<HTMLSelectElement>('[data-testid="subject-coverage-anchor-file"]')!, 'SYN-ADSL-file');
      change(host.querySelector<HTMLSelectElement>('[data-testid="subject-coverage-table-0-file"]')!, 'SYN-ADAE-file');
    });
    await act(async () => host.querySelector<HTMLButtonElement>('[data-testid="subject-coverage-preview"]')!.click());
    await act(async () => mocks.requests[0].resolve(new Response(JSON.stringify({
      code: 'DUPLICATE_ANCHOR_KEY',
      detail: { code: 'DUPLICATE_ANCHOR_KEY', message: 'DUPLICATE_ANCHOR_KEY: 锚表受试者键必须一人一行且唯一', sample_key: 'SYN-SECRET-KEY' },
    }), { status: 422, headers: { 'Content-Type': 'application/json' } })));
    const alert = host.querySelector('[role="alert"]');
    expect(alert?.textContent).toContain('DUPLICATE_ANCHOR_KEY: 锚表受试者键必须一人一行且唯一');
    expect(alert?.textContent).not.toContain('SYN-SECRET-KEY');
    expect(alert?.textContent).not.toContain('HTTP 422');
    expect(host.querySelector('[data-testid="subject-coverage-results"]')).toBeNull();
    await act(async () => root.unmount());
  });
});
