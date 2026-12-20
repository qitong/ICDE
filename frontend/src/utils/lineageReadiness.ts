import type {
  CohortDraftDetail,
  CohortDraftSummary,
  Dataset,
  ProjectLineageGraph,
  Script,
} from '../types';
import {
  DEFAULT_LOCK_VERSION_LABEL,
  resolveCatalogStudyLabel,
  resolveCatalogVersionLabel,
  UNCATEGORIZED_STUDY_LABEL,
} from './studyLockCatalog';

export interface ReadinessItem {
  id: string;
  name: string;
  datasetId: string;
  reason: string;
  scriptId?: string;
  draftId?: string;
  fileId?: string;
  pendingCount?: number;
}

export interface ReadinessResult {
  stale: ReadinessItem[];
  oldScriptRevision: ReadinessItem[];
  pendingDraft: ReadinessItem[];
  uncategorized: ReadinessItem[];
  isReady: boolean;
}

export interface ReadinessInput {
  projectId: string;
  datasets: readonly Dataset[];
  scripts: readonly Script[];
  graph: ProjectLineageGraph;
  drafts: readonly CohortDraftDetail[];
}

export interface ReadinessReader {
  listDatasets: (projectId: string, signal: AbortSignal) => Promise<Dataset[]>;
  listScripts: (projectId: string, signal: AbortSignal) => Promise<Script[]>;
  getGraph: (projectId: string, signal: AbortSignal) => Promise<ProjectLineageGraph>;
  listDrafts: (datasetId: string, projectId: string, signal: AbortSignal) => Promise<CohortDraftSummary[]>;
  getDraft: (draftId: string, projectId: string, signal: AbortSignal) => Promise<CohortDraftDetail>;
}

/** Fetch all four read-only evidence sets. Aborted or incomplete reads never produce an "all ready" result. */
export async function loadLineageReadiness(
  reader: ReadinessReader,
  projectId: string,
  signal: AbortSignal
): Promise<ReadinessResult> {
  if (!projectId) throw new Error('请先选择课题项目');
  const [datasets, scripts, graph] = await Promise.all([
    reader.listDatasets(projectId, signal),
    reader.listScripts(projectId, signal),
    reader.getGraph(projectId, signal),
  ]);
  const scopedDatasets = datasets.filter((dataset) => dataset.project_id === projectId);
  const drafts: CohortDraftDetail[] = [];
  // Keep request fan-out bounded for large projects.
  for (let start = 0; start < scopedDatasets.length; start += 4) {
    if (signal.aborted) throw new DOMException('Aborted', 'AbortError');
    const lists = await Promise.all(
      scopedDatasets.slice(start, start + 4).map((dataset) =>
        reader.listDrafts(dataset.id, projectId, signal)
      )
    );
    const candidates = lists.flatMap((list, index) => list.filter((draft) =>
      draft.project_id === projectId &&
      draft.dataset_id === scopedDatasets[start + index].id &&
      draft.status === 'draft'
    ));
    for (let draftStart = 0; draftStart < candidates.length; draftStart += 4) {
      if (signal.aborted) throw new DOMException('Aborted', 'AbortError');
      drafts.push(...await Promise.all(
        candidates.slice(draftStart, draftStart + 4).map((draft) => reader.getDraft(draft.id, projectId, signal))
      ));
    }
  }
  if (signal.aborted) throw new DOMException('Aborted', 'AbortError');
  return buildLineageReadiness({ projectId, datasets: scopedDatasets, scripts, graph, drafts });
}

const compareNames = (a: { name: string; id: string }, b: { name: string; id: string }) =>
  a.name.localeCompare(b.name) || a.id.localeCompare(b.id);

