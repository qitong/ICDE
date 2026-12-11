import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type {
  DatasetMetadata,
  LineageGraphEdge,
  LineageGraphNode,
  Project,
  SeedLineageDemoResponse,
} from '../../types';
import {
  computeLineageLayout,
  invalidateLineageDemoLoad,
  isSyntheticLineageDemoProject,
  LINEAGE_NODE_HEIGHT,
  LINEAGE_NODE_WIDTH,
  runLoadSyntheticLineageDemoFlow,
  type LineageDemoLoadGuardRefs,
  type PositionedLineageNode,
} from '../lineageLayout';
import { ProjectEpochCoordinator } from '../workspaceState';

function assertZeroBoundingBoxOverlap(nodes: PositionedLineageNode[]): void {
  for (let i = 0; i < nodes.length; i++) {
    const a = nodes[i];
    assert.ok(
      Number.isFinite(a.x) && Number.isFinite(a.y),
      `Non-finite coordinates on ${a.id}`
    );
    const aLeft = a.x - LINEAGE_NODE_WIDTH / 2;
    const aRight = a.x + LINEAGE_NODE_WIDTH / 2;
    const aTop = a.y - LINEAGE_NODE_HEIGHT / 2;
    const aBottom = a.y + LINEAGE_NODE_HEIGHT / 2;

    for (let j = i + 1; j < nodes.length; j++) {
      const b = nodes[j];
      const bLeft = b.x - LINEAGE_NODE_WIDTH / 2;
      const bRight = b.x + LINEAGE_NODE_WIDTH / 2;
      const bTop = b.y - LINEAGE_NODE_HEIGHT / 2;
      const bBottom = b.y + LINEAGE_NODE_HEIGHT / 2;

      const overlapsX = aLeft < bRight && aRight > bLeft;
      const overlapsY = aTop < bBottom && aBottom > bTop;
      assert.equal(
        overlapsX && overlapsY,
        false,
        `Bounding boxes overlap between '${a.name}' (${a.x},${a.y}) and '${b.name}' (${b.x},${b.y})`
      );
    }
  }
}

