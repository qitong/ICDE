import type {
  Dataset,
  LineageCycleStep,
  LineageGraphEdge,
  LineageGraphNode,
  RelatedDataset,
  Script,
  SetRelationshipRequest,
} from '../types';
import { getScriptExtension } from './treeFilter';
import {
  isAbortError,
  type ProjectEpochCoordinator,
  type ScopedOperationHandle,
} from './workspaceState';

export type EditableRelationshipType = 'version' | 'derived';

export interface ResolvedUpstreamParent {
  datasetId: string;
  datasetName: string;
  relationship: 'VERSION_OF' | 'DERIVED_FROM';
  canJump: boolean;
}

export interface ResolvedUpstreamScript {
  scriptId: string | null;
  filename: string | null;
  displayName: string | null;
  canJump: boolean;
  isDeleted: boolean;
}

export interface LineageRelationshipErrorDiagnostic {
  status?: number;
  code?: string;
  message: string;
  isCycleError: boolean;
  cyclePath: LineageCycleStep[];
  cycleDisplay: string | null;
}

const CYCLE_ERROR_CODES = new Set(['LINEAGE_CYCLE_DETECTED', 'VERSION_CYCLE_DETECTED']);

function isRecord(val: unknown): val is Record<string, unknown> {
  return Boolean(val && typeof val === 'object' && !Array.isArray(val));
}

function normalizeCycleSteps(raw: unknown): LineageCycleStep[] {
  if (!Array.isArray(raw)) return [];
  const steps: LineageCycleStep[] = [];
  for (const item of raw) {
    if (!isRecord(item)) continue;
    const datasetId = typeof item.dataset_id === 'string' ? item.dataset_id.trim() : '';
    const datasetName =
      typeof item.dataset_name === 'string' ? item.dataset_name.trim() : datasetId;
    if (datasetId || datasetName) {
      steps.push({
        dataset_id: datasetId || datasetName,
        dataset_name: datasetName || datasetId,
      });
    }
  }
  return steps;
}

/**
 * Format an ordered `cycle_path` or backend `cycle_display` into a clean arrow-delimited
 * display chain (`SYN_A → SYN_B → SYN_C → SYN_A`).
 */
export function formatCyclePathDisplay(
  cyclePath: readonly LineageCycleStep[],
  rawCycleDisplay?: string | null
): string | null {
  if (cyclePath.length >= 2) {
    return cyclePath.map((step) => step.dataset_name).join(' → ');
  }
  const trimmed = (rawCycleDisplay ?? '').trim();
  if (!trimmed) return null;
  return trimmed.replace(/\s*->\s*/g, ' → ');
}

/**
 * Parse any `ApiError` / HTTP 422 payload returned by `PUT /api/datasets/{id}/relationship`
 * into a structured diagnostic with human-readable cycle path alert text.
 */
export function parseLineageRelationshipError(
  error: unknown
): LineageRelationshipErrorDiagnostic {
  if (isRecord(error)) {
    const status = typeof error.status === 'number' ? error.status : undefined;
    const rawDetails = isRecord(error.details) ? error.details : undefined;
    const nestedDetail =
      rawDetails && isRecord(rawDetails.detail) ? rawDetails.detail : rawDetails;

    const code =
      typeof error.code === 'string' && error.code.trim()
        ? error.code.trim()
        : nestedDetail && typeof nestedDetail.code === 'string'
        ? nestedDetail.code.trim()
        : rawDetails && typeof rawDetails.code === 'string'
        ? rawDetails.code.trim()
        : undefined;

    const cyclePath = normalizeCycleSteps(
      nestedDetail?.cycle_path ?? rawDetails?.cycle_path
    );
    const rawCycleDisplay =
      typeof nestedDetail?.cycle_display === 'string'
        ? nestedDetail.cycle_display
        : typeof rawDetails?.cycle_display === 'string'
        ? rawDetails.cycle_display
        : null;

    const cycleDisplay = formatCyclePathDisplay(cyclePath, rawCycleDisplay);
    const isCycleError =
      Boolean(code && CYCLE_ERROR_CODES.has(code)) || cycleDisplay !== null;

    if (isCycleError && cycleDisplay) {
      return {
        status,
        code: code ?? 'LINEAGE_CYCLE_DETECTED',
        message: `检测到血缘环路：${cycleDisplay}`,
        isCycleError: true,
        cyclePath,
        cycleDisplay,
      };
    }

    const rawMsg =
      typeof error.message === 'string' && error.message.trim()
        ? error.message.trim()
        : typeof nestedDetail?.message === 'string' && nestedDetail.message.trim()
        ? nestedDetail.message.trim()
        : typeof rawDetails?.detail === 'string' && rawDetails.detail.trim()
        ? rawDetails.detail.trim()
        : '更新上游血缘关系失败，请重试。';

    return {
      status,
      code,
      message: rawMsg,
      isCycleError,
      cyclePath,
      cycleDisplay,
    };
  }

  if (error instanceof Error) {
    return {
      message: error.message || '更新上游血缘关系失败，请重试。',
      isCycleError: false,
      cyclePath: [],
      cycleDisplay: null,
    };
  }

  return {
    message: '更新上游血缘关系失败，请重试。',
    isCycleError: false,
    cyclePath: [],
    cycleDisplay: null,
  };
}

