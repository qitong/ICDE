import type {
  Dataset,
  DatasetMetadata,
  DatasetType,
  LineageEdgeRelationship,
  LineageGraphEdge,
  LineageGraphNode,
  Project,
  ProjectLineageGraph,
  SeedLineageDemoResponse,
} from '../types';
import {
  isAbortError,
  type ProjectEpochCoordinator,
  type ScopedOperationHandle,
} from './workspaceState';

export const SYN_LINEAGE_DEMO_PROJECT_NAME = 'SYN-LINEAGE-DEMO';

/**
 * Strictly identify whether a project is the server-verified official `SYN-LINEAGE-DEMO`
 * synthetic demo workspace. Driven exclusively by the read-only backend field
 * `is_verified_synthetic_lineage_demo` — never by user-editable `name` or `description`.
 */
export function isSyntheticLineageDemoProject(
  project:
    | Pick<Project, 'is_verified_synthetic_lineage_demo'>
    | {
        name?: string;
        description?: string | null;
        is_verified_synthetic_lineage_demo?: boolean | null;
      }
    | null
    | undefined
): boolean {
  return project?.is_verified_synthetic_lineage_demo === true;
}

export const LINEAGE_NODE_WIDTH = 204;
export const LINEAGE_NODE_HEIGHT = 64;
export const LINEAGE_HORIZONTAL_GAP = 136;
export const LINEAGE_VERTICAL_GAP = 56;
export const LINEAGE_VIEWBOX_PADDING = 56;

export interface PositionedLineageNode {
  id: string;
  name: string;
  type: DatasetType;
  version: string | null;
  x: number;
  y: number;
  width: number;
  height: number;
  column: number;
  row: number;
  isFocused: boolean;
  isStale: boolean;
  staleReason: string | null;
  scriptId: string | null;
  scriptName: string | null;
  rowCount: number | null;
  columnCount: number | null;
  hopDistance: number | null;
}

export interface PositionedLineageEdge {
  id: string;
  sourceId: string;
  targetId: string;
  relationship: LineageEdgeRelationship;
  scriptId: string | null;
  scriptName: string | null;
  fromX: number;
  fromY: number;
  toX: number;
  toY: number;
  orientation: 'horizontal' | 'vertical' | 'back_edge' | 'self_loop';
  isCycleBackEdge: boolean;
}

export interface LineageLayoutBounds {
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
  width: number;
  height: number;
}

export interface LineageLayoutResult {
  nodes: PositionedLineageNode[];
  edges: PositionedLineageEdge[];
  bounds: LineageLayoutBounds;
  detectedCycle: boolean;
  usedLegacyFallback: boolean;
}

export interface ComputeLineageLayoutInput {
  lineageData?: DatasetMetadata | null;
  projectGraph?: ProjectLineageGraph | null;
  nodes?: LineageGraphNode[];
  edges?: LineageGraphEdge[];
  focusDatasetId?: string | null;
  datasets?: Dataset[];
}

function normalizeGraphFromLegacy(
  lineageData: DatasetMetadata,
  datasetsById: Map<string, Dataset>,
  focusDatasetId: string | null
): { nodes: LineageGraphNode[]; edges: LineageGraphEdge[] } {
  const effectiveFocusId = focusDatasetId ?? lineageData.dataset.id;
  const nodeMap = new Map<string, LineageGraphNode>();

  const ensureNode = (
    id: string,
    name: string,
    type: DatasetType,
    hopDistance: number
  ) => {
    if (nodeMap.has(id)) return;
    const ds = datasetsById.get(id);
    nodeMap.set(id, {
      id,
      name,
      type,
      version: ds?.version_name ?? ds?.crf_version ?? null,
      is_focused: id === effectiveFocusId,
      is_stale: ds?.is_stale ?? false,
      stale_reason: ds?.stale_reason ?? null,
      script_id: ds?.script_id ?? null,
      script_name: null,
      row_count: ds?.row_count ?? null,
      column_count: ds?.column_count ?? null,
      hop_distance: hopDistance,
    });
  };

  ensureNode(
    lineageData.dataset.id,
    lineageData.dataset.name,
    lineageData.dataset.type,
    0
  );

  const edgeMap = new Map<string, LineageGraphEdge>();
  const addEdge = (
    sourceId: string,
    targetId: string,
    relationship: LineageEdgeRelationship
  ) => {
    const key = `${sourceId}::${targetId}::${relationship}`;
    if (!edgeMap.has(key)) {
      edgeMap.set(key, {
        id: `edge:${sourceId}:${targetId}:${relationship}`,
        source_id: sourceId,
        target_id: targetId,
        relationship,
        script_id: null,
        script_name: null,
      });
    }
  };

  for (const anc of lineageData.ancestors ?? []) {
    ensureNode(anc.id, anc.name, anc.type, 1);
    const rel: LineageEdgeRelationship =
      anc.relationship === 'version_parent' ? 'version_of' : 'derived_from';
    addEdge(anc.id, lineageData.dataset.id, rel);
  }

  for (const desc of lineageData.descendants ?? []) {
    ensureNode(desc.id, desc.name, desc.type, 1);
    const rel: LineageEdgeRelationship =
      desc.relationship === 'version_child' ? 'version_of' : 'derived_from';
    addEdge(lineageData.dataset.id, desc.id, rel);
  }

  return {
    nodes: Array.from(nodeMap.values()),
    edges: Array.from(edgeMap.values()),
  };
}

