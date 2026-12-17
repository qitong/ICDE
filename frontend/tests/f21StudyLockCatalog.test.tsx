// @vitest-environment jsdom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { MetadataView } from '../src/components/lineage/LineageView';
import { FileTree } from '../src/components/sidebar/FileTree';
import { UploadModal } from '../src/components/upload/UploadModal';
import { AppProvider, useApp } from '../src/contexts/AppContext';
import { api, ApiError } from '../src/services/api';
import type {
  Dataset,
  DatasetCatalogUpdateRequest,
  DatasetMetadata,
  FilePreview,
  Project,
  ProjectTree,
} from '../src/types';
import { DATASET_TREE_VIEW_MODE_STORAGE_KEY } from '../src/utils/studyLockCatalog';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const SYN_PROJECT_ID = 'syn-proj-f21-ui';

function buildSynProject(overrides?: Partial<Project>): Project {
  return {
    id: SYN_PROJECT_ID,
    name: 'SYN-ONCO-F21-WORKSPACE',
    description: '[SYNTHETIC F21 UI TEST]',
    is_verified_synthetic_lineage_demo: false,
    dataset_count: 2,
    script_count: 0,
    conversation_count: 0,
    created_at: '2026-12-16T00:00:00Z',
    updated_at: '2026-12-16T00:00:00Z',
    ...overrides,
  };
}

function buildSynDataset(overrides: Partial<Dataset> & { id: string; name: string }): Dataset {
  return {
    id: overrides.id,
    name: overrides.name,
    description: overrides.description ?? 'Synthetic clinical dataset',
    type: overrides.type ?? 'RAW',
    file_count: overrides.file_count ?? 1,
    total_size: overrides.total_size ?? 8192,
    row_count: overrides.row_count ?? 80,
    column_count: overrides.column_count ?? 4,
    column_labels: overrides.column_labels ?? {
      SUBJID: 'Subject ID',
      USUBJID: 'Unique Subject Identifier',
      AGE: 'Age (Years)',
      AVAL: 'Analysis Value',
    },
    parse_status: 'parsed',
    parse_error: null,
    files: overrides.files ?? [
      {
        id: `${overrides.id}-file`,
        file_name: `${overrides.id}.csv`,
        original_name: `${overrides.name}.csv`,
        file_type: 'csv',
        file_size: 8192,
        row_count: 80,
        column_count: 4,
        parse_status: 'parsed',
        parse_error: null,
        created_at: '2026-12-16T00:00:00Z',
      },
    ],
    parent_dataset_id: overrides.parent_dataset_id ?? null,
    crf_version: overrides.crf_version ?? 'CRF v1.0',
    source_dataset_id: overrides.source_dataset_id ?? null,
    script_id: overrides.script_id ?? null,
    patient_id_column: overrides.patient_id_column ?? 'SUBJID',
    is_stale: overrides.is_stale ?? false,
    stale_reason: overrides.stale_reason ?? null,
    is_manual: overrides.is_manual ?? false,
    project_id: overrides.project_id ?? SYN_PROJECT_ID,
    study_name: overrides.study_name === undefined ? 'SYNTH-NSCLC-301' : overrides.study_name,
    version_name: overrides.version_name === undefined ? 'IA1-Cut' : overrides.version_name,
    created_at: overrides.created_at ?? '2026-12-16T00:00:00Z',
    updated_at: overrides.updated_at ?? '2026-12-16T00:00:00Z',
  };
}

function buildTreeFromDatasets(projectId: string, datasets: Dataset[]): ProjectTree {
  const byStudy = new Map<string, Map<string, Dataset[]>>();
  for (const ds of datasets) {
    const s = (ds.study_name ?? '').trim() || 'Uncategorized';
    const v = (ds.version_name ?? '').trim() || 'Default';
    if (!byStudy.has(s)) byStudy.set(s, new Map());
    const vMap = byStudy.get(s)!;
    if (!vMap.has(v)) vMap.set(v, []);
    vMap.get(v)!.push(ds);
  }
  return {
    project_id: projectId,
    project_name: 'SYN-ONCO-F21-WORKSPACE',
    studies: Array.from(byStudy.entries()).map(([studyName, vMap]) => ({
      name: studyName,
      versions: Array.from(vMap.entries()).map(([verName, list]) => ({
        name: verName,
        datasets: list.map((d) => ({
          id: d.id,
          name: d.name,
          type: d.type,
          file_count: d.file_count,
          created_at: d.created_at,
          study_name: d.study_name,
          version_name: d.version_name,
          crf_version: d.crf_version,
          patient_id_column: d.patient_id_column,
          is_stale: d.is_stale,
          stale_reason: d.stale_reason,
        })),
      })),
    })),
  };
}

function buildMetadataForDataset(ds: Dataset): DatasetMetadata {
  return {
    dataset: ds,
    ancestors: [],
    descendants: [],
    nodes: [
      {
        id: ds.id,
        name: ds.name,
        type: ds.type,
        version: ds.version_name ?? ds.crf_version,
        is_focused: true,
        is_stale: ds.is_stale,
      },
    ],
    edges: [],
  };
}

function setNativeInputValue(
  element: HTMLInputElement | HTMLTextAreaElement,
  nextValue: string
) {
  const proto =
    element instanceof HTMLTextAreaElement
      ? window.HTMLTextAreaElement.prototype
      : window.HTMLInputElement.prototype;
  const descriptor = Object.getOwnPropertyDescriptor(proto, 'value');
  descriptor?.set?.call(element, nextValue);
  element.dispatchEvent(new Event('input', { bubbles: true }));
  element.dispatchEvent(new Event('change', { bubbles: true }));
}

async function flushMicrotasks() {
  for (let i = 0; i < 4; i++) {
    await act(async () => {
      await Promise.resolve();
    });
  }
}