/**
 * Filter current-project datasets eligible to be selected as an upstream parent of `selectedDatasetId`
 * (strictly same `projectId`, excluding self).
 */
export function filterCandidateUpstreamDatasets(
  datasets: readonly Dataset[],
  selectedDatasetId: string | null | undefined,
  projectId: string | null | undefined
): Dataset[] {
  const normProject = (projectId ?? '').trim();
  if (!normProject || !selectedDatasetId) {
    return [];
  }
  return datasets.filter(
    (ds) => ds.project_id === normProject && ds.id !== selectedDatasetId
  );
}

/**
 * Filter transformation scripts strictly scoped to `projectId`.
 */
export function filterCandidateProjectScripts(
  scripts: readonly Script[],
  projectId: string | null | undefined
): Script[] {
  const normProject = (projectId ?? '').trim();
  if (!normProject) {
    return [];
  }
  return scripts.filter((sc) => sc.project_id === normProject);
}

/**
 * Build a normalized `SetRelationshipRequest` payload for `PUT /api/datasets/{id}/relationship`.
 */
export function buildRelationshipUpdatePayload(options: {
  projectId: string;
  relationshipType: 'none' | 'version' | 'derived';
  sourceDatasetId?: string | null;
  scriptId?: string | null;
  versionName?: string | null;
}): SetRelationshipRequest {
  const scopedProjectId = options.projectId.trim();
  if (options.relationshipType === 'none') {
    return {
      project_id: scopedProjectId,
      relationship_type: 'none',
    };
  }

  const upstreamId = (options.sourceDatasetId ?? '').trim();
  if (options.relationshipType === 'version') {
    const trimmedVer = (options.versionName ?? '').trim();
    return {
      project_id: scopedProjectId,
      relationship_type: 'version',
      source_dataset_id: upstreamId,
      parent_dataset_id: upstreamId,
      ...(trimmedVer ? { version_name: trimmedVer } : {}),
    };
  }

  const trimmedScript = (options.scriptId ?? '').trim() || null;
  return {
    project_id: scopedProjectId,
    relationship_type: 'derived',
    source_dataset_id: upstreamId,
    script_id: trimmedScript,
    is_manual: trimmedScript === null,
  };
}

/**
 * Check whether `dataset` currently has any upstream relationship (`parent_dataset_id`,
 * `source_dataset_id`, or incoming `lineageEdges`).
 */
export function hasUpstreamRelationship(
  dataset: Pick<Dataset, 'id' | 'parent_dataset_id' | 'source_dataset_id'> | null | undefined,
  lineageEdges: readonly LineageGraphEdge[] = []
): boolean {
  if (!dataset) return false;
  if (dataset.parent_dataset_id || dataset.source_dataset_id) {
    return true;
  }
  return lineageEdges.some((edge) => edge.target_id === dataset.id);
}

/**
 * Resolve all direct upstream parents (`VERSION_OF` and multi-parent `DERIVED_FROM`) for `dataset`
 * with full human-readable names, never falling back to opaque 8-char UUIDs when in-project
 * datasets, graph nodes, edge labels, or ancestors carry the readable name.
 */