/**
 * Pure zero-DOM multi-hop DAG layered layout engine:
 * - Accepts explicit `nodes[]` + `edges[]` (dataset connected subgraph or full project graph)
 *   and gracefully falls back to 1-hop graph construction if a legacy payload lacks `nodes`/`edges`.
 * - Runs deterministic Kahn topological ordering with cycle-breaking fallback so dirty self-loops
 *   (`A -> A`) or multi-hop cycles (`A <-> B`) always terminate in `O(V + E)` without crashing.
 * - Places `version_of` chains vertically within the same derivation tier when possible and
 *   `derived_from` hops horizontally left-to-right, guaranteeing zero bounding-box overlaps and
 *   zero fabricated shortcut edges.
 */
export function computeLineageLayout(
  input: ComputeLineageLayoutInput
): LineageLayoutResult {
  const datasetsById = new Map<string, Dataset>();
  for (const ds of input.datasets ?? []) {
    datasetsById.set(ds.id, ds);
  }

  let rawNodes: LineageGraphNode[] = [];
  let rawEdges: LineageGraphEdge[] = [];
  let usedLegacyFallback = false;

  if (input.nodes && input.edges) {
    rawNodes = input.nodes;
    rawEdges = input.edges;
  } else if (input.projectGraph) {
    rawNodes = input.projectGraph.nodes;
    rawEdges = input.projectGraph.edges;
  } else if (
    input.lineageData &&
    Array.isArray(input.lineageData.nodes) &&
    Array.isArray(input.lineageData.edges)
  ) {
    rawNodes = input.lineageData.nodes;
    rawEdges = input.lineageData.edges;
  } else if (input.lineageData) {
    usedLegacyFallback = true;
    const fallback = normalizeGraphFromLegacy(
      input.lineageData,
      datasetsById,
      input.focusDatasetId ?? null
    );
    rawNodes = fallback.nodes;
    rawEdges = fallback.edges;
  }

  if (rawNodes.length === 0) {
    return {
      nodes: [],
      edges: [],
      bounds: {
        minX: 0,
        minY: 0,
        maxX: 800,
        maxY: 400,
        width: 800,
        height: 400,
      },
      detectedCycle: false,
      usedLegacyFallback,
    };
  }

  const explicitFocusId =
    input.focusDatasetId ??
    input.lineageData?.dataset.id ??
    rawNodes.find((n) => n.is_focused)?.id ??
    null;

  // 1. Deduplicate nodes preserving deterministic input order
  const uniqueNodes: LineageGraphNode[] = [];
  const nodeById = new Map<string, LineageGraphNode>();
  const inputOrderIndex = new Map<string, number>();

  for (const n of rawNodes) {
    if (!n || !n.id || nodeById.has(n.id)) continue;
    nodeById.set(n.id, n);
    inputOrderIndex.set(n.id, uniqueNodes.length);
    uniqueNodes.push(n);
  }

  // 2. Deduplicate directed edges strictly over existing node IDs (zero fabricated edges)
  const dedupedEdges: LineageGraphEdge[] = [];
  const edgeByKey = new Map<string, LineageGraphEdge>();

  for (const e of rawEdges) {
    if (!e || !nodeById.has(e.source_id) || !nodeById.has(e.target_id)) {
      continue;
    }
    const rel: LineageEdgeRelationship =
      e.relationship === 'version_of' ? 'version_of' : 'derived_from';
    const key = `${e.source_id}::${e.target_id}::${rel}`;
    const existing = edgeByKey.get(key);
    if (!existing) {
      const normalized: LineageGraphEdge = {
        id: e.id || `edge:${e.source_id}:${e.target_id}:${rel}`,
        source_id: e.source_id,
        target_id: e.target_id,
        relationship: rel,
        script_id: e.script_id ?? null,
        script_name: e.script_name ?? null,
      };
      edgeByKey.set(key, normalized);
      dedupedEdges.push(normalized);
    } else if (!existing.script_name && e.script_name) {
      existing.script_id = e.script_id ?? existing.script_id ?? null;
      existing.script_name = e.script_name;
    }
  }

  // 3. Deterministic Kahn topological sort + greedy cycle-breaking fallback
  let detectedCycle = false;
  const nonSelfEdges: LineageGraphEdge[] = [];
  const outgoing = new Map<string, LineageGraphEdge[]>();
  const incomingCount = new Map<string, number>();
  const outgoingCount = new Map<string, number>();

  for (const n of uniqueNodes) {
    outgoing.set(n.id, []);
    incomingCount.set(n.id, 0);
    outgoingCount.set(n.id, 0);
  }

  for (const e of dedupedEdges) {
    if (e.source_id === e.target_id) {
      detectedCycle = true;
      continue;
    }
    nonSelfEdges.push(e);
    outgoing.get(e.source_id)!.push(e);
    incomingCount.set(e.target_id, (incomingCount.get(e.target_id) ?? 0) + 1);
    outgoingCount.set(e.source_id, (outgoingCount.get(e.source_id) ?? 0) + 1);
  }

  const remaining = new Set<string>(uniqueNodes.map((n) => n.id));
  const topoOrder: string[] = [];
  const topoPosition = new Map<string, number>();

  while (remaining.size > 0) {
    const zeroInDegree: string[] = [];
    for (const id of remaining) {
      if ((incomingCount.get(id) ?? 0) <= 0) {
        zeroInDegree.push(id);
      }
    }

    let pickedId: string;
    if (zeroInDegree.length > 0) {
      zeroInDegree.sort(
        (a, b) => (inputOrderIndex.get(a) ?? 0) - (inputOrderIndex.get(b) ?? 0)
      );
      pickedId = zeroInDegree[0];
    } else {
      // Directed cycle detected: deterministically peel highest (out - in), tie-break by input order
      detectedCycle = true;
      const candidates = Array.from(remaining);
      candidates.sort((a, b) => {
        const scoreA = (outgoingCount.get(a) ?? 0) - (incomingCount.get(a) ?? 0);
        const scoreB = (outgoingCount.get(b) ?? 0) - (incomingCount.get(b) ?? 0);
        if (scoreB !== scoreA) return scoreB - scoreA;
        return (inputOrderIndex.get(a) ?? 0) - (inputOrderIndex.get(b) ?? 0);
      });
      pickedId = candidates[0];
    }

    remaining.delete(pickedId);
    topoPosition.set(pickedId, topoOrder.length);
    topoOrder.push(pickedId);

    for (const edge of outgoing.get(pickedId) ?? []) {
      if (remaining.has(edge.target_id)) {
        incomingCount.set(
          edge.target_id,
          (incomingCount.get(edge.target_id) ?? 1) - 1
        );
        outgoingCount.set(
          pickedId,
          Math.max(0, (outgoingCount.get(pickedId) ?? 1) - 1)
        );
      }
    }
  }

  const backEdgeKeys = new Set<string>();
  const forwardIncoming = new Map<string, LineageGraphEdge[]>();
  for (const n of uniqueNodes) {
    forwardIncoming.set(n.id, []);
  }
  for (const e of nonSelfEdges) {
    const srcPos = topoPosition.get(e.source_id) ?? 0;
    const dstPos = topoPosition.get(e.target_id) ?? 0;
    const key = `${e.source_id}::${e.target_id}::${e.relationship}`;
    if (srcPos > dstPos) {
      detectedCycle = true;
      backEdgeKeys.add(key);
    } else {
      forwardIncoming.get(e.target_id)!.push(e);
    }
  }

  // 4. Assign horizontal derivation column (`column`) and vertical version depth (`versionDepth`)
  const nodeColumn = new Map<string, number>();
  const versionDepth = new Map<string, number>();
  const sameColVersionParent = new Map<string, string>();

  for (const id of topoOrder) {
    let col = 0;
    for (const inEdge of forwardIncoming.get(id) ?? []) {
      const parentCol = nodeColumn.get(inEdge.source_id) ?? 0;
      if (inEdge.relationship === 'derived_from') {
        col = Math.max(col, parentCol + 1);
      } else {
        col = Math.max(col, parentCol);
      }
    }
    nodeColumn.set(id, col);

    let vDepth = 0;
    for (const inEdge of forwardIncoming.get(id) ?? []) {
      if (
        inEdge.relationship === 'version_of' &&
        (nodeColumn.get(inEdge.source_id) ?? 0) === col
      ) {
        const candidateDepth = (versionDepth.get(inEdge.source_id) ?? 0) + 1;
        if (candidateDepth > vDepth) {
          vDepth = candidateDepth;
          sameColVersionParent.set(id, inEdge.source_id);
        }
      }
    }
    versionDepth.set(id, vDepth);
  }

  // 5. Group nodes per column, keeping same-column version chains contiguous (V1 directly above V2)
  const columnsMap = new Map<number, string[]>();
  for (const id of topoOrder) {
    const col = nodeColumn.get(id) ?? 0;
    const list = columnsMap.get(col);
    if (list) {
      list.push(id);
    } else {
      columnsMap.set(col, [id]);
    }
  }

  const sortedColumnIndices = Array.from(columnsMap.keys()).sort((a, b) => a - b);
  const assignedRow = new Map<string, number>();

  const findVersionChainRoot = (id: string): string => {
    let cur = id;
    const seen = new Set<string>([cur]);
    while (sameColVersionParent.has(cur)) {
      const p = sameColVersionParent.get(cur)!;
      if (seen.has(p)) break;
      seen.add(p);
      cur = p;
    }
    return cur;
  };

  for (const colIdx of sortedColumnIndices) {
    const colNodeIds = columnsMap.get(colIdx)!;

    // Group by same-column version root so V1 -> V2 stay together vertically
    const chainGroups = new Map<string, string[]>();
    for (const id of colNodeIds) {
      const root = findVersionChainRoot(id);
      const grp = chainGroups.get(root);
      if (grp) {
        grp.push(id);
      } else {
        chainGroups.set(root, [id]);
      }
    }

    for (const grp of chainGroups.values()) {
      grp.sort((a, b) => {
        const dDiff = (versionDepth.get(a) ?? 0) - (versionDepth.get(b) ?? 0);
        if (dDiff !== 0) return dDiff;
        return (topoPosition.get(a) ?? 0) - (topoPosition.get(b) ?? 0);
      });
    }

    // Barycenter heuristic from left-column parents for clean zero-crossing ordering
    const groupScore = (grp: string[]): number => {
      const parentRows: number[] = [];
      for (const memberId of grp) {
        for (const inEdge of forwardIncoming.get(memberId) ?? []) {
          const pCol = nodeColumn.get(inEdge.source_id) ?? 0;
          if (pCol < colIdx && assignedRow.has(inEdge.source_id)) {
            parentRows.push(assignedRow.get(inEdge.source_id)!);
          }
        }
      }
      if (parentRows.length > 0) {
        return parentRows.reduce((acc, r) => acc + r, 0) / parentRows.length;
      }
      return inputOrderIndex.get(grp[0]) ?? 0;
    };

    const orderedGroups = Array.from(chainGroups.values()).sort((gA, gB) => {
      const sDiff = groupScore(gA) - groupScore(gB);
      if (Math.abs(sDiff) > 1e-6) return sDiff;
      return (inputOrderIndex.get(gA[0]) ?? 0) - (inputOrderIndex.get(gB[0]) ?? 0);
    });

    const flattened: string[] = [];
    for (const grp of orderedGroups) {
      for (const memberId of grp) {
        assignedRow.set(memberId, flattened.length);
        flattened.push(memberId);
      }
    }
    columnsMap.set(colIdx, flattened);
  }

  // 6. Compute exact pixel coordinates with provable zero bounding-box overlap
  const maxRowsInAnyCol = Math.max(
    1,
    ...sortedColumnIndices.map((c) => columnsMap.get(c)!.length)
  );
  const rowPitch = LINEAGE_NODE_HEIGHT + LINEAGE_VERTICAL_GAP;
  const colPitch = LINEAGE_NODE_WIDTH + LINEAGE_HORIZONTAL_GAP;
  const totalCanvasSpanHeight = (maxRowsInAnyCol - 1) * rowPitch;

  const positionedById = new Map<string, PositionedLineageNode>();
  const positionedNodes: PositionedLineageNode[] = [];

  sortedColumnIndices.forEach((colValue, denseColIndex) => {
    const colNodeIds = columnsMap.get(colValue)!;
    const colSpanHeight = (colNodeIds.length - 1) * rowPitch;
    const startY =
      120 + (totalCanvasSpanHeight - colSpanHeight) / 2;
    const centerX = 160 + denseColIndex * colPitch;

    colNodeIds.forEach((id, rowIdx) => {
      const raw = nodeById.get(id)!;
      const ds = datasetsById.get(id);
      const centerY = startY + rowIdx * rowPitch;
      const isFocused =
        explicitFocusId !== null ? id === explicitFocusId : Boolean(raw.is_focused);

      const effectiveStale = raw.is_stale ?? ds?.is_stale ?? false;
      const pNode: PositionedLineageNode = {
        id: raw.id,
        name: raw.name,
        type: raw.type,
        version: raw.version ?? ds?.version_name ?? ds?.crf_version ?? null,
        x: centerX,
        y: centerY,
        width: LINEAGE_NODE_WIDTH,
        height: LINEAGE_NODE_HEIGHT,
        column: denseColIndex,
        row: rowIdx,
        isFocused,
        isStale: effectiveStale,
        staleReason: effectiveStale ? (raw.stale_reason ?? ds?.stale_reason ?? null) : null,
        scriptId: raw.script_id ?? ds?.script_id ?? null,
        scriptName: raw.script_name ?? null,
        rowCount: raw.row_count ?? ds?.row_count ?? null,
        columnCount: raw.column_count ?? ds?.column_count ?? null,
        hopDistance: raw.hop_distance ?? null,
      };
      positionedById.set(id, pNode);
      positionedNodes.push(pNode);
    });
  });

  // 7. Compute edge anchor coordinates (separating dual-parent incoming ports cleanly)
  const horizontalIncomingByTarget = new Map<string, LineageGraphEdge[]>();
  const horizontalOutgoingBySource = new Map<string, LineageGraphEdge[]>();

  for (const e of dedupedEdges) {
    const src = positionedById.get(e.source_id)!;
    const dst = positionedById.get(e.target_id)!;
    const key = `${e.source_id}::${e.target_id}::${e.relationship}`;
    if (e.source_id !== e.target_id && !backEdgeKeys.has(key) && dst.column > src.column) {
      const inList = horizontalIncomingByTarget.get(dst.id) ?? [];
      inList.push(e);
      horizontalIncomingByTarget.set(dst.id, inList);

      const outList = horizontalOutgoingBySource.get(src.id) ?? [];
      outList.push(e);
      horizontalOutgoingBySource.set(src.id, outList);
    }
  }

  for (const list of horizontalIncomingByTarget.values()) {
    list.sort(
      (a, b) =>
        (positionedById.get(a.source_id)?.y ?? 0) -
        (positionedById.get(b.source_id)?.y ?? 0)
    );
  }
  for (const list of horizontalOutgoingBySource.values()) {
    list.sort(
      (a, b) =>
        (positionedById.get(a.target_id)?.y ?? 0) -
        (positionedById.get(b.target_id)?.y ?? 0)
    );
  }

  const portVerticalOffset = (index: number, count: number): number => {
    if (count <= 1) return 0;
    const maxSpread = Math.min(26, (count - 1) * 12);
    return -maxSpread / 2 + (index / (count - 1)) * maxSpread;
  };

  const positionedEdges: PositionedLineageEdge[] = dedupedEdges.map((e) => {
    const src = positionedById.get(e.source_id)!;
    const dst = positionedById.get(e.target_id)!;
    const key = `${e.source_id}::${e.target_id}::${e.relationship}`;
    const isBack = backEdgeKeys.has(key);

    if (e.source_id === e.target_id) {
      return {
        id: e.id,
        sourceId: e.source_id,
        targetId: e.target_id,
        relationship: e.relationship,
        scriptId: e.script_id ?? null,
        scriptName: e.script_name ?? null,
        fromX: src.x + src.width / 2 - 22,
        fromY: src.y - src.height / 2,
        toX: src.x + src.width / 2,
        toY: src.y - 6,
        orientation: 'self_loop',
        isCycleBackEdge: true,
      };
    }

    if (src.column === dst.column) {
      if (src.y < dst.y && !isBack) {
        return {
          id: e.id,
          sourceId: e.source_id,
          targetId: e.target_id,
          relationship: e.relationship,
          scriptId: e.script_id ?? null,
          scriptName: e.script_name ?? null,
          fromX: src.x,
          fromY: src.y + src.height / 2,
          toX: dst.x,
          toY: dst.y - dst.height / 2,
          orientation: 'vertical',
          isCycleBackEdge: false,
        };
      }
      // Vertical cycle back-edge (bottom node pointing back up to top node)
      return {
        id: e.id,
        sourceId: e.source_id,
        targetId: e.target_id,
        relationship: e.relationship,
        scriptId: e.script_id ?? null,
        scriptName: e.script_name ?? null,
        fromX: src.x + src.width / 2,
        fromY: src.y,
        toX: dst.x + dst.width / 2,
        toY: dst.y,
        orientation: 'back_edge',
        isCycleBackEdge: true,
      };
    }

    if (!isBack && dst.column > src.column) {
      const outSiblings = horizontalOutgoingBySource.get(src.id) ?? [e];
      const inSiblings = horizontalIncomingByTarget.get(dst.id) ?? [e];
      const outIdx = Math.max(0, outSiblings.indexOf(e));
      const inIdx = Math.max(0, inSiblings.indexOf(e));

      return {
        id: e.id,
        sourceId: e.source_id,
        targetId: e.target_id,
        relationship: e.relationship,
        scriptId: e.script_id ?? null,
        scriptName: e.script_name ?? null,
        fromX: src.x + src.width / 2,
        fromY: src.y + portVerticalOffset(outIdx, outSiblings.length),
        toX: dst.x - dst.width / 2,
        toY: dst.y + portVerticalOffset(inIdx, inSiblings.length),
        orientation: 'horizontal',
        isCycleBackEdge: false,
      };
    }

    // Horizontal cycle back-edge (`dst.column < src.column`)
    return {
      id: e.id,
      sourceId: e.source_id,
      targetId: e.target_id,
      relationship: e.relationship,
      scriptId: e.script_id ?? null,
      scriptName: e.script_name ?? null,
      fromX: src.x,
      fromY: src.y + src.height / 2,
      toX: dst.x,
      toY: dst.y + dst.height / 2,
      orientation: 'back_edge',
      isCycleBackEdge: true,
    };
  });

  // 8. Compute adaptive viewBox bounds encompassing all nodes and loop/script clearances
  const xs = positionedNodes.map((n) => n.x);
  const ys = positionedNodes.map((n) => n.y);
  const extraTop = positionedEdges.some((e) => e.orientation === 'self_loop') ? 36 : 0;
  const extraBottom = positionedEdges.some((e) => e.orientation === 'back_edge') ? 44 : 0;

  const minX =
    Math.min(...xs) - LINEAGE_NODE_WIDTH / 2 - LINEAGE_VIEWBOX_PADDING;
  const maxX =
    Math.max(...xs) + LINEAGE_NODE_WIDTH / 2 + LINEAGE_VIEWBOX_PADDING;
  const minY =
    Math.min(...ys) - LINEAGE_NODE_HEIGHT / 2 - LINEAGE_VIEWBOX_PADDING - extraTop;
  const maxY =
    Math.max(...ys) + LINEAGE_NODE_HEIGHT / 2 + LINEAGE_VIEWBOX_PADDING + extraBottom;

  return {
    nodes: positionedNodes,
    edges: positionedEdges,
    bounds: {
      minX,
      minY,
      maxX,
      maxY,
      width: Math.max(400, maxX - minX),
      height: Math.max(260, maxY - minY),
    },
    detectedCycle,
    usedLegacyFallback,
  };
}