/** Project-scoped, read-only Kahn ordering. A dirty cycle is an error, never a suggested order. */
export function buildLineageReadiness(input: ReadinessInput): ReadinessResult {
  const { projectId, graph } = input;
  if (!projectId || graph.project_id !== projectId) {
    throw new Error('项目血缘响应与当前课题不一致');
  }
  const datasets = input.datasets.filter((d) => d.project_id === projectId);
  const byId = new Map(datasets.map((d) => [d.id, d]));
  const scripts = new Map(input.scripts.filter((s) => s.project_id === projectId).map((s) => [s.id, s]));
  const staleDatasets = datasets.filter((d) => d.type === 'DERIVED' && d.is_stale);
  const staleIds = new Set(staleDatasets.map((d) => d.id));
  const indegree = new Map(staleDatasets.map((d) => [d.id, 0]));
  const children = new Map(staleDatasets.map((d) => [d.id, new Set<string>()]));
  const seenEdges = new Set<string>();

  for (const edge of graph.edges) {
    if (edge.relationship !== 'derived_from' || !byId.has(edge.source_id) || !byId.has(edge.target_id)) continue;
    const key = `${edge.source_id}\0${edge.target_id}`;
    if (seenEdges.has(key)) continue;
    seenEdges.add(key);
    if (staleIds.has(edge.source_id) && staleIds.has(edge.target_id)) {
      children.get(edge.source_id)!.add(edge.target_id);
      indegree.set(edge.target_id, indegree.get(edge.target_id)! + 1);
    }
  }

  const stale: ReadinessItem[] = [];
  let layer = staleDatasets.filter((d) => indegree.get(d.id) === 0).sort(compareNames);
  while (layer.length) {
    const next = new Set<string>();
    for (const dataset of layer) {
      stale.push({
        id: dataset.id,
        name: dataset.name,
        datasetId: dataset.id,
        reason: dataset.stale_reason?.trim() || '未记录过期根因，请在数据集详情核查',
      });
      for (const childId of children.get(dataset.id) ?? []) {
        const remaining = indegree.get(childId)! - 1;
        indegree.set(childId, remaining);
        if (remaining === 0) next.add(childId);
      }
    }
    layer = [...next].map((id) => byId.get(id)!).sort(compareNames);
  }
  if (stale.length !== staleDatasets.length) {
    throw new Error('项目过期派生链存在环路，无法给出可靠重算顺序');
  }

  const oldScriptRevision: ReadinessItem[] = [];
  const seenLocks = new Set<string>();
  for (const edge of graph.edges) {
    if (edge.relationship !== 'derived_from') continue;
    const dataset = byId.get(edge.target_id);
    const script = edge.script_id ? scripts.get(edge.script_id) : undefined;
    if (!dataset || dataset.type !== 'DERIVED' || !byId.has(edge.source_id) || !script) continue;
    const locked = edge.script_revision_number;
    const latest = script.current_revision_number;
    if (!Number.isInteger(locked) || !Number.isInteger(latest) || !locked || !latest || locked >= latest) continue;
    const key = `${dataset.id}\0${script.id}`;
    if (seenLocks.has(key)) continue;
    seenLocks.add(key);
    oldScriptRevision.push({
      id: key,
      name: dataset.name,
      datasetId: dataset.id,
      scriptId: script.id,
      reason: `${script.display_name || script.name}：锁定 r${locked}，最新 r${latest}`,
    });
  }
  oldScriptRevision.sort(compareNames);

  const pendingDraft = input.drafts
    .filter((draft) =>
      draft.project_id === projectId &&
      byId.has(draft.dataset_id) &&
      draft.status === 'draft' &&
      draft.consort.total_pending_adjudication_count > 0
    )
    .map((draft) => ({
      id: draft.id,
      name: draft.name,
      datasetId: draft.dataset_id,
      draftId: draft.id,
      fileId: draft.file_id,
      pendingCount: draft.consort.total_pending_adjudication_count,
      reason: `${draft.consort.total_pending_adjudication_count} 例不完整日期待裁定`,
    }))
    .sort(compareNames);

  const uncategorized = datasets
    .filter((dataset) =>
      resolveCatalogStudyLabel(dataset.study_name) === UNCATEGORIZED_STUDY_LABEL ||
      resolveCatalogVersionLabel(dataset.version_name) === DEFAULT_LOCK_VERSION_LABEL
    )
    .map((dataset) => ({
      id: dataset.id,
      name: dataset.name,
      datasetId: dataset.id,
      reason: `${resolveCatalogStudyLabel(dataset.study_name)} / ${resolveCatalogVersionLabel(dataset.version_name)}`,
    }))
    .sort(compareNames);

  return {
    stale,
    oldScriptRevision,
    pendingDraft,
    uncategorized,
    isReady: !stale.length && !oldScriptRevision.length && !pendingDraft.length && !uncategorized.length,
  };
}
