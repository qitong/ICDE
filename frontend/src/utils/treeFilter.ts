import type {
  AppState,
  Dataset,
  DatasetFile,
  Message,
  ReferenceDocumentSummary,
  Script,
} from '../types';

export interface FilterableTreeNode {
  id: string;
  label: string;
  searchTerms?: string[];
  kind:
    | 'category'
    | 'source_dataset'
    | 'file'
    | 'history_folder'
    | 'historical_version'
    | 'derived_folder'
    | 'derived_dataset'
    | 'script'
    | 'reference';
  folderId?: string;
  children?: FilterableTreeNode[];
}

export interface GenericTreeFilterResult {
  nodes: FilterableTreeNode[];
  autoExpandedFolderIds: Set<string>;
  matchCount: number;
}

export interface FilteredDatasetEntry {
  dataset: Dataset;
  visibleFiles: DatasetFile[];
  historicalVersions: Array<{
    dataset: Dataset;
    visibleFiles: DatasetFile[];
  }>;
  derivedDatasets: Array<{
    dataset: Dataset;
    visibleFiles: DatasetFile[];
  }>;
}

export interface FilteredOrphanDerivedEntry {
  dataset: Dataset;
  visibleFiles: DatasetFile[];
}

export interface ProjectTreeFilterResult {
  isSearching: boolean;
  normalizedQuery: string;
  sourceEntries: FilteredDatasetEntry[];
  orphanedDerivedEntries: FilteredOrphanDerivedEntry[];
  visibleScripts: Script[];
  visibleReferences: ReferenceDocumentSummary[];
  effectiveExpandedFolders: Set<string>;
  totalMatches: number;
}

export interface PartitionedWorkspaceAssets {
  projectDatasets: Dataset[];
  projectScripts: Script[];
  unassignedDatasets: Dataset[];
  unassignedScripts: Script[];
}

export function getScriptExtension(language: string): string {
  switch ((language || '').toLowerCase()) {
    case 'python':
      return '.py';
    case 'r':
      return '.R';
    case 'sas':
      return '.sas';
    case 'sql':
      return '.sql';
    default:
      return '.py';
  }
}

/**
 * Strictly partition datasets and scripts by `currentProjectId`.
 * Legacy `project_id === null` assets are isolated into `unassigned*` and NEVER mixed
 * into `projectDatasets` or `projectScripts`.
 */
export function partitionAssetsByProject(
  allDatasets: Dataset[],
  allScripts: Script[],
  currentProjectId: string | null
): PartitionedWorkspaceAssets {
  const projectDatasets: Dataset[] = [];
  const unassignedDatasets: Dataset[] = [];
  for (const ds of allDatasets) {
    if (ds.project_id === null || ds.project_id === undefined) {
      unassignedDatasets.push(ds);
    } else if (currentProjectId !== null && ds.project_id === currentProjectId) {
      projectDatasets.push(ds);
    }
  }

  const projectScripts: Script[] = [];
  const unassignedScripts: Script[] = [];
  for (const sc of allScripts) {
    if (sc.project_id === null || sc.project_id === undefined) {
      unassignedScripts.push(sc);
    } else if (currentProjectId !== null && sc.project_id === currentProjectId) {
      projectScripts.push(sc);
    }
  }

  return {
    projectDatasets,
    projectScripts,
    unassignedDatasets,
    unassignedScripts,
  };
}

/**
 * Pure, generic N-level tree pruning function for arbitrary tree benchmarks and UI trees.
 * - Case-insensitive substring matching across `label` and optional `searchTerms`
 * - Collapses/prunes unmatched branches
 * - Preserves matched nodes (and their direct file children when a container itself matches)
 *   and auto-expands every ancestor `folderId` along the path to each match.
 */