export interface LineageDemoLoadGuardRefs {
  inFlight: boolean;
  seq: number;
  controller?: AbortController | null;
  isStillCurrent?: (() => boolean) | null;
}

/**
 * Explicitly invalidate and abort any in-flight `loadSyntheticLineageDemo` request when the user
 * selects another project, deletes/resets the active project, or unmounts the workspace provider.
 */
export function invalidateLineageDemoLoad(
  refs: LineageDemoLoadGuardRefs,
  callbacks?: {
    onLoading?: (loading: boolean) => void;
    onError?: (message: string | null) => void;
  }
): void {
  const hadActiveRun = refs.inFlight || Boolean(refs.controller);
  refs.seq += 1;
  refs.inFlight = false;
  refs.isStillCurrent = null;
  const ctrl = refs.controller;
  refs.controller = null;
  if (ctrl && !ctrl.signal.aborted) {
    ctrl.abort();
  }
  if (hadActiveRun) {
    callbacks?.onLoading?.(false);
  }
  callbacks?.onError?.(null);
}

/**
 * Concurrency-, epoch-, abort-, and unmount-guarded async flow for loading `SYN-LINEAGE-DEMO`:
 * - Drops duplicate re-entrant clicks while a still-valid run is in flight.
 * - Binds to `ProjectEpochCoordinator` + `AbortController` + component mount state so switching,
 *   deleting, resetting projects, or unmounting aborts in-flight requests and immediately unlocks
 *   `loading` state without freezing UI buttons.
 * - Strictly validates epoch/seq/abort/mount state BEFORE and AFTER every `await` (including inside
 *   `catch` before reporting `onError`), silently discarding delayed successes and delayed 409/500
 *   errors so Project B is never hijacked or polluted.
 */