export function resolveUpstreamParents(options: {
  dataset: Dataset;
  datasets?: readonly Dataset[];
  lineageNodes?: readonly LineageGraphNode[];
  lineageEdges?: readonly LineageGraphEdge[];
  ancestors?: readonly RelatedDataset[];
}): ResolvedUpstreamParent[] {
  const {
    dataset,
    datasets = [],
    lineageNodes = [],
    lineageEdges = [],
    ancestors = [],
  } = options;

  const dsById = new Map<string, Dataset>();
  for (const d of datasets) {
    dsById.set(d.id, d);
  }
  const nodeById = new Map<string, LineageGraphNode>();
  for (const n of lineageNodes) {
    nodeById.set(n.id, n);
  }
  const ancestorById = new Map<string, RelatedDataset>();
  for (const anc of ancestors) {
    ancestorById.set(anc.id, anc);
  }

  const lookupReadableName = (
    parentId: string,
    edgeParentName?: string | null
  ): { name: string; existsInProject: boolean } => {
    const fromDatasets = dsById.get(parentId);
    if (fromDatasets && fromDatasets.name.trim()) {
      return { name: fromDatasets.name, existsInProject: true };
    }
    const fromNode = nodeById.get(parentId);
    if (fromNode && fromNode.name.trim()) {
      return { name: fromNode.name, existsInProject: true };
    }
    if (edgeParentName && edgeParentName.trim()) {
      return { name: edgeParentName.trim(), existsInProject: true };
    }
    const fromAnc = ancestorById.get(parentId);
    if (fromAnc && fromAnc.name.trim()) {
      return { name: fromAnc.name, existsInProject: true };
    }
    return {
      name: `${parentId.slice(0, 8)}...`,
      existsInProject: false,
    };
  };

  const results: ResolvedUpstreamParent[] = [];
  const seen = new Set<string>();

  const pushParent = (
    parentId: string | null | undefined,
    relationship: 'VERSION_OF' | 'DERIVED_FROM',
    edgeParentName?: string | null
  ) => {
    const normId = (parentId ?? '').trim();
    if (!normId) return;
    const dedupeKey = `${normId}::${relationship}`;
    if (seen.has(dedupeKey)) return;
    seen.add(dedupeKey);
    const { name, existsInProject } = lookupReadableName(normId, edgeParentName);
    results.push({
      datasetId: normId,
      datasetName: name,
      relationship,
      canJump: existsInProject,
    });
  };

  if (dataset.parent_dataset_id) {
    pushParent(dataset.parent_dataset_id, 'VERSION_OF');
  }
  for (const edge of lineageEdges) {
    if (edge.target_id === dataset.id && edge.relationship === 'version_of') {
      pushParent(edge.source_id, 'VERSION_OF', edge.parent_name);
    }
  }

  if (dataset.source_dataset_id) {
    pushParent(dataset.source_dataset_id, 'DERIVED_FROM');
  }
  for (const edge of lineageEdges) {
    if (edge.target_id === dataset.id && edge.relationship === 'derived_from') {
      pushParent(edge.source_id, 'DERIVED_FROM', edge.parent_name);
    }
  }

  return results;
}

export function formatScriptFilenameFromRecord(
  script: Pick<Script, 'name' | 'language'>
): string {
  const ext = getScriptExtension(script.language);
  const rawName = (script.name || '').trim() || 'script';
  return rawName.toLowerCase().endsWith(ext.toLowerCase()) ? rawName : `${rawName}${ext}`;
}

/**
 * Resolve human-readable transformation script display metadata and cross-module `ScriptView`
 * jump eligibility for `dataset`.
 */