export function filterTreeNodes(
  nodes: FilterableTreeNode[],
  rawQuery: string
): GenericTreeFilterResult {
  const normalized = rawQuery.trim().toLowerCase();
  if (!normalized) {
    return {
      nodes,
      autoExpandedFolderIds: new Set<string>(),
      matchCount: 0,
    };
  }

  const autoExpandedFolderIds = new Set<string>();
  let matchCount = 0;

  function pruneNode(node: FilterableTreeNode): FilterableTreeNode | null {
    let selfMatches = false;
    // Structural wrapper folders ('category', 'history_folder', 'derived_folder') only stay visible if a descendant matches
    const isStructuralFolder =
      node.kind === 'category' ||
      node.kind === 'history_folder' ||
      node.kind === 'derived_folder';

    if (!isStructuralFolder) {
      if (node.label.toLowerCase().includes(normalized)) {
        selfMatches = true;
      } else if (node.searchTerms) {
        for (let i = 0; i < node.searchTerms.length; i++) {
          if (node.searchTerms[i].toLowerCase().includes(normalized)) {
            selfMatches = true;
            break;
          }
        }
      }
    }

    const prunedChildren: FilterableTreeNode[] = [];
    if (node.children && node.children.length > 0) {
      for (let i = 0; i < node.children.length; i++) {
        const childResult = pruneNode(node.children[i]);
        if (childResult !== null) {
          prunedChildren.push(childResult);
        }
      }
    }

    if (selfMatches) {
      matchCount += 1;
    }

    if (!selfMatches && prunedChildren.length === 0) {
      return null;
    }

    if (prunedChildren.length > 0 && node.folderId) {
      autoExpandedFolderIds.add(node.folderId);
    }

    // If a dataset/version matched directly and none of its inner file children matched the narrower term,
    // retain its immediate file children so the user can still open its files without clearing search.
    const nextChildren =
      prunedChildren.length > 0
        ? prunedChildren
        : selfMatches && node.children
        ? node.children.filter((c) => c.kind === 'file')
        : undefined;

    return {
      ...node,
      children: nextChildren,
    };
  }

  const resultNodes: FilterableTreeNode[] = [];
  for (let i = 0; i < nodes.length; i++) {
    const pruned = pruneNode(nodes[i]);
    if (pruned !== null) {
      resultNodes.push(pruned);
    }
  }

  return {
    nodes: resultNodes,
    autoExpandedFolderIds,
    matchCount,
  };
}

function matchesTerm(value: string | null | undefined, needle: string): boolean {
  return Boolean(value && value.toLowerCase().includes(needle));
}

function filterDatasetFiles(
  files: DatasetFile[] | undefined,
  needle: string
): { matchedFiles: DatasetFile[]; anyFileMatched: boolean } {
  if (!files || files.length === 0) {
    return { matchedFiles: [], anyFileMatched: false };
  }
  const matchedFiles: DatasetFile[] = [];
  for (let i = 0; i < files.length; i++) {
    const f = files[i];
    if (matchesTerm(f.original_name, needle) || matchesTerm(f.file_name, needle)) {
      matchedFiles.push(f);
    }
  }
  return {
    matchedFiles,
    anyFileMatched: matchedFiles.length > 0,
  };
}

/**
 * High-performance `O(N)` project asset hierarchy builder and real-time keyword filter for `FileTree`.
 * When `rawQuery` is cleared (`""`), `effectiveExpandedFolders` restores `baseExpandedFolders` verbatim.
 */