export async function runLoadSyntheticLineageDemoFlow(params: {
  refs: LineageDemoLoadGuardRefs;
  coordinator?: ProjectEpochCoordinator;
  isMounted?: () => boolean;
  seedLineageDemo: (signal?: AbortSignal) => Promise<SeedLineageDemoResponse>;
  listProjects: (signal?: AbortSignal) => Promise<Project[]>;
  onProjectsLoaded: (projects: Project[]) => void;
  switchProject: (projectId: string) => Promise<void>;
  isProjectStillActive: (projectId: string) => boolean;
  focusDatasetLineage: (datasetId: string, projectId: string) => Promise<void>;
  onLoading: (loading: boolean) => void;
  onError: (message: string | null) => void;
}): Promise<SeedLineageDemoResponse | null> {
  const {
    refs,
    coordinator,
    isMounted = () => true,
    seedLineageDemo,
    listProjects,
    onProjectsLoaded,
    switchProject,
    isProjectStillActive,
    focusDatasetLineage,
    onLoading,
    onError,
  } = params;

  if (!isMounted()) {
    return null;
  }

  if (refs.inFlight && (!refs.isStillCurrent || refs.isStillCurrent())) {
    return null;
  }

  const capturedSeq = ++refs.seq;
  refs.inFlight = true;

  let preSwitchOp: ScopedOperationHandle | null = coordinator
    ? coordinator.beginOperation('seedLineageDemo')
    : null;
  const standaloneController: AbortController | null = preSwitchOp
    ? null
    : new AbortController();
  let postSwitchOp: ScopedOperationHandle | null = null;
  let phase: 'pre_switch' | 'switching' | 'post_switch' = 'pre_switch';
  let expectedPostSwitchProjectId: string | null = null;
  let epochBeforeSwitch: number | null = null;

  const isRunValid = (): boolean => {
    if (!isMounted() || refs.seq !== capturedSeq) {
      return false;
    }
    if (phase === 'pre_switch') {
      if (preSwitchOp) {
        return preSwitchOp.isCurrent();
      }
      return !standaloneController!.signal.aborted;
    }
    if (phase === 'switching') {
      if (expectedPostSwitchProjectId === null) {
        return false;
      }
      if (standaloneController && standaloneController.signal.aborted) {
        return false;
      }
      if (coordinator && epochBeforeSwitch !== null) {
        const currentEpoch = coordinator.currentEpoch;
        if (currentEpoch === epochBeforeSwitch) {
          return isProjectStillActive(expectedPostSwitchProjectId);
        }
        if (currentEpoch === epochBeforeSwitch + 1) {
          return (
            coordinator.currentProjectId === expectedPostSwitchProjectId &&
            isProjectStillActive(expectedPostSwitchProjectId)
          );
        }
        return false;
      }
      return isProjectStillActive(expectedPostSwitchProjectId);
    }
    // phase === 'post_switch'
    if (expectedPostSwitchProjectId === null) {
      return false;
    }
    if (postSwitchOp) {
      return (
        postSwitchOp.isCurrent() &&
        isProjectStillActive(expectedPostSwitchProjectId)
      );
    }
    return (
      !standaloneController!.signal.aborted &&
      isProjectStillActive(expectedPostSwitchProjectId)
    );
  };

  const initialSignal = preSwitchOp
    ? preSwitchOp.signal
    : standaloneController!.signal;
  refs.controller = preSwitchOp ? preSwitchOp.controller : standaloneController;
  refs.isStillCurrent = isRunValid;

  const onSignalAborted = () => {
    if (refs.seq === capturedSeq) {
      refs.inFlight = false;
      refs.isStillCurrent = null;
      refs.controller = null;
      if (isMounted()) {
        onLoading(false);
      }
    }
  };
  initialSignal.addEventListener('abort', onSignalAborted, { once: true });

  onLoading(true);
  onError(null);

  try {
    if (!isRunValid()) {
      return null;
    }
    const seeded = await seedLineageDemo(initialSignal);
    if (!isRunValid()) {
      return null;
    }

    const projects = await listProjects(initialSignal);
    if (!isRunValid()) {
      return null;
    }
    onProjectsLoaded(projects);

    // Release pre-switch handle right before our own internal project switch advances epoch once
    initialSignal.removeEventListener('abort', onSignalAborted);
    if (preSwitchOp) {
      preSwitchOp.release();
      preSwitchOp = null;
    }
    phase = 'switching';
    expectedPostSwitchProjectId = seeded.project_id;
    epochBeforeSwitch = coordinator ? coordinator.currentEpoch : null;

    if (!isMounted() || refs.seq !== capturedSeq) {
      return null;
    }
    await switchProject(seeded.project_id);
    if (!isRunValid()) {
      return null;
    }

    if (coordinator) {
      postSwitchOp = coordinator.beginOperation(
        'seedLineageDemoFocus',
        seeded.project_id
      );
      refs.controller = postSwitchOp.controller;
      postSwitchOp.signal.addEventListener('abort', onSignalAborted, {
        once: true,
      });
    }
    phase = 'post_switch';

    if (seeded.focus_dataset_id) {
      if (!isRunValid()) {
        return null;
      }
      await focusDatasetLineage(seeded.focus_dataset_id, seeded.project_id);
      if (!isRunValid()) {
        return null;
      }
    }

    return seeded;
  } catch (err) {
    if (isRunValid() && !isAbortError(err)) {
      const msg =
        err instanceof Error
          ? err.message
          : '加载合成血缘 Demo 失败，请稍后重试';
      onError(msg);
    }
    return null;
  } finally {
    initialSignal.removeEventListener('abort', onSignalAborted);
    if (postSwitchOp) {
      postSwitchOp.signal.removeEventListener('abort', onSignalAborted);
      postSwitchOp.release();
    }
    if (preSwitchOp) {
      preSwitchOp.release();
    }
    if (refs.seq === capturedSeq) {
      refs.inFlight = false;
      refs.isStillCurrent = null;
      refs.controller = null;
      if (isMounted()) {
        onLoading(false);
      }
    }
  }
}
