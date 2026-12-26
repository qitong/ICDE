// @vitest-environment jsdom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { FileTree } from '../src/components/sidebar/FileTree';
import { Canvas } from '../src/components/workspace/Canvas';
import { TabBar } from '../src/components/workspace/TabBar';
import { AppProvider, useApp } from '../src/contexts/AppContext';
import { api } from '../src/services/api';
import type {
  Dataset,
  DatasetFile,
  DatasetVariablesResponse,
  Project,
  ProjectTree,
} from '../src/types';
import { DATASET_TREE_VIEW_MODE_STORAGE_KEY } from '../src/utils/studyLockCatalog';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const PROJECT_A = 'syn-inventory-project-a';
const PROJECT_B = 'syn-inventory-project-b';

const TRACKED_STORAGE_KEYS = [
  DATASET_TREE_VIEW_MODE_STORAGE_KEY,
  'icde_current_project_id',
  'icde_sidebar_width',
  'icde_active_conversations_by_project',
];

function buildProject(id: string, name: string): Project {
  return {
    id,
    name,
    description: '[SYNTHETIC INVENTORY]',
    is_verified_synthetic_lineage_demo: false,
    dataset_count: 1,
    script_count: 0,
    conversation_count: 0,
    created_at: '2026-12-17T00:00:00Z',
    updated_at: '2026-12-17T00:00:00Z',
  };
}

function buildFile(
  id: string,
  originalName: string,
  fileType: string
): DatasetFile {
  return {
    id,
    file_name: originalName || `${id}.bin`,
    original_name: originalName,
    file_type: fileType,
    file_size: 256,
    row_count: 4,
    column_count: 2,
    parse_status: 'parsed',
    parse_error: null,
    created_at: '2026-12-17T00:00:00Z',
  };
}

function buildDataset(
  overrides: Partial<Dataset> & { id: string; name: string }
): Dataset {
  const files =
    overrides.files ??
    [buildFile(`${overrides.id}-file`, `${overrides.name}.csv`, 'csv')];
  return {
    id: overrides.id,
    name: overrides.name,
    description: 'Synthetic lock inventory dataset',
    type: overrides.type ?? 'RAW',
    file_count: overrides.file_count ?? files.length,
    total_size: 256,
    row_count: overrides.row_count ?? 4,
    column_count: overrides.column_count ?? 2,
    parse_status: 'parsed',
    parse_error: null,
    files,
    parent_dataset_id: null,
    crf_version: overrides.crf_version ?? 'CRF-SYN',
    source_dataset_id: null,
    script_id: null,
    patient_id_column: 'SUBJID',
    is_stale: false,
    stale_reason: null,
    is_manual: false,
    project_id: overrides.project_id === undefined ? PROJECT_A : overrides.project_id,
    study_name: overrides.study_name === undefined ? 'SYN-A' : overrides.study_name,
    version_name: overrides.version_name === undefined ? 'IA1' : overrides.version_name,
    created_at: overrides.created_at ?? '2026-12-17T00:00:00Z',
    updated_at: '2026-12-17T00:00:00Z',
  };
}

function buildTree(projectId: string, datasets: Dataset[], extraVersions: string[] = []): ProjectTree {
  const byStudy = new Map<string, Map<string, Dataset[]>>();
  for (const item of datasets) {
    if (item.project_id !== projectId) continue;
    const study = (item.study_name ?? '').trim() || 'Uncategorized';
    const version = (item.version_name ?? '').trim() || 'Default';
    if (!byStudy.has(study)) byStudy.set(study, new Map());
    const versions = byStudy.get(study)!;
    if (!versions.has(version)) versions.set(version, []);
    versions.get(version)!.push(item);
  }
  for (const versionName of extraVersions) {
    if (!byStudy.has('SYN-A')) byStudy.set('SYN-A', new Map());
    const versions = byStudy.get('SYN-A')!;
    if (!versions.has(versionName)) versions.set(versionName, []);
  }
  return {
    project_id: projectId,
    project_name: projectId,
    studies: Array.from(byStudy.entries()).map(([studyName, versions]) => ({
      name: studyName,
      versions: Array.from(versions.entries()).map(([versionName, list]) => ({
        name: versionName,
        datasets: list.map((item) => ({
          id: item.id,
          name: item.name,
          type: item.type,
          file_count: item.file_count,
          created_at: item.created_at,
          study_name: item.study_name,
          version_name: item.version_name,
        })),
      })),
    })),
  };
}