describe('F22 Multi-Hop Synthetic Lineage DAG Layout & Demo Loader Guards', () => {
  it('lays out 6-node 5-edge multi-hop + version + dual-parent SYN-LINEAGE-DEMO topology with zero fake shortcuts and zero overlaps', () => {
    const nodes: LineageGraphNode[] = [
      {
        id: 'syn-dm-v1',
        name: 'SYN_DM_RAW_V1',
        type: 'RAW',
        version: 'v1.0',
        is_focused: false,
        row_count: 60,
        column_count: 12,
        hop_distance: 3,
      },
      {
        id: 'syn-dm-v2',
        name: 'SYN_DM_RAW_V2',
        type: 'RAW',
        version: 'v2.0',
        is_focused: false,
        row_count: 60,
        column_count: 12,
        hop_distance: 2,
      },
      {
        id: 'syn-lab-v1',
        name: 'SYN_LAB_RAW_V1',
        type: 'RAW',
        version: 'v1.0',
        is_focused: false,
        row_count: 60,
        column_count: 8,
        hop_distance: 4,
      },
      {
        id: 'syn-fas',
        name: 'SYN_FAS_DERIVED',
        type: 'DERIVED',
        version: 'v2.0-fas',
        is_focused: false,
        script_id: 'sc-fas',
        script_name: 'syn_build_fas.py',
        row_count: 54,
        column_count: 13,
        hop_distance: 1,
      },
      {
        id: 'syn-safety',
        name: 'SYN_SAFETY_DERIVED',
        type: 'DERIVED',
        version: 'v2.0-saf',
        is_focused: false,
        script_id: 'sc-saf',
        script_name: 'syn_build_safety.py',
        row_count: 56,
        column_count: 13,
        hop_distance: 3,
      },
      {
        id: 'syn-subgrp',
        name: 'SYN_SUBGRP_DERIVED',
        type: 'DERIVED',
        version: 'v2.0-subgrp',
        is_focused: true,
        script_id: 'sc-sub',
        script_name: 'syn_build_subgrp.py',
        row_count: 46,
        column_count: 14,
        hop_distance: 0,
      },
    ];

    const edges: LineageGraphEdge[] = [
      {
        id: 'e1',
        source_id: 'syn-dm-v1',
        target_id: 'syn-dm-v2',
        relationship: 'version_of',
        script_id: null,
        script_name: null,
      },
      {
        id: 'e2',
        source_id: 'syn-dm-v2',
        target_id: 'syn-fas',
        relationship: 'derived_from',
        script_id: 'sc-fas',
        script_name: 'syn_build_fas.py',
      },
      {
        id: 'e3',
        source_id: 'syn-dm-v2',
        target_id: 'syn-safety',
        relationship: 'derived_from',
        script_id: 'sc-saf',
        script_name: 'syn_build_safety.py',
      },
      {
        id: 'e4',
        source_id: 'syn-lab-v1',
        target_id: 'syn-safety',
        relationship: 'derived_from',
        script_id: 'sc-saf',
        script_name: 'syn_build_safety.py',
      },
      {
        id: 'e5',
        source_id: 'syn-fas',
        target_id: 'syn-subgrp',
        relationship: 'derived_from',
        script_id: 'sc-sub',
        script_name: 'syn_build_subgrp.py',
      },
    ];

    const result = computeLineageLayout({
      nodes,
      edges,
      focusDatasetId: 'syn-subgrp',
    });

    assert.equal(result.detectedCycle, false);
    assert.equal(result.usedLegacyFallback, false);
    assert.equal(result.nodes.length, 6);
    assert.equal(result.edges.length, 5);

    assertZeroBoundingBoxOverlap(result.nodes);

    const byId = new Map(result.nodes.map((n) => [n.id, n]));
    const dmV1 = byId.get('syn-dm-v1')!;
    const dmV2 = byId.get('syn-dm-v2')!;
    const labV1 = byId.get('syn-lab-v1')!;
    const fas = byId.get('syn-fas')!;
    const safety = byId.get('syn-safety')!;
    const subgrp = byId.get('syn-subgrp')!;

    // Version evolution stays in column 0 with V1 strictly above V2; derivations progress left -> right
    assert.equal(dmV1.column, 0);
    assert.equal(dmV2.column, 0);
    assert.equal(labV1.column, 0);
    assert.ok(dmV1.y < dmV2.y, 'Expected SYN_DM_RAW_V1 vertically above SYN_DM_RAW_V2');
    assert.equal(fas.column, 1);
    assert.equal(safety.column, 1);
    assert.equal(subgrp.column, 2);
    assert.equal(subgrp.isFocused, true);

    // Verify exact 5 directed edges and zero fabricated shortcut edges
    const edgePairs = new Set(result.edges.map((e) => `${e.sourceId}->${e.targetId}`));
    assert.deepEqual(
      edgePairs,
      new Set([
        'syn-dm-v1->syn-dm-v2',
        'syn-dm-v2->syn-fas',
        'syn-dm-v2->syn-safety',
        'syn-lab-v1->syn-safety',
        'syn-fas->syn-subgrp',
      ])
    );
    assert.equal(edgePairs.has('syn-dm-v1->syn-subgrp'), false);
    assert.equal(edgePairs.has('syn-dm-v2->syn-subgrp'), false);

    // Dual-parent incoming ports on SYN_SAFETY_DERIVED are vertically separated
    const safetyIncoming = result.edges.filter((e) => e.targetId === 'syn-safety');
    assert.equal(safetyIncoming.length, 2);
    assert.notEqual(safetyIncoming[0].toY, safetyIncoming[1].toY);
  });

  it('terminates safely on dirty self-loops and multi-hop cycles with deduplicated edges and zero overlaps', () => {
    const cyclicNodes: LineageGraphNode[] = [
      { id: 'syn-a', name: 'SYN_CYCLE_A', type: 'RAW', is_focused: true },
      { id: 'syn-b', name: 'SYN_CYCLE_B', type: 'DERIVED', is_focused: false },
      { id: 'syn-c', name: 'SYN_CYCLE_C', type: 'DERIVED', is_focused: false },
    ];
    const cyclicEdges: LineageGraphEdge[] = [
      // Self-loop + duplicate
      { id: 'self-1', source_id: 'syn-a', target_id: 'syn-a', relationship: 'version_of' },
      { id: 'self-dup', source_id: 'syn-a', target_id: 'syn-a', relationship: 'version_of' },
      // 2-hop cycle A <-> B
      {
        id: 'ab',
        source_id: 'syn-a',
        target_id: 'syn-b',
        relationship: 'derived_from',
        script_name: 'syn_ab.py',
      },
      { id: 'ba', source_id: 'syn-b', target_id: 'syn-a', relationship: 'derived_from' },
      // 3-hop cycle A -> B -> C -> A
      { id: 'bc', source_id: 'syn-b', target_id: 'syn-c', relationship: 'derived_from' },
      { id: 'ca', source_id: 'syn-c', target_id: 'syn-a', relationship: 'version_of' },
    ];

    const result = computeLineageLayout({
      nodes: cyclicNodes,
      edges: cyclicEdges,
      focusDatasetId: 'syn-a',
    });

    assert.equal(result.detectedCycle, true);
    assert.equal(result.nodes.length, 3);
    assert.equal(result.edges.length, 5);
    assertZeroBoundingBoxOverlap(result.nodes);
    assert.ok(result.edges.some((e) => e.orientation === 'self_loop'));
    assert.ok(result.edges.some((e) => e.isCycleBackEdge));
  });

  it('gracefully degrades legacy payloads lacking explicit nodes/edges into valid 1-hop layouts', () => {
    const legacyPayload: DatasetMetadata = {
      dataset: {
        id: 'syn-center',
        name: 'SYN_CENTER_V2',
        type: 'RAW',
      },
      ancestors: [
        {
          id: 'syn-v1',
          name: 'SYN_CENTER_V1',
          type: 'RAW',
          relationship: 'version_parent',
        },
      ],
      descendants: [
        {
          id: 'syn-fas',
          name: 'SYN_CENTER_FAS',
          type: 'DERIVED',
          relationship: 'derived',
        },
      ],
    };

    const result = computeLineageLayout({ lineageData: legacyPayload });
    assert.equal(result.usedLegacyFallback, true);
    assert.equal(result.nodes.length, 3);
    assert.equal(result.edges.length, 2);
    assertZeroBoundingBoxOverlap(result.nodes);
  });

  it('guards loadSyntheticLineageDemo against double-clicks, mid-flight project switch races, and 409/401 errors', async () => {
    const refs: LineageDemoLoadGuardRefs = { inFlight: false, seq: 0 };
    let seedCalls = 0;
    let activeProjectId: string | null = 'syn-old-proj';
    let focusedTarget: { datasetId: string; projectId: string } | null = null;
    let latestError: string | null = null;
    let loadingState = false;

    let resolveSeed!: (resp: SeedLineageDemoResponse) => void;

    const p1 = runLoadSyntheticLineageDemoFlow({
      refs,
      seedLineageDemo: () => {
        seedCalls += 1;
        return new Promise<SeedLineageDemoResponse>((resolve) => {
          resolveSeed = resolve;
        });
      },
      listProjects: async () =>
        [
          {
            id: 'syn-demo-proj',
            name: 'SYN-LINEAGE-DEMO',
            description: '[SYNTHETIC DEMO — ZERO REAL PATIENT DATA]',
            created_at: '2026-12-11T00:00:00Z',
            updated_at: '2026-12-11T00:00:00Z',
          },
        ] satisfies Project[],
      onProjectsLoaded: () => {},
      switchProject: async (pid) => {
        activeProjectId = pid;
      },
      isProjectStillActive: (pid) => activeProjectId === pid,
      focusDatasetLineage: async (datasetId, projectId) => {
        focusedTarget = { datasetId, projectId };
      },
      onLoading: (l) => {
        loadingState = l;
      },
      onError: (e) => {
        latestError = e;
      },
    });

    // Duplicate click while first request is in flight is dropped immediately
    const p2 = await runLoadSyntheticLineageDemoFlow({
      refs,
      seedLineageDemo: async () => {
        seedCalls += 1;
        throw new Error('Should not be called');
      },
      listProjects: async () => [],
      onProjectsLoaded: () => {},
      switchProject: async () => {},
      isProjectStillActive: () => true,
      focusDatasetLineage: async () => {},
      onLoading: () => {},
      onError: () => {},
    });
    assert.equal(p2, null);
    assert.equal(seedCalls, 1);
    assert.equal(loadingState, true);

    resolveSeed({
      status: 'seeded',
      project_id: 'syn-demo-proj',
      project_name: 'SYN-LINEAGE-DEMO',
      description: '[SYNTHETIC DEMO — ZERO REAL PATIENT DATA]',
      dataset_count: 6,
      edge_count: 5,
      focus_dataset_id: 'syn-subgrp-id',
      datasets: [],
    });

    const outcome = await p1;
    assert.equal(outcome?.project_id, 'syn-demo-proj');
    assert.deepEqual(focusedTarget, {
      datasetId: 'syn-subgrp-id',
      projectId: 'syn-demo-proj',
    });
    assert.equal(loadingState, false);
    assert.equal(latestError, null);
    assert.equal(refs.inFlight, false);

    // Mid-flight project switch invalidates stale completion focus navigation
    focusedTarget = null;
    let resolveRaceSwitch!: () => void;
    const racePromise = runLoadSyntheticLineageDemoFlow({
      refs,
      seedLineageDemo: async () => ({
        status: 'already_seeded',
        project_id: 'syn-demo-proj',
        project_name: 'SYN-LINEAGE-DEMO',
        description: '[SYNTHETIC DEMO — ZERO REAL PATIENT DATA]',
        dataset_count: 6,
        edge_count: 5,
        focus_dataset_id: 'syn-subgrp-id',
        datasets: [],
      }),
      listProjects: async () => [],
      onProjectsLoaded: () => {},
      switchProject: () =>
        new Promise<void>((resolve) => {
          resolveRaceSwitch = () => {
            // Simulate user immediately switching away to another project right after switch
            activeProjectId = 'syn-user-other-proj';
            resolve();
          };
        }),
      isProjectStillActive: (pid) => activeProjectId === pid,
      focusDatasetLineage: async (datasetId, projectId) => {
        focusedTarget = { datasetId, projectId };
      },
      onLoading: (l) => {
        loadingState = l;
      },
      onError: (e) => {
        latestError = e;
      },
    });
    await Promise.resolve();
    await Promise.resolve();
    resolveRaceSwitch();
    const raceOutcome = await racePromise;
    assert.equal(raceOutcome, null);
    assert.equal(focusedTarget, null);

    // HTTP 409 conflict surfaces error message cleanly and resets inFlight/loading
    const conflictOutcome = await runLoadSyntheticLineageDemoFlow({
      refs,
      seedLineageDemo: async () => {
        throw new Error('LINEAGE_DEMO_NAME_CONFLICT: A non-demo project already exists');
      },
      listProjects: async () => [],
      onProjectsLoaded: () => {},
      switchProject: async () => {},
      isProjectStillActive: () => true,
      focusDatasetLineage: async () => {},
      onLoading: (l) => {
        loadingState = l;
      },
      onError: (e) => {
        latestError = e;
      },
    });
    assert.equal(conflictOutcome, null);
    assert.equal(loadingState, false);
    assert.equal(refs.inFlight, false);
    assert.ok(String(latestError).includes('LINEAGE_DEMO_NAME_CONFLICT'));
  });

  it('aborts and discards delayed seedLineageDemo success and non-abort 409/500 errors when user switches from Project A to Project B or unmounts', async () => {
    // 1. Delayed SUCCESS after switching from Project A -> Project B must NEVER hijack Project B
    const coordinatorSuccess = new ProjectEpochCoordinator('syn-proj-a');
    const refsSuccess: LineageDemoLoadGuardRefs = { inFlight: false, seq: 0 };
    let activeProjectId: string | null = 'syn-proj-a';
    let loadingState = false;
    let errorOnActiveProject: string | null = null;
    let listProjectsCalls = 0;
    let switchProjectCalls = 0;
    let focusedTarget: { datasetId: string; projectId: string } | null = null;
    let capturedSeedSignal: AbortSignal | undefined;
    let resolveDelayedSeed!: (resp: SeedLineageDemoResponse) => void;

    const inFlightSuccessPromise = runLoadSyntheticLineageDemoFlow({
      refs: refsSuccess,
      coordinator: coordinatorSuccess,
      seedLineageDemo: (signal) => {
        capturedSeedSignal = signal;
        return new Promise<SeedLineageDemoResponse>((resolve) => {
          resolveDelayedSeed = resolve;
        });
      },
      listProjects: async () => {
        listProjectsCalls += 1;
        return [];
      },
      onProjectsLoaded: () => {},
      switchProject: async (pid) => {
        switchProjectCalls += 1;
        coordinatorSuccess.advanceEpoch(pid);
        activeProjectId = pid;
      },
      isProjectStillActive: (pid) => activeProjectId === pid,
      focusDatasetLineage: async (datasetId, projectId) => {
        focusedTarget = { datasetId, projectId };
      },
      onLoading: (l) => {
        loadingState = l;
      },
      onError: (e) => {
        errorOnActiveProject = e;
      },
    });

    assert.equal(loadingState, true);
    assert.equal(capturedSeedSignal?.aborted, false);

    // User switches from Project A -> Project B while seedLineageDemo is still in flight
    invalidateLineageDemoLoad(refsSuccess, {
      onLoading: (l) => {
        loadingState = l;
      },
      onError: (e) => {
        errorOnActiveProject = e;
      },
    });
    coordinatorSuccess.advanceEpoch('syn-proj-b');
    activeProjectId = 'syn-proj-b';

    // Signal aborted and loading immediately reset (button never stuck on Project B)
    assert.equal(capturedSeedSignal?.aborted, true);
    assert.equal(loadingState, false);
    assert.equal(refsSuccess.inFlight, false);

    // Now delayed seedLineageDemo resolves with SYN-LINEAGE-DEMO
    resolveDelayedSeed({
      status: 'seeded',
      project_id: 'syn-demo-proj',
      project_name: 'SYN-LINEAGE-DEMO',
      description: '[SYNTHETIC DEMO — ZERO REAL PATIENT DATA]',
      dataset_count: 6,
      edge_count: 5,
      focus_dataset_id: 'syn-subgrp-id',
      datasets: [],
    });

    const staleSuccessResult = await inFlightSuccessPromise;
    assert.equal(staleSuccessResult, null);
    assert.equal(activeProjectId, 'syn-proj-b');
    assert.equal(listProjectsCalls, 0);
    assert.equal(switchProjectCalls, 0);
    assert.equal(focusedTarget, null);
    assert.equal(errorOnActiveProject, null);
    assert.equal(loadingState, false);

    // 2. Delayed FAILURE (non-Abort HTTP 409 / 500) after switching Project A -> Project B must NEVER pollute Project B
    const coordinatorError = new ProjectEpochCoordinator('syn-proj-a');
    const refsError: LineageDemoLoadGuardRefs = { inFlight: false, seq: 0 };
    let projBError: string | null = null;
    let projBLoading = false;
    let currentProj: string | null = 'syn-proj-a';
    let capturedErrSignal: AbortSignal | undefined;
    let rejectDelayedSeed!: (err: Error) => void;

    const inFlightErrorPromise = runLoadSyntheticLineageDemoFlow({
      refs: refsError,
      coordinator: coordinatorError,
      seedLineageDemo: (signal) => {
        capturedErrSignal = signal;
        return new Promise<SeedLineageDemoResponse>((_resolve, reject) => {
          rejectDelayedSeed = reject;
        });
      },
      listProjects: async () => [],
      onProjectsLoaded: () => {},
      switchProject: async (pid) => {
        coordinatorError.advanceEpoch(pid);
        currentProj = pid;
      },
      isProjectStillActive: (pid) => currentProj === pid,
      focusDatasetLineage: async () => {},
      onLoading: (l) => {
        projBLoading = l;
      },
      onError: (e) => {
        projBError = e;
      },
    });

    assert.equal(projBLoading, true);

    // Simulate project switch purely via ProjectEpochCoordinator.advanceEpoch('syn-proj-b')
    coordinatorError.advanceEpoch('syn-proj-b');
    currentProj = 'syn-proj-b';

    assert.equal(capturedErrSignal?.aborted, true);
    assert.equal(projBLoading, false);

    // Reject delayed request with non-Abort HTTP 409 / 500 error
    rejectDelayedSeed(
      new Error('LINEAGE_DEMO_INTEGRITY_ERROR: HTTP 409 dirty edge detected')
    );

    const staleErrorResult = await inFlightErrorPromise;
    assert.equal(staleErrorResult, null);
    assert.equal(currentProj, 'syn-proj-b');
    assert.equal(projBError, null);
    assert.equal(projBLoading, false);
    assert.equal(refsError.inFlight, false);

    // 3. Unmount mid-flight suppresses late 500 error and avoids state updates after unmount
    let mounted = true;
    const refsUnmount: LineageDemoLoadGuardRefs = { inFlight: false, seq: 0 };
    let postUnmountErrorCalls = 0;
    let postUnmountLoadingCalls = 0;
    let rejectUnmountSeed!: (err: Error) => void;

    const unmountPromise = runLoadSyntheticLineageDemoFlow({
      refs: refsUnmount,
      isMounted: () => mounted,
      seedLineageDemo: () =>
        new Promise<SeedLineageDemoResponse>((_resolve, reject) => {
          rejectUnmountSeed = reject;
        }),
      listProjects: async () => [],
      onProjectsLoaded: () => {},
      switchProject: async () => {},
      isProjectStillActive: () => true,
      focusDatasetLineage: async () => {},
      onLoading: () => {
        if (!mounted) postUnmountLoadingCalls += 1;
      },
      onError: () => {
        if (!mounted) postUnmountErrorCalls += 1;
      },
    });

    mounted = false;
    invalidateLineageDemoLoad(refsUnmount);
    rejectUnmountSeed(new Error('HTTP 500 Internal Server Error'));

    assert.equal(await unmountPromise, null);
    assert.equal(postUnmountErrorCalls, 0);
    assert.equal(postUnmountLoadingCalls, 0);
  });

  it('identifies official SYN-LINEAGE-DEMO project strictly via server-verified is_verified_synthetic_lineage_demo', () => {
    assert.equal(isSyntheticLineageDemoProject(null), false);
    assert.equal(isSyntheticLineageDemoProject(undefined), false);

    // Ordinary user clinical projects return false
    assert.equal(
      isSyntheticLineageDemoProject({
        name: 'NSCLC-PHASE3-COHORT',
        description: 'Phase III oncology efficacy analysis',
      }),
      false
    );

    // User-spoofed project with exact `SYN-LINEAGE-DEMO` name AND `[SYNTHETIC DEMO — ZERO REAL PATIENT DATA]`
    // description MUST return false when `is_verified_synthetic_lineage_demo` is false, missing, or null
    assert.equal(
      isSyntheticLineageDemoProject({
        name: 'SYN-LINEAGE-DEMO',
        description:
          '[SYNTHETIC DEMO — ZERO REAL PATIENT DATA] Multi-Hop Clinical Dataset & Derivation Lineage Demo (SYN-*)',
        is_verified_synthetic_lineage_demo: false,
      }),
      false
    );
    assert.equal(
      isSyntheticLineageDemoProject({
        name: 'SYN-LINEAGE-DEMO',
        description: '[SYNTHETIC DEMO — ZERO REAL PATIENT DATA]',
      }),
      false
    );
    assert.equal(
      isSyntheticLineageDemoProject({
        name: 'SYN-LINEAGE-DEMO',
        description: '[SYNTHETIC DEMO — ZERO REAL PATIENT DATA]',
        is_verified_synthetic_lineage_demo: null,
      }),
      false
    );

    // Only server-verified official project (`is_verified_synthetic_lineage_demo === true`) returns true
    assert.equal(
      isSyntheticLineageDemoProject({
        name: 'SYN-LINEAGE-DEMO',
        description:
          '[SYNTHETIC DEMO — ZERO REAL PATIENT DATA] Multi-Hop Clinical Dataset & Derivation Lineage Demo (SYN-*)',
        is_verified_synthetic_lineage_demo: true,
      }),
      true
    );
  });
});