export function resolveUpstreamScriptInfo(options: {
  dataset: Dataset;
  scripts?: readonly Script[];
  lineageNodes?: readonly LineageGraphNode[];
  lineageEdges?: readonly LineageGraphEdge[];
  deletedScriptIds?: ReadonlySet<string>;
  hasLockedProvenance?: boolean;
}): ResolvedUpstreamScript | null {
  const {
    dataset,
    scripts = [],
    lineageNodes = [],
    lineageEdges = [],
    deletedScriptIds,
    hasLockedProvenance = false,
  } = options;

  const incomingDerivedEdges = lineageEdges.filter(
    (e) => e.target_id === dataset.id && e.relationship === 'derived_from'
  );
  const effectiveScriptId =
    dataset.script_id ??
    incomingDerivedEdges.find((e) => Boolean(e.script_id))?.script_id ??
    null;

  if (!effectiveScriptId) {
    if (hasLockedProvenance) {
      return {
        scriptId: null,
        filename: null,
        displayName: '转换脚本已删除',
        canJump: false,
        isDeleted: true,
      };
    }
    return null;
  }

  const explicitlyDeleted = Boolean(deletedScriptIds?.has(effectiveScriptId));
  const foundScript = scripts.find((s) => s.id === effectiveScriptId) ?? null;
  if (foundScript && !explicitlyDeleted) {
    const filename = formatScriptFilenameFromRecord(foundScript);
    const displayName = (foundScript.display_name || '').trim() || filename;
    return {
      scriptId: effectiveScriptId,
      filename,
      displayName,
      canJump: true,
      isDeleted: false,
    };
  }

  const edgeWithScript =
    incomingDerivedEdges.find((e) => e.script_id === effectiveScriptId) ??
    lineageEdges.find((e) => e.script_id === effectiveScriptId);
  const nodeWithScript = lineageNodes.find((n) => n.script_id === effectiveScriptId);

  const fallbackFilename =
    edgeWithScript?.script_name ?? nodeWithScript?.script_name ?? null;
  const fallbackDisplay =
    edgeWithScript?.script_display_name ??
    nodeWithScript?.script_display_name ??
    fallbackFilename;

  if (explicitlyDeleted) {
    return {
      scriptId: effectiveScriptId,
      filename: fallbackFilename,
      displayName: fallbackDisplay ?? '转换脚本已删除',
      canJump: false,
      isDeleted: true,
    };
  }

  // If project scripts have been loaded (`scripts.length > 0`) and neither `scripts` nor
  // server-scoped lineage graph edges/nodes recognize `effectiveScriptId`, treat as deleted/missing.
  if (!fallbackDisplay && scripts.length > 0) {
    return {
      scriptId: effectiveScriptId,
      filename: null,
      displayName: '转换脚本已删除',
      canJump: false,
      isDeleted: true,
    };
  }

  if (fallbackDisplay) {
    return {
      scriptId: effectiveScriptId,
      filename: fallbackFilename ?? fallbackDisplay,
      displayName: fallbackDisplay,
      canJump: true,
      isDeleted: false,
    };
  }

  return {
    scriptId: effectiveScriptId,
    filename: `${effectiveScriptId.slice(0, 8)}...`,
    displayName: `${effectiveScriptId.slice(0, 8)}...`,
    canJump: false,
    isDeleted: true,
  };
}

export interface LineageRelationshipOpHandle {
  readonly ticket: number;
  readonly projectId: string;
  readonly datasetId: string;
  readonly scopeKey: string;
  readonly signal: AbortSignal;
  isCurrent: () => boolean;
  release: () => void;
}

/**
 * Ticketed operation guard keyed by `(projectId, datasetId, ticket)` protecting inline relationship
 * Unbind / Rebind mutations and cross-module script lookup against rapid node/project switches.
 *
 * Guarantees:
 * - Switching `(projectId, datasetId)` or issuing a newer mutation on the same dataset immediately
 *   aborts superseded tickets.
 * - Late responses, late `422` errors, and late `finally` blocks from Dataset A or Project A NEVER
 *   overwrite error/success banners or clear loading spinner state on Dataset B / Project B (or a
 *   subsequent request on Dataset A).
 */
export class LineageRelationshipOpGuard {
  private readonly operationKey: string;
  private activeProjectId: string | null = null;
  private activeDatasetId: string | null = null;
  private nextTicket = 0;
  private readonly latestTicketByScope = new Map<string, number>();
  private readonly activeControllers = new Map<
    number,
    { scopeKey: string; abortAndRelease: () => void }
  >();

  constructor(operationKey = 'lineageRelationshipWrite') {
    this.operationKey = operationKey;
  }

  static makeScopeKey(
    projectId: string | null | undefined,
    datasetId: string | null | undefined
  ): string {
    return `${(projectId ?? '').trim()}::${(datasetId ?? '').trim()}`;
  }

  get currentProjectId(): string | null {
    return this.activeProjectId;
  }

  get currentDatasetId(): string | null {
    return this.activeDatasetId;
  }

  /**
   * Synchronize active `(projectId, datasetId)` scope and immediately abort any in-flight tickets
   * belonging to a different dataset or project.
   */
  setActiveScope(projectId: string | null, datasetId: string | null): void {
    const normProject = (projectId ?? '').trim() || null;
    const normDataset = (datasetId ?? '').trim() || null;
    const nextScopeKey = LineageRelationshipOpGuard.makeScopeKey(normProject, normDataset);
    this.activeProjectId = normProject;
    this.activeDatasetId = normDataset;

    for (const [ticket, entry] of [...this.activeControllers.entries()]) {
      if (entry.scopeKey !== nextScopeKey) {
        this.activeControllers.delete(ticket);
        entry.abortAndRelease();
      }
    }
  }

  /**
   * Abort and clear all in-flight relationship tickets (e.g. on component unmount).
   */
  invalidateAll(): void {
    this.nextTicket += 1;
    this.latestTicketByScope.clear();
    for (const [ticket, entry] of [...this.activeControllers.entries()]) {
      this.activeControllers.delete(ticket);
      entry.abortAndRelease();
    }
  }