const positiveDatasets: Dataset[] = [
  buildDataset({
    id: 'ia1-adsl',
    name: 'ADSL_IA1',
    version_name: 'IA1',
    files: [buildFile('f-adsl-ia1', 'ADSL.xpt', 'xpt')],
  }),
  buildDataset({
    id: 'ia1-old',
    name: 'OLD_IA1',
    version_name: 'IA1',
    files: [buildFile('f-old', 'OLD.csv', 'csv')],
  }),
  buildDataset({
    id: 'final-adsl',
    name: 'ADSL_FINAL',
    version_name: 'FINAL',
    files: [buildFile('f-adsl-final', 'ADSL.xpt', 'xpt')],
  }),
  buildDataset({
    id: 'final-new',
    name: 'NEW_FINAL',
    version_name: 'FINAL',
    files: [buildFile('f-new', 'NEW.parquet', 'parquet')],
  }),
  buildDataset({
    id: 'legacy-blank',
    name: 'LEGACY_BLANK',
    study_name: null,
    version_name: null,
    files: [buildFile('f-legacy', 'EXTRA.csv', 'csv')],
  }),
  buildDataset({
    id: 'project-b-adsl',
    name: 'B_ADSL',
    project_id: PROJECT_B,
    files: [buildFile('f-b-adsl', 'ADSL.xpt', 'xpt'), buildFile('f-b-extra', 'EXTRA.csv', 'csv')],
  }),
  buildDataset({
    id: 'unassigned-extra',
    name: 'UNASSIGNED_EXTRA',
    project_id: null,
    files: [buildFile('f-unassigned', 'EXTRA.csv', 'csv')],
  }),
];

async function flush() {
  for (let i = 0; i < 8; i += 1) {
    await act(async () => {
      await Promise.resolve();
    });
  }
}

async function waitFor(predicate: () => boolean, label: string) {
  for (let attempt = 0; attempt < 40; attempt += 1) {
    await flush();
    if (predicate()) return;
  }
  throw new Error(label);
}

function setSelectValue(select: HTMLSelectElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, 'value')?.set;
  setter?.call(select, value);
  select.dispatchEvent(new Event('change', { bubbles: true }));
}

function WorkspaceProbe() {
  const { state } = useApp();
  return (
    <div
      data-testid="workspace-probe"
      data-active-tab={state.activeTab}
      data-selected-dataset={state.selectedDatasetId ?? ''}
    />
  );
}

function codebookResponse(dataset: Dataset): DatasetVariablesResponse {
  const file = dataset.files[0];
  return {
    dataset_id: dataset.id,
    dataset_name: dataset.name,
    project_id: dataset.project_id ?? PROJECT_A,
    file_id: file?.id ?? `${dataset.id}-file`,
    filename: file?.original_name ?? `${dataset.name}.csv`,
    row_count: dataset.row_count ?? 4,
    column_count: dataset.column_count ?? 2,
    patient_id_column: dataset.patient_id_column,
    available_files: dataset.files.map((item) => ({
      id: item.id,
      file_name: item.file_name,
      original_name: item.original_name,
      file_type: item.file_type,
      row_count: item.row_count,
      column_count: item.column_count,
    })),
    governance_notice: '[SYNTHETIC INVENTORY]',
    variables: [],
  };
}