function CatalogWorkspaceHarness({ focusDatasetId }: { focusDatasetId?: string }) {
  const { state, viewDatasetMetadata } = useApp();
  const initializedRef = React.useRef(false);

  React.useEffect(() => {
    if (initializedRef.current || !focusDatasetId || state.datasets.length === 0) {
      return;
    }
    initializedRef.current = true;
    void viewDatasetMetadata(focusDatasetId);
  }, [focusDatasetId, state.datasets.length, viewDatasetMetadata]);

  return (
    <div className="flex">
      <div data-testid="harness-sidebar">
        <FileTree />
      </div>
      <div data-testid="harness-metadata">
        <MetadataView />
      </div>
    </div>
  );
}

describe('PIS-F21 Study > Lock Version > Dataset Tree, UploadModal Catalog & DatasetMetaPanel Inline Edit', () => {
  let container: HTMLDivElement;
  let root: Root | null = null;

  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    if (root) {
      await act(async () => {
        root?.unmount();
      });
      root = null;
    }
    container.remove();
    vi.restoreAllMocks();
    localStorage.clear();
    sessionStorage.clear();
  });

  it('switches FileTree to Study > Lock Version 3-level view, persists across reload, regroups IA1-Cut -> IA2-Cut on inline PATCH, and surfaces 422 errors without mutating metadata', async () => {
    let liveDatasets: Dataset[] = [
      buildSynDataset({
        id: 'syn-adsl-1',
        name: 'SYNTH_ADSL',
        study_name: 'SYNTH-NSCLC-301',
        version_name: 'IA1-Cut',
        crf_version: 'CRF v1.0',
        patient_id_column: 'SUBJID',
      }),
      buildSynDataset({
        id: 'syn-adae-2',
        name: 'SYNTH_ADAE',
        study_name: 'SYNTH-NSCLC-301',
        version_name: 'Final-DBL',
        crf_version: 'CRF v2.0',
        patient_id_column: 'SUBJID',
      }),
      buildSynDataset({
        id: 'syn-legacy-3',
        name: 'SYNTH_LEGACY_RAW',
        study_name: null,
        version_name: null,
        crf_version: null,
      }),
    ];

    vi.spyOn(api, 'listProjects').mockResolvedValue([buildSynProject({ dataset_count: 3 })]);
    vi.spyOn(api, 'listDatasets').mockImplementation(async () => [...liveDatasets]);
    vi.spyOn(api, 'listScripts').mockResolvedValue([]);
    vi.spyOn(api, 'listReferences').mockResolvedValue([]);
    vi.spyOn(api, 'listConversations').mockResolvedValue([]);
    vi.spyOn(api, 'listUnassignedAssets').mockResolvedValue({
      dataset_count: 0,
      script_count: 0,
      datasets: [],
      scripts: [],
    });
    vi.spyOn(api, 'getProjectTree').mockImplementation(async () =>
      buildTreeFromDatasets(SYN_PROJECT_ID, liveDatasets)
    );
    vi.spyOn(api, 'getDatasetLineage').mockImplementation(async (dsId) => {
      const target = liveDatasets.find((d) => d.id === dsId) ?? liveDatasets[0];
      return buildMetadataForDataset(target);
    });
    const previewSpy = vi.spyOn(api, 'getFilePreview').mockResolvedValue({
      dataset_id: 'syn-adsl-1',
      file_id: 'syn-adsl-1-file',
      file_name: 'SYNTH_ADSL.csv',
      file_type: 'csv',
      parse_status: 'parsed',
      row_count: 80,
      total_rows: 80,
      column_count: 4,
      total_columns: 4,
      offset: 0,
      limit: 50,
      has_more: true,
      columns: [],
      rows: [],
      sample_rows: [],
    } as FilePreview);

    const patchSpy = vi
      .spyOn(api, 'updateDatasetCatalog')
      .mockImplementation(async (dsId: string, payload: DatasetCatalogUpdateRequest) => {
        if (payload.name !== undefined && !payload.name.trim()) {
          throw new ApiError(422, 'EMPTY_DATASET_NAME: Dataset name must not be empty', {
            code: 'EMPTY_DATASET_NAME',
          });
        }
        if (payload.patient_id_column === 'NON_EXISTENT_ID') {
          throw new ApiError(
            422,
            "PATIENT_ID_COLUMN_NOT_FOUND: Column 'NON_EXISTENT_ID' not in parsed header",
            { code: 'PATIENT_ID_COLUMN_NOT_FOUND' }
          );
        }
        liveDatasets = liveDatasets.map((d) =>
          d.id === dsId
            ? {
                ...d,
                ...(payload.name !== undefined ? { name: payload.name } : {}),
                ...(payload.study_name !== undefined ? { study_name: payload.study_name } : {}),
                ...(payload.version_name !== undefined
                  ? { version_name: payload.version_name }
                  : {}),
                ...(payload.crf_version !== undefined ? { crf_version: payload.crf_version } : {}),
                ...(payload.patient_id_column !== undefined
                  ? { patient_id_column: payload.patient_id_column }
                  : {}),
                ...(payload.description !== undefined
                  ? { description: payload.description }
                  : {}),
                updated_at: '2026-12-16T01:00:00Z',
              }
            : d
        );
        return liveDatasets.find((d) => d.id === dsId)!;
      });

    await act(async () => {
      root!.render(
        <AppProvider>
          <CatalogWorkspaceHarness focusDatasetId="syn-adsl-1" />
        </AppProvider>
      );
    });
    await flushMicrotasks();

    // Switch sidebar FileTree to Study > Lock Version mode
    const studyLockBtn = container.querySelector(
      '[data-testid="tree-mode-study-lock-btn"]'
    ) as HTMLButtonElement;
    expect(studyLockBtn).not.toBeNull();
    await act(async () => {
      studyLockBtn.click();
    });
    await flushMicrotasks();

    expect(localStorage.getItem(DATASET_TREE_VIEW_MODE_STORAGE_KEY)).toBe('study_lock');
    expect(
      container.querySelector('[data-testid="catalog-study-folder-SYNTH-NSCLC-301"]')
    ).not.toBeNull();
    expect(
      container.querySelector(
        '[data-testid="catalog-version-folder-SYNTH-NSCLC-301::IA1-Cut"]'
      )
    ).not.toBeNull();
    expect(
      container.querySelector(
        '[data-testid="catalog-version-folder-SYNTH-NSCLC-301::Final-DBL"]'
      )
    ).not.toBeNull();
    expect(
      container.querySelector('[data-testid="catalog-version-folder-Uncategorized::Default"]')
    ).not.toBeNull();

    // Verify BOTH Lock Version and Study folders toggle immediately on the VERY FIRST click and alternate continuously
    const ia1ToggleBtn = container.querySelector(
      '[data-testid="catalog-version-toggle-SYNTH-NSCLC-301::IA1-Cut"]'
    ) as HTMLButtonElement;
    const ia1Chevron = container.querySelector(
      '[data-testid="catalog-version-chevron-SYNTH-NSCLC-301::IA1-Cut"]'
    ) as HTMLElement;
    expect(ia1ToggleBtn.getAttribute('aria-expanded')).toBe('true');
    expect(container.querySelector('[data-testid="catalog-dataset-item-syn-adsl-1"]')).not.toBeNull();

    // Click 1 on Lock Version -> collapses immediately
    await act(async () => {
      ia1ToggleBtn.click();
    });
    expect(ia1ToggleBtn.getAttribute('aria-expanded')).toBe('false');
    expect(container.querySelector('[data-testid="catalog-dataset-item-syn-adsl-1"]')).toBeNull();

    // Click 2 on Lock Version -> expands immediately
    await act(async () => {
      ia1ToggleBtn.click();
    });
    expect(ia1ToggleBtn.getAttribute('aria-expanded')).toBe('true');
    expect(container.querySelector('[data-testid="catalog-dataset-item-syn-adsl-1"]')).not.toBeNull();

    // Click 3 & Click 4 via Lock Version chevron -> collapses then expands cleanly
    await act(async () => {
      ia1Chevron.click();
    });
    expect(ia1ToggleBtn.getAttribute('aria-expanded')).toBe('false');
    expect(container.querySelector('[data-testid="catalog-dataset-item-syn-adsl-1"]')).toBeNull();

    await act(async () => {
      ia1Chevron.click();
    });
    expect(ia1ToggleBtn.getAttribute('aria-expanded')).toBe('true');
    expect(container.querySelector('[data-testid="catalog-dataset-item-syn-adsl-1"]')).not.toBeNull();

    // Now test Study folder 4-click continuous alternation (`true -> false -> true -> false -> true`)
    const studyToggleBtn = container.querySelector(
      '[data-testid="catalog-study-toggle-SYNTH-NSCLC-301"]'
    ) as HTMLButtonElement;
    const studyChevron = container.querySelector(
      '[data-testid="catalog-study-chevron-SYNTH-NSCLC-301"]'
    ) as HTMLElement;
    expect(studyToggleBtn.getAttribute('aria-expanded')).toBe('true');

    // Click 1 on Study -> collapses immediately
    await act(async () => {
      studyToggleBtn.click();
    });
    expect(studyToggleBtn.getAttribute('aria-expanded')).toBe('false');
    expect(
      container.querySelector('[data-testid="catalog-version-folder-SYNTH-NSCLC-301::IA1-Cut"]')
    ).toBeNull();

    // Click 2 on Study -> expands immediately
    await act(async () => {
      studyToggleBtn.click();
    });
    expect(studyToggleBtn.getAttribute('aria-expanded')).toBe('true');
    expect(
      container.querySelector('[data-testid="catalog-version-folder-SYNTH-NSCLC-301::IA1-Cut"]')
    ).not.toBeNull();

    // Click 3 & Click 4 via Study chevron -> collapses then expands cleanly
    await act(async () => {
      studyChevron.click();
    });
    expect(studyToggleBtn.getAttribute('aria-expanded')).toBe('false');
    expect(
      container.querySelector('[data-testid="catalog-version-folder-SYNTH-NSCLC-301::IA1-Cut"]')
    ).toBeNull();

    await act(async () => {
      studyChevron.click();
    });
    expect(studyToggleBtn.getAttribute('aria-expanded')).toBe('true');
    expect(
      container.querySelector('[data-testid="catalog-version-folder-SYNTH-NSCLC-301::IA1-Cut"]')
    ).not.toBeNull();

    // 1. Open inline catalog editor on SYNTH_ADSL and test 422 non-existent PK error banner
    const editBtn = container.querySelector(
      '[data-testid="toggle-catalog-edit-btn"]'
    ) as HTMLButtonElement;
    expect(editBtn).not.toBeNull();
    await act(async () => {
      editBtn.click();
    });

    const pkInput = container.querySelector(
      '[data-testid="catalog-edit-pk-input"]'
    ) as HTMLInputElement;
    const submitBtn = container.querySelector(
      '[data-testid="submit-catalog-edit-btn"]'
    ) as HTMLButtonElement;

    await act(async () => {
      setNativeInputValue(pkInput, 'NON_EXISTENT_ID');
    });
    await act(async () => {
      submitBtn.click();
    });
    await flushMicrotasks();

    expect(
      container.querySelector('[data-testid="catalog-edit-error-code"]')?.textContent
    ).toBe('PATIENT_ID_COLUMN_NOT_FOUND');
    // Original read-only badge remains SUBJID and form stays open for correction
    expect(
      container.querySelector('[data-testid="meta-patient-id-column"]')?.textContent
    ).toBe('SUBJID');
    expect(container.querySelector('[data-testid="catalog-edit-form"]')).not.toBeNull();

    // 2. Fix PK to USUBJID and update Lock Version from IA1-Cut -> IA2-Cut & CRF v1.2
    const verInput = container.querySelector(
      '[data-testid="catalog-edit-version-input"]'
    ) as HTMLInputElement;
    const crfInput = container.querySelector(
      '[data-testid="catalog-edit-crf-input"]'
    ) as HTMLInputElement;

    await act(async () => {
      setNativeInputValue(pkInput, 'USUBJID');
      setNativeInputValue(verInput, 'IA2-Cut');
      setNativeInputValue(crfInput, 'CRF v1.2');
    });
    await act(async () => {
      submitBtn.click();
    });
    await flushMicrotasks();

    expect(patchSpy).toHaveBeenCalledTimes(2);
    expect(container.querySelector('[data-testid="catalog-edit-success-banner"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="meta-version-name"]')?.textContent).toBe(
      'IA2-Cut'
    );
    expect(
      container.querySelector('[data-testid="meta-patient-id-column"]')?.textContent
    ).toBe('USUBJID');

    // Sidebar immediately moved SYNTH_ADSL from IA1-Cut to IA2-Cut!
    expect(
      container.querySelector(
        '[data-testid="catalog-version-folder-SYNTH-NSCLC-301::IA1-Cut"]'
      )
    ).toBeNull();
    expect(
      container.querySelector(
        '[data-testid="catalog-version-folder-SYNTH-NSCLC-301::IA2-Cut"]'
      )
    ).not.toBeNull();

    // Quick 1-click preview button opens FilePreview
    const quickPreviewBtn = container.querySelector(
      '[data-testid="catalog-preview-btn-syn-adsl-1"]'
    ) as HTMLButtonElement;
    await act(async () => {
      quickPreviewBtn.click();
    });
    await flushMicrotasks();
    expect(previewSpy).toHaveBeenCalled();

    // Unmount and remount fresh AppProvider (simulating browser refresh): study_lock view & IA2-Cut persist!
    await act(async () => {
      root!.unmount();
    });
    root = createRoot(container);
    await act(async () => {
      root!.render(
        <AppProvider>
          <FileTree />
        </AppProvider>
      );
    });
    await flushMicrotasks();

    expect(
      container.querySelector('[data-testid="study-lock-catalog-tree"]')
    ).not.toBeNull();
    expect(
      container.querySelector(
        '[data-testid="catalog-version-folder-SYNTH-NSCLC-301::IA2-Cut"]'
      )
    ).not.toBeNull();
  });

  it('submits Study, Lock Version, CRF Version, and Subject PK in UploadModal and rolls back cleanly on invalid PK 422', async () => {
    vi.spyOn(api, 'listProjects').mockResolvedValue([buildSynProject()]);
    vi.spyOn(api, 'listDatasets').mockResolvedValue([]);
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
      project_name: 'SYN-ONCO-F21-WORKSPACE',
      studies: [],
    });

    const createdShell = buildSynDataset({
      id: 'syn-upload-1',
      name: 'SYNTH_ADSL_UPLOAD',
      study_name: 'SYNTH-NSCLC-301',
      version_name: 'IA1-Cut',
      crf_version: 'CRF v1.0',
      patient_id_column: 'SUBJID',
    });

    const createSpy = vi.spyOn(api, 'createDataset').mockResolvedValue(createdShell);
    vi.spyOn(api, 'uploadFiles').mockImplementation(async (_dsId, _files, _pid, _sig, opts) => {
      if (opts?.patientIdColumn === 'BAD_PK_COL') {
        throw new ApiError(
          422,
          "PATIENT_ID_COLUMN_NOT_FOUND: Column 'BAD_PK_COL' does not exist",
          { code: 'PATIENT_ID_COLUMN_NOT_FOUND', dataset_cleaned_up: false }
        );
      }
      return createdShell.files!;
    });
    vi.spyOn(api, 'getFilePreview').mockResolvedValue({
      dataset_id: createdShell.id,
      file_id: createdShell.files![0].id,
      file_name: 'SYNTH_ADSL.csv',
      file_type: 'csv',
      parse_status: 'parsed',
      row_count: 80,
      column_count: 4,
      columns: [],
      sample_rows: [],
    });
    const deleteSpy = vi.spyOn(api, 'deleteDataset').mockResolvedValue(undefined);
    let failPkOnce = true;
    const patchSpy = vi
      .spyOn(api, 'updateDatasetCatalog')
      .mockImplementation(async (_id, payload) => {
        if (failPkOnce && payload.patient_id_column === 'BAD_PK_COL') {
          failPkOnce = false;
          throw new ApiError(
            422,
            "PATIENT_ID_COLUMN_NOT_FOUND: Column 'BAD_PK_COL' does not exist",
            { code: 'PATIENT_ID_COLUMN_NOT_FOUND' }
          );
        }
        return {
          ...createdShell,
          patient_id_column: payload.patient_id_column ?? 'USUBJID',
        };
      });
    vi.spyOn(api, 'getDataset').mockResolvedValue({
      ...createdShell,
      patient_id_column: 'USUBJID',
    });

    const onUploadComplete = vi.fn();
    await act(async () => {
      root!.render(
        <AppProvider>
          <UploadModal isOpen={true} onClose={() => {}} onUploadComplete={onUploadComplete} />
        </AppProvider>
      );
    });
    await flushMicrotasks();

    const nameIn = container.querySelector(
      '[data-testid="upload-dataset-name-input"]'
    ) as HTMLInputElement;
    const studyIn = container.querySelector(
      '[data-testid="upload-study-name-input"]'
    ) as HTMLInputElement;
    const verIn = container.querySelector(
      '[data-testid="upload-version-name-input"]'
    ) as HTMLInputElement;
    const crfIn = container.querySelector(
      '[data-testid="upload-crf-version-input"]'
    ) as HTMLInputElement;
    const pkIn = container.querySelector(
      '[data-testid="upload-patient-id-column-input"]'
    ) as HTMLInputElement;
    const fileIn = container.querySelector(
      '[data-testid="dataset-upload-file-input"]'
    ) as HTMLInputElement;

    const synFile = new File(['SUBJID,USUBJID,AGE\n001,SYN-001,55\n'], 'SYNTH_ADSL.csv', {
      type: 'text/csv',
    });
    Object.defineProperty(fileIn, 'files', {
      value: [synFile],
      configurable: true,
    });

    await act(async () => {
      setNativeInputValue(nameIn, 'SYNTH_ADSL_UPLOAD');
      setNativeInputValue(studyIn, 'SYNTH-NSCLC-301');
      setNativeInputValue(verIn, 'IA1-Cut');
      setNativeInputValue(crfIn, 'CRF v1.0');
      setNativeInputValue(pkIn, 'BAD_PK_COL');
      fileIn.dispatchEvent(new Event('change', { bubbles: true }));
    });

    const uploadBtn = container.querySelector(
      '[data-testid="upload-submit-btn"]'
    ) as HTMLButtonElement;
    await act(async () => {
      uploadBtn.click();
    });
    await flushMicrotasks();

    // First attempt with BAD_PK_COL failed 422 -> rolled back via deleteDataset & returned to 'input' with error banner
    expect(deleteSpy).toHaveBeenCalledWith('syn-upload-1', SYN_PROJECT_ID);
    expect(container.querySelector('[data-testid="upload-error-banner"]')?.textContent).toContain(
      'PATIENT_ID_COLUMN_NOT_FOUND'
    );

    // Second attempt with valid USUBJID -> succeeds and shows catalog summary in preview step
    const retryPkIn = container.querySelector(
      '[data-testid="upload-patient-id-column-input"]'
    ) as HTMLInputElement;
    const retryUploadBtn = container.querySelector(
      '[data-testid="upload-submit-btn"]'
    ) as HTMLButtonElement;
    await act(async () => {
      setNativeInputValue(retryPkIn, 'USUBJID');
    });
    await act(async () => {
      retryUploadBtn.click();
    });
    await flushMicrotasks();

    expect(createSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        name: 'SYNTH_ADSL_UPLOAD',
        study_name: 'SYNTH-NSCLC-301',
        version_name: 'IA1-Cut',
        crf_version: 'CRF v1.0',
        project_id: SYN_PROJECT_ID,
      }),
      expect.any(Object)
    );
    expect(patchSpy).toHaveBeenLastCalledWith(
      'syn-upload-1',
      { patient_id_column: 'USUBJID' },
      SYN_PROJECT_ID,
      expect.any(Object)
    );
    const summaryText =
      container.querySelector('[data-testid="upload-catalog-summary"]')?.textContent ?? '';
    expect(summaryText).toContain('SYNTH-NSCLC-301');
    expect(summaryText).toContain('IA1-Cut');
    expect(summaryText).toContain('CRF v1.0');
    expect(summaryText).toContain('USUBJID');
  });

  it('explicitly warns and provides one-click recoverable cleanup when invalid upload PK rollback deleteDataset fails while preserving pre-existing empty datasets', async () => {
    const preexistingEmptyDataset = buildSynDataset({
      id: 'syn-preexisting-empty-ds',
      name: 'SYNTH_PREEXISTING_EMPTY',
      study_name: 'SYNTH-NSCLC-301',
      version_name: 'IA1-Cut',
      file_count: 0,
      files: [],
    });

    vi.spyOn(api, 'listProjects').mockResolvedValue([buildSynProject()]);
    vi.spyOn(api, 'listDatasets').mockResolvedValue([preexistingEmptyDataset]);
    vi.spyOn(api, 'listScripts').mockResolvedValue([]);
    vi.spyOn(api, 'listReferences').mockResolvedValue([]);
    vi.spyOn(api, 'listConversations').mockResolvedValue([]);
    vi.spyOn(api, 'listUnassignedAssets').mockResolvedValue({
      dataset_count: 0,
      script_count: 0,
      datasets: [],
      scripts: [],
    });
    vi.spyOn(api, 'getProjectTree').mockResolvedValue(
      buildTreeFromDatasets(SYN_PROJECT_ID, [preexistingEmptyDataset])
    );

    let createCount = 0;
    const createSpy = vi.spyOn(api, 'createDataset').mockImplementation(async (opts) => {
      expect(opts.ephemeral_upload_shell).toBe(true);
      createCount += 1;
      const shellId = `syn-cleanup-shell-${createCount}`;
      return {
        ...buildSynDataset({
          id: shellId,
          name: opts.name,
          study_name: opts.study_name ?? 'SYNTH-NSCLC-301',
          version_name: opts.version_name ?? 'IA1-Cut',
        }),
        upload_cleanup_token: `syn-token-${shellId}`,
      };
    });
    vi.spyOn(api, 'uploadFiles').mockImplementation(async (dsId, _files, _pid, _sig, opts) => {
      if (opts?.patientIdColumn === 'BAD_PK_COL') {
        throw new ApiError(
          422,
          "PATIENT_ID_COLUMN_NOT_FOUND: Column 'BAD_PK_COL' does not exist in parsed header",
          { code: 'PATIENT_ID_COLUMN_NOT_FOUND', dataset_cleaned_up: false }
        );
      }
      return buildSynDataset({ id: dsId, name: 'SYNTH_ADSL' }).files!;
    });
    vi.spyOn(api, 'getFilePreview').mockResolvedValue({
      dataset_id: 'syn-cleanup-shell-2',
      file_id: 'syn-cleanup-shell-2-file',
      file_name: 'SYNTH_ADSL.csv',
      file_type: 'csv',
      parse_status: 'parsed',
      row_count: 80,
      column_count: 4,
      columns: [],
      sample_rows: [],
    });

    let failDeleteOnce = true;
    const deleteSpy = vi.spyOn(api, 'deleteDataset').mockImplementation(async (targetId) => {
      expect(targetId).not.toBe('syn-preexisting-empty-ds');
      if (failDeleteOnce) {
        failDeleteOnce = false;
        throw new ApiError(503, 'SYN simulated deleteDataset network failure', {
          code: 'CLEANUP_UNAVAILABLE',
        });
      }
    });

    vi.spyOn(api, 'updateDatasetCatalog').mockImplementation(async (dsId, payload) => {
      if (payload.patient_id_column === 'BAD_PK_COL') {
        throw new ApiError(
          422,
          "PATIENT_ID_COLUMN_NOT_FOUND: Column 'BAD_PK_COL' does not exist",
          { code: 'PATIENT_ID_COLUMN_NOT_FOUND' }
        );
      }
      return buildSynDataset({
        id: dsId,
        name: 'SYNTH_ADSL_RECOVERY',
        patient_id_column: payload.patient_id_column ?? 'USUBJID',
      });
    });
    vi.spyOn(api, 'getDataset').mockImplementation(async (dsId) =>
      buildSynDataset({
        id: dsId,
        name: 'SYNTH_ADSL_RECOVERY',
        patient_id_column: 'USUBJID',
      })
    );

    await act(async () => {
      root!.render(
        <AppProvider>
          <UploadModal isOpen={true} onClose={() => {}} onUploadComplete={() => {}} />
        </AppProvider>
      );
    });
    await flushMicrotasks();

    const nameIn = container.querySelector(
      '[data-testid="upload-dataset-name-input"]'
    ) as HTMLInputElement;
    const pkIn = container.querySelector(
      '[data-testid="upload-patient-id-column-input"]'
    ) as HTMLInputElement;
    const fileIn = container.querySelector(
      '[data-testid="dataset-upload-file-input"]'
    ) as HTMLInputElement;

    const synFile = new File(['SUBJID,USUBJID\n001,SYN-001\n'], 'SYNTH_ADSL.csv', {
      type: 'text/csv',
    });
    Object.defineProperty(fileIn, 'files', {
      value: [synFile],
      configurable: true,
    });

    await act(async () => {
      setNativeInputValue(nameIn, 'SYNTH_ADSL_RECOVERY');
      setNativeInputValue(pkIn, 'BAD_PK_COL');
      fileIn.dispatchEvent(new Event('change', { bubbles: true }));
    });

    const uploadBtn = container.querySelector(
      '[data-testid="upload-submit-btn"]'
    ) as HTMLButtonElement;
    await act(async () => {
      uploadBtn.click();
    });
    await flushMicrotasks();

    // Error banner is NOT silent about cleanup failure, and dedicated recovery banner + button appear
    const errText = container.querySelector('[data-testid="upload-error-banner"]')?.textContent ?? '';
    expect(errText).toContain('PATIENT_ID_COLUMN_NOT_FOUND');
    expect(errText).toContain('SYN simulated deleteDataset network failure');

    const recoveryBanner = container.querySelector(
      '[data-testid="upload-cleanup-recovery-banner"]'
    );
    expect(recoveryBanner).not.toBeNull();
    expect(recoveryBanner?.textContent).toContain('syn-cleanup-shell-1');

    // Click one-click "重试清理残留数据集" recovery button
    const retryCleanupBtn = container.querySelector(
      '[data-testid="upload-retry-cleanup-btn"]'
    ) as HTMLButtonElement;
    expect(retryCleanupBtn).not.toBeNull();
    await act(async () => {
      retryCleanupBtn.click();
    });
    await flushMicrotasks();

    expect(deleteSpy).toHaveBeenCalledTimes(2);
    expect(deleteSpy).toHaveBeenLastCalledWith('syn-cleanup-shell-1', SYN_PROJECT_ID, {
      uploadCleanupToken: 'syn-token-syn-cleanup-shell-1',
    });
    expect(container.querySelector('[data-testid="upload-cleanup-recovery-banner"]')).toBeNull();
    expect(
      container.querySelector('[data-testid="upload-cleanup-recovered-banner"]')?.textContent
    ).toContain('已成功清理残留的临时数据集');

    // Now correct PK to USUBJID and complete upload
    const retryPkIn = container.querySelector(
      '[data-testid="upload-patient-id-column-input"]'
    ) as HTMLInputElement;
    const retrySubmitBtn = container.querySelector(
      '[data-testid="upload-submit-btn"]'
    ) as HTMLButtonElement;
    await act(async () => {
      setNativeInputValue(retryPkIn, 'USUBJID');
    });
    await act(async () => {
      retrySubmitBtn.click();
    });
    await flushMicrotasks();

    expect(createSpy).toHaveBeenCalledTimes(2);
    expect(
      container.querySelector('[data-testid="upload-catalog-summary"]')?.textContent
    ).toContain('USUBJID');
  });

  it('retains persisted dataset & files without calling deleteDataset when post-commit catalog PATCH fails, and recovers catalog metadata in place via UploadModal recovery UI', async () => {
    vi.spyOn(api, 'listProjects').mockResolvedValue([buildSynProject()]);
    vi.spyOn(api, 'listDatasets').mockResolvedValue([]);
    vi.spyOn(api, 'listScripts').mockResolvedValue([]);
    vi.spyOn(api, 'listReferences').mockResolvedValue([]);
    vi.spyOn(api, 'listConversations').mockResolvedValue([]);
    vi.spyOn(api, 'listUnassignedAssets').mockResolvedValue({
      dataset_count: 0,
      script_count: 0,
      datasets: [],
      scripts: [],
    });
    vi.spyOn(api, 'getProjectTree').mockResolvedValue(buildTreeFromDatasets(SYN_PROJECT_ID, []));

    const createSpy = vi.spyOn(api, 'createDataset').mockImplementation(async (opts) => ({
      ...buildSynDataset({
        id: 'syn-persisted-ds-1',
        name: opts.name,
        study_name: opts.study_name ?? 'SYNTH-NSCLC-301',
        version_name: opts.version_name ?? 'IA1-Cut',
        crf_version: opts.crf_version ?? 'CRF v1.0',
        patient_id_column: 'SUBJID',
      }),
      upload_cleanup_token: 'syn-tok-persisted-1',
    }));

    // Files land and lock successfully on the server (`200 OK`)!
    vi.spyOn(api, 'uploadFiles').mockResolvedValue(
      buildSynDataset({ id: 'syn-persisted-ds-1', name: 'SYNTH_PERSISTED_ADSL' }).files!
    );
    vi.spyOn(api, 'getFilePreview').mockResolvedValue({
      dataset_id: 'syn-persisted-ds-1',
      file_id: 'syn-persisted-ds-1-file',
      file_name: 'SYNTH_PERSISTED_ADSL.csv',
      file_type: 'csv',
      parse_status: 'parsed',
      row_count: 80,
      column_count: 3,
      columns: [
        {
          name: 'SUBJID',
          data_type: 'text',
          non_null_count: 80,
          unique_count: 80,
          sample_values: [],
        },
        {
          name: 'USUBJID',
          data_type: 'text',
          non_null_count: 80,
          unique_count: 80,
          sample_values: [],
        },
        {
          name: 'AGE',
          data_type: 'numeric',
          non_null_count: 80,
          unique_count: 42,
          sample_values: [],
        },
      ],
      sample_rows: [],
    });

    const deleteSpy = vi.spyOn(api, 'deleteDataset').mockResolvedValue();

    let patchAttempts = 0;
    const patchSpy = vi
      .spyOn(api, 'updateDatasetCatalog')
      .mockImplementation(async (dsId, payload) => {
        patchAttempts += 1;
        if (patchAttempts === 1 || payload.patient_id_column === 'TYPO_PK_AFTER_COMMIT') {
          throw new ApiError(
            422,
            "PATIENT_ID_COLUMN_NOT_FOUND: Column 'TYPO_PK_AFTER_COMMIT' does not exist",
            { code: 'PATIENT_ID_COLUMN_NOT_FOUND' }
          );
        }
        return buildSynDataset({
          id: dsId,
          name: 'SYNTH_PERSISTED_ADSL',
          study_name: payload.study_name ?? 'SYNTH-NSCLC-301',
          version_name: payload.version_name ?? 'IA2-Cut',
          crf_version: payload.crf_version ?? 'CRF v2.0',
          patient_id_column: payload.patient_id_column ?? 'USUBJID',
        });
      });

    vi.spyOn(api, 'getDataset').mockResolvedValue(
      buildSynDataset({
        id: 'syn-persisted-ds-1',
        name: 'SYNTH_PERSISTED_ADSL',
        study_name: 'SYNTH-NSCLC-301',
        version_name: 'IA1-Cut',
        crf_version: 'CRF v1.0',
        patient_id_column: 'SUBJID',
      })
    );

    const onCloseSpy = vi.fn();
    const onCompleteSpy = vi.fn();

    await act(async () => {
      root!.render(
        <AppProvider>
          <UploadModal isOpen={true} onClose={onCloseSpy} onUploadComplete={onCompleteSpy} />
        </AppProvider>
      );
    });
    await flushMicrotasks();

    const nameIn = container.querySelector(
      '[data-testid="upload-dataset-name-input"]'
    ) as HTMLInputElement;
    const studyIn = container.querySelector(
      '[data-testid="upload-study-name-input"]'
    ) as HTMLInputElement;
    const verIn = container.querySelector(
      '[data-testid="upload-version-name-input"]'
    ) as HTMLInputElement;
    const crfIn = container.querySelector(
      '[data-testid="upload-crf-version-input"]'
    ) as HTMLInputElement;
    const pkIn = container.querySelector(
      '[data-testid="upload-patient-id-column-input"]'
    ) as HTMLInputElement;
    const fileIn = container.querySelector(
      '[data-testid="dataset-upload-file-input"]'
    ) as HTMLInputElement;

    const synFile = new File(['SUBJID,USUBJID,AGE\n001,SYN-001,55\n'], 'SYNTH_PERSISTED_ADSL.csv', {
      type: 'text/csv',
    });
    Object.defineProperty(fileIn, 'files', {
      value: [synFile],
      configurable: true,
    });

    await act(async () => {
      setNativeInputValue(nameIn, 'SYNTH_PERSISTED_ADSL');
      setNativeInputValue(studyIn, 'SYNTH-NSCLC-301');
      setNativeInputValue(verIn, 'IA1-Cut');
      setNativeInputValue(crfIn, 'CRF v1.0');
      setNativeInputValue(pkIn, 'TYPO_PK_AFTER_COMMIT');
      fileIn.dispatchEvent(new Event('change', { bubbles: true }));
    });

    const uploadBtn = container.querySelector(
      '[data-testid="upload-submit-btn"]'
    ) as HTMLButtonElement;
    await act(async () => {
      uploadBtn.click();
    });
    await flushMicrotasks();

    // Critical invariant: files ALREADY landed -> deleteDataset MUST NEVER be called!
    expect(deleteSpy).not.toHaveBeenCalled();
    expect(createSpy).toHaveBeenCalledTimes(1);

    // Post-commit catalog recovery banner renders in preview step (NOT pre-commit cleanup banner!)
    expect(container.querySelector('[data-testid="upload-cleanup-recovery-banner"]')).toBeNull();
    const postCommitBanner = container.querySelector(
      '[data-testid="upload-postcommit-catalog-recovery-banner"]'
    );
    expect(postCommitBanner).not.toBeNull();
    expect(postCommitBanner?.textContent).toContain('数据文件已安全落库并锁定只读（未执行删除）');
    expect(postCommitBanner?.textContent).toContain('PATIENT_ID_COLUMN_NOT_FOUND');

    // Click detected header column chip `USUBJID`, adjust Lock Version to `IA2-Cut`, and retry catalog PATCH in place!
    const usubjidChip = container.querySelector(
      '[data-testid="upload-postcommit-column-chip-USUBJID"]'
    ) as HTMLButtonElement;
    expect(usubjidChip).not.toBeNull();
    const recVerIn = container.querySelector(
      '[data-testid="upload-postcommit-version-input"]'
    ) as HTMLInputElement;
    await act(async () => {
      usubjidChip.click();
      setNativeInputValue(recVerIn, 'IA2-Cut');
    });

    const retryCatalogBtn = container.querySelector(
      '[data-testid="upload-retry-catalog-btn"]'
    ) as HTMLButtonElement;
    expect(retryCatalogBtn).not.toBeNull();
    await act(async () => {
      retryCatalogBtn.click();
    });
    await flushMicrotasks();

    expect(deleteSpy).not.toHaveBeenCalled();
    expect(createSpy).toHaveBeenCalledTimes(1); // Recovered on the exact same dataset ID!
    expect(patchSpy).toHaveBeenCalledTimes(2);
    expect(patchSpy).toHaveBeenLastCalledWith(
      'syn-persisted-ds-1',
      expect.objectContaining({
        study_name: 'SYNTH-NSCLC-301',
        version_name: 'IA2-Cut',
        crf_version: 'CRF v1.0',
        patient_id_column: 'USUBJID',
      }),
      SYN_PROJECT_ID
    );
    expect(
      container.querySelector('[data-testid="upload-postcommit-catalog-recovery-banner"]')
    ).toBeNull();
    expect(
      container.querySelector('[data-testid="upload-postcommit-catalog-recovered-banner"]')
        ?.textContent
    ).toContain('编目元数据已成功恢复并保存');
    const summaryText =
      container.querySelector('[data-testid="upload-catalog-summary"]')?.textContent ?? '';
    expect(summaryText).toContain('IA2-Cut');
    expect(summaryText).toContain('USUBJID');
  });

  it('never calls deleteDataset or prompts delete-retry when uploadFiles encounters post-commit 500 or ambiguous network failure', async () => {
    vi.spyOn(api, 'listProjects').mockResolvedValue([buildSynProject()]);
    vi.spyOn(api, 'listDatasets').mockResolvedValue([]);
    vi.spyOn(api, 'listScripts').mockResolvedValue([]);
    vi.spyOn(api, 'listReferences').mockResolvedValue([]);
    vi.spyOn(api, 'listConversations').mockResolvedValue([]);
    vi.spyOn(api, 'listUnassignedAssets').mockResolvedValue({
      dataset_count: 0,
      script_count: 0,
      datasets: [],
      scripts: [],
    });
    vi.spyOn(api, 'getProjectTree').mockResolvedValue(buildTreeFromDatasets(SYN_PROJECT_ID, []));

    let createSeq = 0;
    vi.spyOn(api, 'createDataset').mockImplementation(async (opts) => {
      createSeq += 1;
      return {
        ...buildSynDataset({
          id: `syn-uncertain-ui-${createSeq}`,
          name: opts.name,
          study_name: opts.study_name ?? 'SYNTH-NSCLC-301',
          version_name: opts.version_name ?? 'IA2-Cut',
          file_count: 0,
          files: [],
        }),
        upload_cleanup_token: `syn-tok-ui-${createSeq}`,
      };
    });

    vi.spyOn(api, 'uploadFiles').mockRejectedValue(
      new ApiError(500, 'SYN post-commit response failure', { code: 'INTERNAL_ERROR' })
    );

    let probeShouldSucceedAsCommitted = false;
    vi.spyOn(api, 'getDataset').mockImplementation(async (dsId) => {
      if (!probeShouldSucceedAsCommitted) {
        throw new ApiError(503, 'SYN probe temporarily unreachable', { code: 'PROBE_UNAVAILABLE' });
      }
      return buildSynDataset({
        id: dsId,
        name: 'SYNTH_UNCERTAIN_ADSL',
        study_name: 'SYNTH-NSCLC-301',
        version_name: 'IA2-Cut',
        patient_id_column: 'USUBJID',
        file_count: 1,
      });
    });

    vi.spyOn(api, 'getFilePreview').mockResolvedValue({
      dataset_id: 'syn-uncertain-ui-2',
      file_id: 'syn-uncertain-ui-2-file',
      file_name: 'SYNTH_UNCERTAIN_ADSL.csv',
      file_type: 'csv',
      parse_status: 'parsed',
      row_count: 30,
      column_count: 2,
      columns: [],
      sample_rows: [],
    });
    const deleteSpy = vi.spyOn(api, 'deleteDataset').mockResolvedValue();

    await act(async () => {
      root!.render(
        <AppProvider>
          <UploadModal isOpen={true} onClose={() => {}} onUploadComplete={() => {}} />
        </AppProvider>
      );
    });
    await flushMicrotasks();

    const nameIn = container.querySelector(
      '[data-testid="upload-dataset-name-input"]'
    ) as HTMLInputElement;
    const pkIn = container.querySelector(
      '[data-testid="upload-patient-id-column-input"]'
    ) as HTMLInputElement;
    const fileIn = container.querySelector(
      '[data-testid="dataset-upload-file-input"]'
    ) as HTMLInputElement;
    const synFile = new File(['SUBJID,USUBJID\n001,SYN-001\n'], 'SYNTH_UNCERTAIN_ADSL.csv', {
      type: 'text/csv',
    });
    Object.defineProperty(fileIn, 'files', {
      value: [synFile],
      configurable: true,
    });

    await act(async () => {
      setNativeInputValue(nameIn, 'SYNTH_UNCERTAIN_ADSL');
      setNativeInputValue(pkIn, 'USUBJID');
      fileIn.dispatchEvent(new Event('change', { bubbles: true }));
    });

    // Attempt 1: uploadFiles -> 500 AND getDataset -> 503 (true response uncertainty):
    // MUST NOT call deleteDataset and MUST NOT render `upload-cleanup-recovery-banner`!
    const uploadBtn = container.querySelector(
      '[data-testid="upload-submit-btn"]'
    ) as HTMLButtonElement;
    await act(async () => {
      uploadBtn.click();
    });
    await flushMicrotasks();

    expect(deleteSpy).not.toHaveBeenCalled();
    expect(container.querySelector('[data-testid="upload-cleanup-recovery-banner"]')).toBeNull();
    expect(container.querySelector('[data-testid="upload-retry-cleanup-btn"]')).toBeNull();
    expect(container.querySelector('[data-testid="upload-error-banner"]')?.textContent).toContain(
      '未执行自动删除'
    );

    // Attempt 2: uploadFiles -> 500 (post-commit refresh failure) while getDataset -> 200 (file_count: 1):
    // Automatically recovers into preview without calling deleteDataset!
    probeShouldSucceedAsCommitted = true;
    const retryUploadBtn = container.querySelector(
      '[data-testid="upload-submit-btn"]'
    ) as HTMLButtonElement;
    await act(async () => {
      retryUploadBtn.click();
    });
    await flushMicrotasks();

    expect(deleteSpy).not.toHaveBeenCalled();
    expect(container.querySelector('[data-testid="upload-cleanup-recovery-banner"]')).toBeNull();
    const summary =
      container.querySelector('[data-testid="upload-catalog-summary"]')?.textContent ?? '';
    expect(summary).toContain('IA2-Cut');
    expect(summary).toContain('USUBJID');
  });
});