  begin(options: {
    projectId: string;
    datasetId: string;
    coordinator?: ProjectEpochCoordinator;
  }): LineageRelationshipOpHandle {
    const projectId = options.projectId.trim();
    const datasetId = options.datasetId.trim();
    const scopeKey = LineageRelationshipOpGuard.makeScopeKey(projectId, datasetId);

    this.setActiveScope(projectId, datasetId);

    // Abort any previous in-flight ticket on the same (projectId, datasetId)
    for (const [prevTicket, entry] of [...this.activeControllers.entries()]) {
      if (entry.scopeKey === scopeKey) {
        this.activeControllers.delete(prevTicket);
        entry.abortAndRelease();
      }
    }

    const ticket = ++this.nextTicket;
    this.latestTicketByScope.set(scopeKey, ticket);

    const controller = new AbortController();
    let epochHandle: ScopedOperationHandle | null = null;
    let onEpochAbort: (() => void) | null = null;

    if (options.coordinator) {
      epochHandle = options.coordinator.beginOperation(
        `${this.operationKey}:${datasetId}:${ticket}`,
        projectId
      );
      if (epochHandle.signal.aborted) {
        controller.abort();
      } else {
        onEpochAbort = () => controller.abort();
        epochHandle.signal.addEventListener('abort', onEpochAbort, { once: true });
      }
    }

    let released = false;
    const cleanup = () => {
      if (released) return;
      released = true;
      this.activeControllers.delete(ticket);
      if (epochHandle && onEpochAbort) {
        epochHandle.signal.removeEventListener('abort', onEpochAbort);
      }
      epochHandle?.release();
    };

    const abortAndRelease = () => {
      if (!controller.signal.aborted) {
        controller.abort();
      }
      cleanup();
    };

    this.activeControllers.set(ticket, { scopeKey, abortAndRelease });

    const isCurrent = (): boolean => {
      if (controller.signal.aborted) return false;
      if (this.activeProjectId !== projectId || this.activeDatasetId !== datasetId) {
        return false;
      }
      if (this.latestTicketByScope.get(scopeKey) !== ticket) {
        return false;
      }
      if (epochHandle && !epochHandle.isCurrent()) {
        return false;
      }
      return true;
    };

    return {
      ticket,
      projectId,
      datasetId,
      scopeKey,
      signal: controller.signal,
      isCurrent,
      release: cleanup,
    };
  }

  async run<T>(options: {
    projectId: string;
    datasetId: string;
    coordinator?: ProjectEpochCoordinator;
    getCurrentScope?: () => { projectId: string | null; datasetId: string | null };
    task: (signal: AbortSignal, handle: LineageRelationshipOpHandle) => Promise<T>;
    onStart?: (handle: LineageRelationshipOpHandle) => void;
    onSuccess?: (result: T, handle: LineageRelationshipOpHandle) => void;
    onError?: (
      diagnostic: LineageRelationshipErrorDiagnostic,
      handle: LineageRelationshipOpHandle
    ) => void;
    onSettled?: (handle: LineageRelationshipOpHandle, wasCurrent: boolean) => void;
  }): Promise<T | null> {
    const handle = this.begin({
      projectId: options.projectId,
      datasetId: options.datasetId,
      coordinator: options.coordinator,
    });

    const isScopeStillActive = (): boolean => {
      if (!handle.isCurrent()) return false;
      if (options.getCurrentScope) {
        const live = options.getCurrentScope();
        if (
          (live.projectId ?? '').trim() !== handle.projectId ||
          (live.datasetId ?? '').trim() !== handle.datasetId
        ) {
          return false;
        }
      }
      return true;
    };

    if (!isScopeStillActive()) {
      handle.release();
      return null;
    }

    let settledNotified = false;
    const notifySettled = (wasCurrent: boolean) => {
      if (settledNotified) return;
      settledNotified = true;
      options.onSettled?.(handle, wasCurrent);
    };
    const onSignalAbort = () => {
      notifySettled(false);
    };
    handle.signal.addEventListener('abort', onSignalAbort, { once: true });

    options.onStart?.(handle);

    try {
      const result = await options.task(handle.signal, handle);
      if (!isScopeStillActive()) {
        return null;
      }
      options.onSuccess?.(result, handle);
      return result;
    } catch (err) {
      if (isAbortError(err) || !isScopeStillActive()) {
        return null;
      }
      options.onError?.(parseLineageRelationshipError(err), handle);
      return null;
    } finally {
      handle.signal.removeEventListener('abort', onSignalAbort);
      const wasCurrent = isScopeStillActive();
      handle.release();
      notifySettled(wasCurrent);
    }
  }
}