describe('SYN lock inventory comparison UI', () => {
  let container: HTMLDivElement;
  let root: Root | null = null;
  let storageSnapshot: Record<string, string | null> = {};

  beforeEach(() => {
    storageSnapshot = Object.fromEntries(
      TRACKED_STORAGE_KEYS.map((key) => [key, localStorage.getItem(key)])
    );
    for (const key of TRACKED_STORAGE_KEYS) {
      localStorage.removeItem(key);
    }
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
    for (const key of TRACKED_STORAGE_KEYS) {
      const previous = storageSnapshot[key];
      if (previous == null) localStorage.removeItem(key);
      else localStorage.setItem(key, previous);
    }
  });

  function installApi(options?: {
    datasetsFor?: (projectId: string) => Dataset[];
    treeFor?: (projectId: string) => ProjectTree;
    failReads?: () => boolean;
    hold?: {
      datasets: Array<(value: Dataset[]) => void>;
      trees: Array<(value: ProjectTree) => void>;
      enabled: () => boolean;
    };
  }) {
    const datasetsFor =
      options?.datasetsFor ??
      ((projectId: string) => positiveDatasets.filter((item) => item.project_id === projectId));
    const treeFor =
      options?.treeFor ??
      ((projectId: string) => buildTree(projectId, positiveDatasets, ['SCR']));

    vi.spyOn(api, 'listProjects').mockResolvedValue([
      buildProject(PROJECT_A, 'SYN-INVENTORY-A'),
      buildProject(PROJECT_B, 'SYN-INVENTORY-B'),
    ]);
    vi.spyOn(api, 'listScripts').mockResolvedValue([]);
    vi.spyOn(api, 'listReferences').mockResolvedValue([]);
    vi.spyOn(api, 'listConversations').mockResolvedValue([]);
    vi.spyOn(api, 'listUnassignedAssets').mockResolvedValue({
      dataset_count: 1,
      script_count: 0,
      datasets: positiveDatasets.filter((item) => item.project_id == null),
      scripts: [],
    });
    vi.spyOn(api, 'getDatasetLineage').mockImplementation(async (datasetId: string) => ({
      dataset: positiveDatasets.find((item) => item.id === datasetId) ?? positiveDatasets[0],
      ancestors: [],
      descendants: [],
      nodes: [],
      edges: [],
    }));
    vi.spyOn(api, 'getDatasetVariables').mockImplementation(async (datasetId: string) => {
      const dataset =
        positiveDatasets.find((item) => item.id === datasetId) ?? positiveDatasets[0];
      return codebookResponse(dataset);
    });
    vi.spyOn(api, 'listDatasets').mockImplementation(async (request) => {
      if (options?.hold?.enabled()) {
        return new Promise<Dataset[]>((resolve) => {
          options.hold?.datasets.push(resolve);
        });
      }
      if (options?.failReads?.()) {
        throw new Error('SYN-INVENTORY read failed');
      }
      const projectId = request.unassignedOnly ? '' : (request.projectId ?? '');
      return datasetsFor(projectId);
    });
    vi.spyOn(api, 'getProjectTree').mockImplementation(async (projectId: string) => {
      if (options?.hold?.enabled()) {
        return new Promise<ProjectTree>((resolve) => {
          options.hold?.trees.push(resolve);
        });
      }
      return treeFor(projectId);
    });
  }

  async function renderTree() {
    await act(async () => {
      root!.render(
        <AppProvider>
          <FileTree />
        </AppProvider>
      );
    });
    await flush();
    const studyLockBtn = container.querySelector(
      '[data-testid="tree-mode-study-lock-btn"]'
    ) as HTMLButtonElement;
    await act(async () => {
      studyLockBtn.click();
    });
    await flush();
  }

  async function renderWorkspace() {
    await act(async () => {
      root!.render(
        <AppProvider>
          <WorkspaceProbe />
          <TabBar />
          <FileTree />
          <Canvas />
        </AppProvider>
      );
    });
    await flush();
    const studyLockBtn = container.querySelector(
      '[data-testid="tree-mode-study-lock-btn"]'
    ) as HTMLButtonElement;
    await act(async () => {
      studyLockBtn.click();
    });
    await flush();
  }

  function probe() {
    return container.querySelector('[data-testid="workspace-probe"]') as HTMLDivElement;
  }

  async function openStudyCompare() {
    const button = container.querySelector(
      '[data-testid="lock-inventory-open-SYN-A"]'
    ) as HTMLButtonElement;
    expect(button).not.toBeNull();
    await act(async () => {
      button.click();
    });
    await waitFor(
      () => container.querySelector('[data-testid="lock-inventory-results"]') != null,
      'inventory results did not render'
    );
  }

  async function chooseVersions(baseline: string, target: string) {
    const baselineSelect = container.querySelector(
      '[data-testid="lock-inventory-baseline-select"]'
    ) as HTMLSelectElement;
    const targetSelect = container.querySelector(
      '[data-testid="lock-inventory-target-select"]'
    ) as HTMLSelectElement;
    await act(async () => {
      setSelectValue(baselineSelect, baseline);
      setSelectValue(targetSelect, target);
    });
    await waitFor(
      () =>
        container.querySelector('[data-testid="lock-inventory-loading"]') == null &&
        (container.querySelector('[data-testid="lock-inventory-results"]') != null ||
          container.querySelector('[data-testid="lock-inventory-same-version"]') != null ||
          container.querySelector('[data-testid="lock-inventory-load-error"]') != null),
      `inventory did not settle for ${baseline} -> ${target}`
    );
  }

  it('SYN-INVENTORY-01 swaps direction and opens both ADSL detail targets', async () => {
    const entryDatasets = [
      ...positiveDatasets,
      buildDataset({
        id: 'same-study-default', name: 'SYN_DEFAULT_ENTRY_GUARD',
        study_name: 'SYN-A', version_name: null,
        files: [buildFile('f-same-study-default', 'SYN_DEFAULT_ENTRY_GUARD.csv', 'csv')],
      }),
      buildDataset({
        id: 'uncategorized-ia1', name: 'SYN_UNCATEGORIZED_ENTRY_GUARD',
        study_name: null, version_name: 'IA1',
        files: [buildFile('f-uncategorized-ia1', 'SYN_UNCATEGORIZED_ENTRY_GUARD.csv', 'csv')],
      }),
    ];
    installApi({
      datasetsFor: (projectId) => entryDatasets.filter((item) => item.project_id === projectId),
      treeFor: (projectId) => buildTree(projectId, entryDatasets, ['SCR']),
    });
    await renderTree();
    expect(localStorage.getItem(DATASET_TREE_VIEW_MODE_STORAGE_KEY)).toBe('study_lock');
    expect(container.querySelector('[data-testid="lock-inventory-open-header"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="lock-inventory-open-Uncategorized"]')).toBeNull();
    expect(container.querySelector('[data-testid="subject-coverage-open-SYN-A::FINAL"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="catalog-version-folder-SYN-A::Default"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="catalog-version-folder-Uncategorized::IA1"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="subject-coverage-open-SYN-A::Default"]')).toBeNull();
    expect(container.querySelector('[data-testid="subject-coverage-open-Uncategorized::IA1"]')).toBeNull();

    await openStudyCompare();
    await chooseVersions('IA1', 'FINAL');

    expect(container.querySelector('[data-testid="lock-inventory-filter-both"]')?.textContent).toContain('1');
    expect(container.querySelector('[data-testid="lock-inventory-filter-baseline_only"]')?.textContent).toContain('1');
    expect(container.querySelector('[data-testid="lock-inventory-filter-target_only"]')?.textContent).toContain('1');
    expect(container.querySelector('[data-testid="lock-inventory-filter-needs_review"]')?.textContent).toContain('0');
    expect(container.querySelector('[data-testid="lock-inventory-row-both-ADSL.xpt"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="lock-inventory-row-baseline_only-OLD.csv"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="lock-inventory-row-target_only-NEW.parquet"]')).not.toBeNull();
    expect(container.textContent).toContain('只表示编目文件名同时存在');
    expect(container.querySelector('[data-testid="lock-inventory-exclusion-notice"]')?.textContent).toContain(
      'Uncategorized'
    );

    const swap = container.querySelector('[data-testid="lock-inventory-swap"]') as HTMLButtonElement;
    await act(async () => {
      swap.click();
    });
    await waitFor(
      () =>
        container.querySelector('[data-testid="lock-inventory-row-baseline_only-NEW.parquet"]') != null &&
        container.querySelector('[data-testid="lock-inventory-row-target_only-OLD.csv"]') != null,
      'swap did not exchange only-baseline and only-target'
    );

    await chooseVersions('IA1', 'SCR');
    expect(container.querySelector('[data-testid="lock-inventory-target-empty"]')?.textContent).toContain(
      '目标分期暂无已编目记录'
    );
    expect(container.querySelector('[data-testid="lock-inventory-load-error"]')).toBeNull();
    expect(container.querySelector('[data-testid="lock-inventory-row-baseline_only-OLD.csv"]')).not.toBeNull();

    await chooseVersions('IA1', 'FINAL');
    const lineage = vi.mocked(api.getDatasetLineage);
    const baselineDetail = container.querySelector(
      '[data-testid="lock-inventory-detail-baseline-ia1-adsl-f-adsl-ia1"]'
    ) as HTMLButtonElement;
    await act(async () => {
      baselineDetail.click();
    });
    await flush();
    expect(container.querySelector('[data-testid="lock-inventory-modal"]')).toBeNull();
    expect(lineage).toHaveBeenCalledWith('ia1-adsl', PROJECT_A, expect.anything());

    await openStudyCompare();
    await chooseVersions('IA1', 'FINAL');
    const targetDetail = container.querySelector(
      '[data-testid="lock-inventory-detail-target-final-adsl-f-adsl-final"]'
    ) as HTMLButtonElement;
    await act(async () => {
      targetDetail.click();
    });
    await flush();
    expect(container.querySelector('[data-testid="lock-inventory-modal"]')).toBeNull();
    expect(lineage).toHaveBeenCalledWith('final-adsl', PROJECT_A, expect.anything());
  });

  it('SYN-INVENTORY-02 lists every duplicate, keeps case distinct, and blocks the same lock version', async () => {
    const datasets: Dataset[] = [
      buildDataset({
        id: 'adae-1',
        name: 'ADAE_ONE',
        created_at: '2026-12-17T01:00:00Z',
        files: [buildFile('adae-file-1', 'ADAE.xpt', 'xpt')],
      }),
      buildDataset({
        id: 'adae-2',
        name: 'ADAE_TWO',
        created_at: '2026-12-17T02:00:00Z',
        files: [buildFile('adae-file-2', 'ADAE.xpt', 'xpt')],
      }),
      buildDataset({
        id: 'adae-final',
        name: 'ADAE_FINAL',
        version_name: 'FINAL',
        files: [buildFile('adae-file-final', 'ADAE.xpt', 'xpt')],
      }),
      buildDataset({
        id: 'advs-base',
        name: 'ADVS_BASE',
        files: [buildFile('advs-upper', 'ADVS.csv', 'csv')],
      }),
      buildDataset({
        id: 'advs-target',
        name: 'ADVS_TARGET',
        version_name: 'FINAL',
        files: [buildFile('advs-lower', 'advs.csv', 'csv')],
      }),
    ];
    installApi({
      datasetsFor: () => datasets,
      treeFor: (projectId) => buildTree(projectId, datasets),
    });
    await renderTree();
    await openStudyCompare();
    await chooseVersions('IA1', 'FINAL');

    expect(container.querySelector('[data-testid="lock-inventory-filter-needs_review"]')?.textContent).toContain('3');
    expect(container.querySelector('[data-testid="lock-inventory-filter-both"]')?.textContent).toContain('0');
    expect(container.querySelector('[data-testid="lock-inventory-row-baseline_only-ADVS.csv"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="lock-inventory-row-target_only-advs.csv"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="lock-inventory-row-both-ADVS.csv"]')).toBeNull();
    expect(container.querySelector('[data-testid="lock-inventory-row-both-advs.csv"]')).toBeNull();

    await chooseVersions('IA1', 'IA1');
    expect(container.querySelector('[data-testid="lock-inventory-same-version"]')?.textContent).toContain(
      '基准分期与目标分期相同'
    );
    expect(container.querySelector('[data-testid="lock-inventory-results"]')).toBeNull();

    await chooseVersions('IA1', 'FINAL');
    const lineage = vi.mocked(api.getDatasetLineage);
    for (const [testId, datasetId] of [
      ['lock-inventory-detail-baseline-adae-1-adae-file-1', 'adae-1'],
      ['lock-inventory-detail-baseline-adae-2-adae-file-2', 'adae-2'],
      ['lock-inventory-detail-target-adae-final-adae-file-final', 'adae-final'],
    ] as const) {
      if (container.querySelector('[data-testid="lock-inventory-modal"]') == null) {
        await openStudyCompare();
        await chooseVersions('IA1', 'FINAL');
      }
      const button = container.querySelector(`[data-testid="${testId}"]`) as HTMLButtonElement;
      expect(button).not.toBeNull();
      await act(async () => {
        button.click();
      });
      await flush();
      expect(container.querySelector('[data-testid="lock-inventory-modal"]')).toBeNull();
      expect(lineage).toHaveBeenCalledWith(datasetId, PROJECT_A, expect.anything());
    }
  });

  it('SYN-INVENTORY-03 ignores a stale read, explains exclusions, and retries a failed read', async () => {
    const holds = {
      datasets: [] as Array<(value: Dataset[]) => void>,
      trees: [] as Array<(value: ProjectTree) => void>,
      enabled: () => holdReads,
    };
    let holdReads = false;
    let failReads = false;
    installApi({
      failReads: () => failReads,
      hold: holds,
    });
    await renderTree();
    await openStudyCompare();
    await chooseVersions('IA1', 'FINAL');
    expect(container.textContent).not.toContain('POISON.csv');
    expect(container.querySelector('[data-testid="lock-inventory-exclusion-count"]')?.textContent).toContain(
      '未编目记录'
    );

    holdReads = true;
    const targetSelect = container.querySelector(
      '[data-testid="lock-inventory-target-select"]'
    ) as HTMLSelectElement;
    await act(async () => {
      setSelectValue(targetSelect, 'SCR');
    });
    await flush();
    await act(async () => {
      setSelectValue(targetSelect, 'FINAL');
    });
    await flush();
    expect(holds.datasets.length).toBeGreaterThanOrEqual(2);

    const poison = [
      buildDataset({
        id: 'poison',
        name: 'POISON',
        version_name: 'FINAL',
        files: [buildFile('poison-file', 'POISON.csv', 'csv')],
      }),
    ];
    holds.datasets[0](poison);
    holds.trees[0](buildTree(PROJECT_A, poison));
    await flush();
    expect(container.textContent).not.toContain('POISON.csv');

    holds.datasets[1](positiveDatasets.filter((item) => item.project_id === PROJECT_A));
    holds.trees[1](buildTree(PROJECT_A, positiveDatasets, ['SCR']));
    await waitFor(
      () =>
        container.querySelector('[data-testid="lock-inventory-row-both-ADSL.xpt"]') != null &&
        !container.textContent?.includes('POISON.csv'),
      'current scope did not replace the stale response'
    );

    const close = container.querySelector('[data-testid="lock-inventory-close"]') as HTMLButtonElement;
    await act(async () => {
      close.click();
    });
    await flush();
    const heldBeforeReopen = holds.datasets.length;
    const header = container.querySelector(
      '[data-testid="lock-inventory-open-header"]'
    ) as HTMLButtonElement;
    await act(async () => {
      header.click();
    });
    await flush();
    expect(holds.datasets.length).toBe(heldBeforeReopen + 1);
    await act(async () => {
      (
        container.querySelector('[data-testid="lock-inventory-close"]') as HTMLButtonElement
      ).click();
    });
    await flush();
    holds.datasets[heldBeforeReopen](poison);
    holds.trees[heldBeforeReopen](buildTree(PROJECT_A, poison));
    await flush();
    expect(container.querySelector('[data-testid="lock-inventory-modal"]')).toBeNull();
    expect(container.textContent).not.toContain('POISON.csv');

    holdReads = false;
    failReads = true;
    await act(async () => {
      (
        container.querySelector('[data-testid="lock-inventory-open-header"]') as HTMLButtonElement
      ).click();
    });
    await waitFor(
      () => container.querySelector('[data-testid="lock-inventory-load-error"]') != null,
      'load failure banner missing'
    );
    expect(container.querySelector('[data-testid="lock-inventory-target-empty"]')).toBeNull();
    expect(container.querySelector('[data-testid="lock-inventory-results"]')).toBeNull();

    failReads = false;
    const retry = container.querySelector('[data-testid="lock-inventory-retry"]') as HTMLButtonElement;
    await act(async () => {
      retry.click();
    });
    await waitFor(
      () => container.querySelector('[data-testid="lock-inventory-results"]') != null,
      'retry did not restore the inventory'
    );
    expect(container.querySelector('[data-testid="lock-inventory-load-error"]')).toBeNull();
  });

  it('excludes literal Uncategorized studies and Default lock versions from the picker and results', async () => {
    const datasets: Dataset[] = [
      ...positiveDatasets.filter((item) => item.project_id === PROJECT_A),
      buildDataset({
        id: 'literal-default',
        name: 'LITERAL_DEFAULT',
        version_name: ' Default ',
        files: [buildFile('literal-default-file', 'LITERAL_DEFAULT.csv', 'csv')],
      }),
      buildDataset({
        id: 'literal-study',
        name: 'LITERAL_STUDY',
        study_name: 'Uncategorized',
        version_name: 'IA1',
        files: [buildFile('literal-study-file', 'LITERAL_STUDY.csv', 'csv')],
      }),
      buildDataset({
        id: 'padded-study',
        name: 'PADDED_STUDY',
        study_name: ' Uncategorized ',
        version_name: 'FINAL',
        files: [buildFile('padded-study-file', 'PADDED_STUDY.csv', 'csv')],
      }),
    ];
    installApi({
      datasetsFor: (projectId) => datasets.filter((item) => item.project_id === projectId),
      treeFor: (projectId) => buildTree(projectId, datasets, [' Default ']),
    });
    await renderTree();
    await openStudyCompare();
    await chooseVersions('IA1', 'FINAL');

    const baselineSelect = container.querySelector(
      '[data-testid="lock-inventory-baseline-select"]'
    ) as HTMLSelectElement;
    const studySelect = container.querySelector(
      '[data-testid="lock-inventory-study-select"]'
    ) as HTMLSelectElement;
    const optionValues = Array.from(baselineSelect.options).map((option) => option.value);
    const studyValues = Array.from(studySelect.options).map((option) => option.value);
    expect(optionValues).not.toContain('Default');
    expect(studyValues).not.toContain('Uncategorized');
    expect(container.textContent).not.toContain('LITERAL_DEFAULT.csv');
    expect(container.textContent).not.toContain('LITERAL_STUDY.csv');
    expect(container.textContent).not.toContain('PADDED_STUDY.csv');
    expect(container.querySelector('[data-testid="lock-inventory-exclusion-count"]')?.textContent).toContain(
      '未编目记录'
    );
    expect(container.querySelector('[data-testid="lock-inventory-row-both-ADSL.xpt"]')).not.toBeNull();
  });

  it('clears a stuck loading state when the active project becomes null during a pending read', async () => {
    const projectBHolds: Array<(value: Dataset[]) => void> = [];
    installApi();
    vi.mocked(api.listDatasets).mockImplementation(async (request) => {
      if (request.projectId === PROJECT_B) {
        return new Promise<Dataset[]>((resolve) => {
          projectBHolds.push(resolve);
        });
      }
      return positiveDatasets.filter((item) => item.project_id === request.projectId);
    });

    function ProjectSwitch() {
      const { switchProject } = useApp();
      return (
        <div>
          <button type="button" data-testid="go-project-b" onClick={() => void switchProject(PROJECT_B)}>
            Project B
          </button>
          <button type="button" data-testid="clear-project" onClick={() => void switchProject(null)}>
            Clear
          </button>
        </div>
      );
    }

    await act(async () => {
      root!.render(
        <AppProvider>
          <ProjectSwitch />
          <FileTree />
        </AppProvider>
      );
    });
    await flush();
    const studyLockBtn = container.querySelector(
      '[data-testid="tree-mode-study-lock-btn"]'
    ) as HTMLButtonElement;
    await act(async () => {
      studyLockBtn.click();
    });
    await flush();
    await openStudyCompare();
    await chooseVersions('IA1', 'FINAL');

    await act(async () => {
      (container.querySelector('[data-testid="go-project-b"]') as HTMLButtonElement).click();
    });
    await waitFor(
      () => container.querySelector('[data-testid="lock-inventory-loading"]') != null,
      'project B read did not enter loading'
    );

    await act(async () => {
      (container.querySelector('[data-testid="clear-project"]') as HTMLButtonElement).click();
    });
    await flush();
    expect(container.querySelector('[data-testid="lock-inventory-loading"]')).toBeNull();
    expect(container.textContent).not.toContain('正在读取项目编目清单');

    const poison = [
      buildDataset({
        id: 'project-b-poison',
        name: 'B_POISON',
        project_id: PROJECT_B,
        version_name: 'FINAL',
        files: [buildFile('b-poison-file', 'PROJECT_B_POISON.csv', 'csv')],
      }),
    ];
    for (const resolve of projectBHolds) resolve(poison);
    await flush();
    expect(container.querySelector('[data-testid="lock-inventory-loading"]')).toBeNull();
    expect(container.textContent).not.toContain('PROJECT_B_POISON.csv');
    expect(container.querySelector('[data-testid="lock-inventory-results"]')).toBeNull();
  });

  it('SYN-INVENTORY detail jump from Variables tab shows metadata and closes the modal', async () => {
    installApi();
    await renderWorkspace();

    const datasetButton = container.querySelector(
      '[data-testid="catalog-dataset-item-ia1-adsl"] button[title="ADSL_IA1"]'
    ) as HTMLButtonElement;
    expect(datasetButton).not.toBeNull();
    await act(async () => {
      datasetButton.click();
    });
    await waitFor(
      () => probe().getAttribute('data-selected-dataset') === 'ia1-adsl',
      'IA1 ADSL was not selected'
    );

    const variablesTab = Array.from(container.querySelectorAll('button')).find(
      (button) => button.textContent === 'Variables'
    ) as HTMLButtonElement;
    expect(variablesTab).not.toBeUndefined();
    await act(async () => {
      variablesTab.click();
    });
    await waitFor(
      () =>
        probe().getAttribute('data-active-tab') === 'variables' &&
        (container.textContent ?? '').includes('ADSL_IA1'),
      'Variables tab did not show the IA1 codebook'
    );
    expect(container.textContent).toContain('主键列');

    await openStudyCompare();
    await chooseVersions('IA1', 'FINAL');
    const targetDetail = container.querySelector(
      '[data-testid="lock-inventory-detail-target-final-adsl-f-adsl-final"]'
    ) as HTMLButtonElement;
    expect(targetDetail).not.toBeNull();
    await act(async () => {
      targetDetail.click();
    });
    await waitFor(
      () =>
        container.querySelector('[data-testid="lock-inventory-modal"]') == null &&
        probe().getAttribute('data-active-tab') === 'metadata' &&
        probe().getAttribute('data-selected-dataset') === 'final-adsl' &&
        (container.textContent ?? '').includes('ADSL_FINAL'),
      'detail jump did not show FINAL ADSL metadata'
    );
    expect(container.querySelector('[data-testid="lock-inventory-modal"]')).toBeNull();
    expect(probe().getAttribute('data-active-tab')).toBe('metadata');
    expect(probe().getAttribute('data-selected-dataset')).toBe('final-adsl');
    expect(container.textContent).toContain('ADSL_FINAL');
    expect(container.textContent).not.toContain('主键列');
    expect(container.querySelector('[data-testid="meta-study-name"]')?.textContent).toContain('SYN-A');
    expect(container.querySelector('[data-testid="meta-version-name"]')?.textContent).toContain('FINAL');
  });

  it('closing the inventory modal from Variables tab leaves the codebook visible', async () => {
    installApi();
    await renderWorkspace();

    const datasetButton = container.querySelector(
      '[data-testid="catalog-dataset-item-ia1-adsl"] button[title="ADSL_IA1"]'
    ) as HTMLButtonElement;
    await act(async () => {
      datasetButton.click();
    });
    await waitFor(
      () => probe().getAttribute('data-selected-dataset') === 'ia1-adsl',
      'IA1 ADSL was not selected'
    );

    const variablesTab = Array.from(container.querySelectorAll('button')).find(
      (button) => button.textContent === 'Variables'
    ) as HTMLButtonElement;
    await act(async () => {
      variablesTab.click();
    });
    await waitFor(
      () => probe().getAttribute('data-active-tab') === 'variables',
      'Variables tab did not activate'
    );

    await openStudyCompare();
    await chooseVersions('IA1', 'FINAL');
    await act(async () => {
      (container.querySelector('[data-testid="lock-inventory-close"]') as HTMLButtonElement).click();
    });
    await flush();
    expect(container.querySelector('[data-testid="lock-inventory-modal"]')).toBeNull();
    expect(probe().getAttribute('data-active-tab')).toBe('variables');
    expect(probe().getAttribute('data-selected-dataset')).toBe('ia1-adsl');
    expect(container.textContent).toContain('主键列');
    expect(container.querySelector('[data-testid="meta-study-name"]')).toBeNull();
  });

  it('keeps Quality Gate active while the sidebar switches datasets in one project', async () => {
    installApi();
    await renderWorkspace();
    await act(async () => {
      (container.querySelector('[data-testid="catalog-dataset-item-ia1-adsl"] button[title="ADSL_IA1"]') as HTMLButtonElement).click();
    });
    await waitFor(() => probe().getAttribute('data-selected-dataset') === 'ia1-adsl', 'initial dataset not selected');
    await act(async () => {
      (Array.from(container.querySelectorAll('button')).find((button) => button.textContent === 'Quality Gate') as HTMLButtonElement).click();
    });
    expect(probe().getAttribute('data-active-tab')).toBe('quality');
    await act(async () => {
      (container.querySelector('[data-testid="catalog-dataset-item-final-adsl"] button[title="ADSL_FINAL"]') as HTMLButtonElement).click();
    });
    await waitFor(() => probe().getAttribute('data-selected-dataset') === 'final-adsl', 'second dataset not selected');
    expect(probe().getAttribute('data-active-tab')).toBe('quality');
    expect(Array.from(container.querySelectorAll('button')).some((button) => button.textContent === 'Quality Gate')).toBe(true);
  });
});