export function filterProjectAssetTree(
  datasets: Dataset[],
  scripts: Script[],
  rawQuery: string,
  baseExpandedFolders: Set<string>,
  references: ReferenceDocumentSummary[] = []
): ProjectTreeFilterResult {
  const normalizedQuery = rawQuery.trim().toLowerCase();
  const isSearching = normalizedQuery.length > 0;

  // Separate RAW source datasets from derived datasets in O(N)
  const sourceById = new Map<string, Dataset>();
  const allSourceDatasets: Dataset[] = [];
  const derivedBySourceId = new Map<string, Dataset[]>();
  const allDerivedDatasets: Dataset[] = [];
  const parentIds = new Set<string>();

  for (let i = 0; i < datasets.length; i++) {
    const ds = datasets[i];
    if (ds.type === 'RAW' && !ds.source_dataset_id) {
      allSourceDatasets.push(ds);
      sourceById.set(ds.id, ds);
      if (ds.parent_dataset_id) {
        parentIds.add(ds.parent_dataset_id);
      }
    } else {
      allDerivedDatasets.push(ds);
      if (ds.source_dataset_id) {
        const list = derivedBySourceId.get(ds.source_dataset_id);
        if (list) {
          list.push(ds);
        } else {
          derivedBySourceId.set(ds.source_dataset_id, [ds]);
        }
      }
    }
  }

  const currentVersions: Dataset[] = [];
  for (let i = 0; i < allSourceDatasets.length; i++) {
    const ds = allSourceDatasets[i];
    if (!parentIds.has(ds.id)) {
      currentVersions.push(ds);
    }
  }

  const orphanedDerived: Dataset[] = [];
  for (let i = 0; i < allDerivedDatasets.length; i++) {
    const d = allDerivedDatasets[i];
    if (!d.source_dataset_id || !sourceById.has(d.source_dataset_id)) {
      orphanedDerived.push(d);
    }
  }

  const buildVersionChain = (head: Dataset): Dataset[] => {
    const history: Dataset[] = [];
    const visited = new Set<string>([head.id]);
    let pid = head.parent_dataset_id;
    while (pid && !visited.has(pid)) {
      visited.add(pid);
      const parent = sourceById.get(pid);
      if (!parent) break;
      history.push(parent);
      pid = parent.parent_dataset_id;
    }
    return history;
  };

  const collectDerivedForChain = (head: Dataset, history: Dataset[]): Dataset[] => {
    const collected: Dataset[] = [];
    const headList = derivedBySourceId.get(head.id);
    if (headList) collected.push(...headList);
    for (let i = 0; i < history.length; i++) {
      const hList = derivedBySourceId.get(history[i].id);
      if (hList) collected.push(...hList);
    }
    return collected;
  };

  if (!isSearching) {
    const sourceEntries: FilteredDatasetEntry[] = currentVersions.map((ds) => {
      const history = buildVersionChain(ds);
      const derived = collectDerivedForChain(ds, history);
      return {
        dataset: ds,
        visibleFiles: ds.files || [],
        historicalVersions: history.map((v) => ({
          dataset: v,
          visibleFiles: v.files || [],
        })),
        derivedDatasets: derived.map((d) => ({
          dataset: d,
          visibleFiles: d.files || [],
        })),
      };
    });

    const orphanedDerivedEntries: FilteredOrphanDerivedEntry[] = orphanedDerived.map((d) => ({
      dataset: d,
      visibleFiles: d.files || [],
    }));

    return {
      isSearching: false,
      normalizedQuery: '',
      sourceEntries,
      orphanedDerivedEntries,
      visibleScripts: scripts,
      visibleReferences: references,
      effectiveExpandedFolders: baseExpandedFolders,
      totalMatches: 0,
    };
  }

  // Active keyword search: prune unmatched branches and auto-expand ancestor paths
  const autoExpanded = new Set<string>();
  const sourceEntries: FilteredDatasetEntry[] = [];
  const orphanedDerivedEntries: FilteredOrphanDerivedEntry[] = [];
  let totalMatches = 0;

  for (let i = 0; i < currentVersions.length; i++) {
    const ds = currentVersions[i];
    const history = buildVersionChain(ds);
    const derived = collectDerivedForChain(ds, history);

    const dsSelfMatches =
      matchesTerm(ds.name, normalizedQuery) || matchesTerm(ds.version_name, normalizedQuery);
    const { matchedFiles: dsMatchedFiles, anyFileMatched: dsAnyFileMatched } = filterDatasetFiles(
      ds.files,
      normalizedQuery
    );

    if (dsSelfMatches) totalMatches += 1;
    totalMatches += dsMatchedFiles.length;

    const visibleHistory: Array<{ dataset: Dataset; visibleFiles: DatasetFile[] }> = [];
    for (let hIdx = 0; hIdx < history.length; hIdx++) {
      const ver = history[hIdx];
      const verSelfMatches =
        matchesTerm(ver.name, normalizedQuery) || matchesTerm(ver.version_name, normalizedQuery);
      const { matchedFiles: verFiles, anyFileMatched: verFileMatched } = filterDatasetFiles(
        ver.files,
        normalizedQuery
      );

      if (verSelfMatches || verFileMatched) {
        if (verSelfMatches) totalMatches += 1;
        totalMatches += verFiles.length;
        visibleHistory.push({
          dataset: ver,
          visibleFiles: verFileMatched ? verFiles : ver.files || [],
        });
        if (verFileMatched) {
          autoExpanded.add(`history-version-${ver.id}`);
        }
      }
    }

    const visibleDerived: Array<{ dataset: Dataset; visibleFiles: DatasetFile[] }> = [];
    for (let dIdx = 0; dIdx < derived.length; dIdx++) {
      const der = derived[dIdx];
      const derSelfMatches =
        matchesTerm(der.name, normalizedQuery) || matchesTerm(der.version_name, normalizedQuery);
      const { matchedFiles: derFiles, anyFileMatched: derFileMatched } = filterDatasetFiles(
        der.files,
        normalizedQuery
      );

      if (derSelfMatches || derFileMatched) {
        if (derSelfMatches) totalMatches += 1;
        totalMatches += derFiles.length;
        visibleDerived.push({
          dataset: der,
          visibleFiles: derFileMatched ? derFiles : der.files || [],
        });
        if (derFileMatched) {
          autoExpanded.add(`derived-dataset-${der.id}`);
        }
      }
    }

    const branchHasDescendantMatch =
      dsAnyFileMatched || visibleHistory.length > 0 || visibleDerived.length > 0;

    if (dsSelfMatches || branchHasDescendantMatch) {
      autoExpanded.add('folder-datasets');
      if (branchHasDescendantMatch) {
        autoExpanded.add(`source-dataset-${ds.id}`);
      }
      if (visibleHistory.length > 0) {
        autoExpanded.add(`history-folder-${ds.id}`);
      }
      if (visibleDerived.length > 0) {
        autoExpanded.add(`derived-folder-${ds.id}`);
      }

      sourceEntries.push({
        dataset: ds,
        visibleFiles: dsAnyFileMatched
          ? dsMatchedFiles
          : dsSelfMatches
          ? ds.files || []
          : [],
        historicalVersions: visibleHistory,
        derivedDatasets: visibleDerived,
      });
    }
  }

  for (let i = 0; i < orphanedDerived.length; i++) {
    const der = orphanedDerived[i];
    const derSelfMatches =
      matchesTerm(der.name, normalizedQuery) || matchesTerm(der.version_name, normalizedQuery);
    const { matchedFiles: derFiles, anyFileMatched: derFileMatched } = filterDatasetFiles(
      der.files,
      normalizedQuery
    );

    if (derSelfMatches || derFileMatched) {
      if (derSelfMatches) totalMatches += 1;
      totalMatches += derFiles.length;
      autoExpanded.add('folder-datasets');
      if (derFileMatched) {
        autoExpanded.add(`derived-dataset-${der.id}`);
      }
      orphanedDerivedEntries.push({
        dataset: der,
        visibleFiles: derFileMatched ? derFiles : der.files || [],
      });
    }
  }

  const visibleScripts: Script[] = [];
  for (let i = 0; i < scripts.length; i++) {
    const sc = scripts[i];
    const fullFileName = `${sc.name}${getScriptExtension(sc.language)}`;
    if (
      matchesTerm(sc.name, normalizedQuery) ||
      matchesTerm(sc.display_name, normalizedQuery) ||
      matchesTerm(fullFileName, normalizedQuery)
    ) {
      visibleScripts.push(sc);
      totalMatches += 1;
    }
  }
  if (visibleScripts.length > 0) {
    autoExpanded.add('folder-scripts');
  }

  const visibleReferences: ReferenceDocumentSummary[] = [];
  for (let i = 0; i < references.length; i++) {
    const refDoc = references[i];
    if (
      matchesTerm(refDoc.filename, normalizedQuery) ||
      matchesTerm(refDoc.title, normalizedQuery) ||
      matchesTerm(refDoc.file_type, normalizedQuery)
    ) {
      visibleReferences.push(refDoc);
      totalMatches += 1;
    }
  }
  if (visibleReferences.length > 0) {
    autoExpanded.add('folder-references');
  }

  return {
    isSearching: true,
    normalizedQuery,
    sourceEntries,
    orphanedDerivedEntries,
    visibleScripts,
    visibleReferences,
    effectiveExpandedFolders: autoExpanded,
    totalMatches,
  };
}

/**
 * Pure state-reset transition executed whenever switching projects or deleting the active project.
 * Guarantees zero residual cross-project tabs, previews, script selections, or conversations.
 */
export function buildProjectWorkspaceResetState(
  prevState: AppState,
  nextProjectId: string | null,
  welcomeMessages: Message[]
): AppState {
  return {
    ...prevState,
    currentProjectId: nextProjectId,
    selectedFileId: null,
    selectedDatasetId: null,
    cohortDraftNavigation: null,
    selectedScriptId: null,
    selectedReferenceId: null,
    selectedFilePreview: null,
    filePreviewData: null,
    filePreviewLoading: false,
    metadataData: null,
    metadataLoading: false,
    activeTab: 'content',
    canvasContent: null,
    currentConversationId: null,
    messages: welcomeMessages,
    isProcessing: false,
    conversations: [],
    conversationsLoading: false,
    historyDrawerOpen: false,
    auditDrawerOpen: false,
    uploadModalOpen: false,
    analysisStatus: 'idle',
    currentDataSource: '',
    datasets: [],
    scripts: [],
    references: [],
    projectTree: null,
    sidebarSearchQuery: '',
    preSearchExpandedFolders: null,
    files: [],
  };
}
