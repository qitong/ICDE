import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type {
  Dataset,
  LineageGraphEdge,
  LineageGraphNode,
  Script,
} from '../../types';
import {
  buildRelationshipUpdatePayload,
  filterCandidateProjectScripts,
  filterCandidateUpstreamDatasets,
  formatCyclePathDisplay,
  hasUpstreamRelationship,
  LineageRelationshipOpGuard,
  parseLineageRelationshipError,
  resolveUpstreamParents,
  resolveUpstreamScriptInfo,
} from '../lineageWritePath';
import { ProjectEpochCoordinator } from '../workspaceState';

function makeSynDataset(overrides: Partial<Dataset> & { id: string; name: string }): Dataset {
  return {
    id: overrides.id,
    name: overrides.name,
    description: overrides.description ?? null,
    type: overrides.type ?? 'RAW',
    file_count: overrides.file_count ?? 1,
    total_size: overrides.total_size ?? 1024,
    row_count: overrides.row_count ?? 60,
    column_count: overrides.column_count ?? 8,
    parent_dataset_id: overrides.parent_dataset_id ?? null,
    crf_version: overrides.crf_version ?? null,
    source_dataset_id: overrides.source_dataset_id ?? null,
    script_id: overrides.script_id ?? null,
    patient_id_column: overrides.patient_id_column ?? 'SUBJID',
    is_stale: overrides.is_stale ?? false,
    stale_reason: overrides.stale_reason ?? null,
    is_manual: overrides.is_manual ?? false,
    project_id: overrides.project_id === undefined ? 'syn-proj-a' : overrides.project_id,
    study_name: overrides.study_name ?? 'SYN-F22W',
    version_name: overrides.version_name ?? null,
    created_at: overrides.created_at ?? '2026-12-15T00:00:00Z',
    updated_at: overrides.updated_at ?? '2026-12-15T00:00:00Z',
  };
}

function makeSynScript(overrides: Partial<Script> & { id: string; name: string }): Script {
  return {
    id: overrides.id,
    project_id: overrides.project_id === undefined ? 'syn-proj-a' : overrides.project_id,
    name: overrides.name,
    display_name: overrides.display_name ?? overrides.name,
    description: overrides.description ?? 'Synthetic transformation script',
    code: overrides.code ?? 'def transform(df): return df',
    keywords: ['SYN'],
    language: overrides.language ?? 'python',
    input_requirements: null,
    output_description: null,
    parameters_schema: null,
    returns_schema: null,
    functions: null,
    use_cases: null,
    example_calls: null,
    created_by: 'user',
    created_from_prompt: null,
    usage_count: 1,
    last_used_at: null,
    version: 1,
    current_revision_number: 1,
    code_sha256: 'a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90',
    parent_script_id: null,
    created_at: '2026-12-15T00:00:00Z',
    updated_at: '2026-12-15T00:00:00Z',
  };
}

describe('lineageWritePath pure helpers & cycle formatter', () => {
  it('formats self-loop and 3-hop LINEAGE_CYCLE_DETECTED 422 payloads into readable arrow paths', () => {
    const selfLoopErr = {
      status: 422,
      code: 'LINEAGE_CYCLE_DETECTED',
      message: 'LINEAGE_CYCLE_DETECTED: Detected lineage cycle: SYN_A -> SYN_A',
      details: {
        code: 'LINEAGE_CYCLE_DETECTED',
        cycle_path: [
          { dataset_id: 'syn-a', dataset_name: 'SYN_A' },
          { dataset_id: 'syn-a', dataset_name: 'SYN_A' },
        ],
        cycle_display: 'SYN_A -> SYN_A',
      },
    };
    const parsedSelf = parseLineageRelationshipError(selfLoopErr);
    assert.equal(parsedSelf.isCycleError, true);
    assert.equal(parsedSelf.code, 'LINEAGE_CYCLE_DETECTED');
    assert.equal(parsedSelf.cycleDisplay, 'SYN_A → SYN_A');
    assert.equal(parsedSelf.message, '检测到血缘环路：SYN_A → SYN_A');

    const threeHopErr = {
      status: 422,
      details: {
        detail: {
          code: 'LINEAGE_CYCLE_DETECTED',
          cycle_path: [
            { dataset_id: 'syn-a', dataset_name: 'SYN_A' },
            { dataset_id: 'syn-b', dataset_name: 'SYN_B' },
            { dataset_id: 'syn-c', dataset_name: 'SYN_C' },
            { dataset_id: 'syn-a', dataset_name: 'SYN_A' },
          ],
          cycle_display: 'SYN_A -> SYN_B -> SYN_C -> SYN_A',
        },
      },
    };
    const parsedThreeHop = parseLineageRelationshipError(threeHopErr);
    assert.equal(parsedThreeHop.isCycleError, true);
    assert.equal(parsedThreeHop.code, 'LINEAGE_CYCLE_DETECTED');
    assert.equal(parsedThreeHop.cycleDisplay, 'SYN_A → SYN_B → SYN_C → SYN_A');
    assert.equal(
      parsedThreeHop.message,
      '检测到血缘环路：SYN_A → SYN_B → SYN_C → SYN_A'
    );
    assert.equal(parsedThreeHop.cyclePath.length, 4);
    assert.equal(formatCyclePathDisplay([], 'SYN_X -> SYN_Y -> SYN_X'), 'SYN_X → SYN_Y → SYN_X');
  });

  it('filters candidate upstream datasets and scripts strictly to active project excluding self', () => {
    const dsSelf = makeSynDataset({ id: 'ds-self', name: 'SYNTH_FAS', project_id: 'syn-proj-a' });
    const dsRaw = makeSynDataset({ id: 'ds-raw', name: 'SYNTH_RAW_V2', project_id: 'syn-proj-a' });
    const dsOtherProj = makeSynDataset({
      id: 'ds-foreign',
      name: 'SYNTH_FOREIGN',
      project_id: 'syn-proj-b',
    });
    const dsUnassigned = makeSynDataset({
      id: 'ds-null',
      name: 'SYNTH_NULL',
      project_id: null,
    });

    const candidates = filterCandidateUpstreamDatasets(
      [dsSelf, dsRaw, dsOtherProj, dsUnassigned],
      'ds-self',
      'syn-proj-a'
    );
    assert.deepEqual(
      candidates.map((d) => d.id),
      ['ds-raw']
    );

    const scA = makeSynScript({ id: 'sc-a', name: 'syn_fas', project_id: 'syn-proj-a' });
    const scB = makeSynScript({ id: 'sc-b', name: 'syn_other', project_id: 'syn-proj-b' });
    assert.deepEqual(
      filterCandidateProjectScripts([scA, scB], 'syn-proj-a').map((s) => s.id),
      ['sc-a']
    );

    assert.deepEqual(
      buildRelationshipUpdatePayload({
        projectId: 'syn-proj-a',
        relationshipType: 'none',
      }),
      { project_id: 'syn-proj-a', relationship_type: 'none' }
    );
    assert.deepEqual(
      buildRelationshipUpdatePayload({
        projectId: 'syn-proj-a',
        relationshipType: 'derived',
        sourceDatasetId: 'ds-raw',
        scriptId: 'sc-a',
      }),
      {
        project_id: 'syn-proj-a',
        relationship_type: 'derived',
        source_dataset_id: 'ds-raw',
        script_id: 'sc-a',
        is_manual: false,
      }
    );
  });

  it('resolves readable multi-parent upstream datasets and script jump/deleted states without 8-char UUID fallback', () => {
    const safety = makeSynDataset({
      id: 'uuid-safety-11112222',
      name: 'SYN_SAFETY_DERIVED',
      type: 'DERIVED',
      source_dataset_id: 'uuid-dm-v2-33334444',
      script_id: 'uuid-sc-safety-55556666',
    });
    const edges: LineageGraphEdge[] = [
      {
        id: 'e1',
        source_id: 'uuid-dm-v2-33334444',
        target_id: safety.id,
        parent_name: 'SYN_DM_RAW_V2',
        child_name: 'SYN_SAFETY_DERIVED',
        relationship: 'derived_from',
        script_id: 'uuid-sc-safety-55556666',
        script_name: 'syn_build_safety.py',
        script_display_name: 'Build Dual-Parent Synthetic Safety Set',
      },
      {
        id: 'e2',
        source_id: 'uuid-lab-v1-77778888',
        target_id: safety.id,
        parent_name: 'SYN_LAB_RAW_V1',
        child_name: 'SYN_SAFETY_DERIVED',
        relationship: 'derived_from',
        script_id: 'uuid-sc-safety-55556666',
        script_name: 'syn_build_safety.py',
      },
    ];
    const nodes: LineageGraphNode[] = [
      { id: 'uuid-dm-v2-33334444', name: 'SYN_DM_RAW_V2', type: 'RAW', is_focused: false },
      { id: 'uuid-lab-v1-77778888', name: 'SYN_LAB_RAW_V1', type: 'RAW', is_focused: false },
      { id: safety.id, name: 'SYN_SAFETY_DERIVED', type: 'DERIVED', is_focused: true },
    ];

    assert.equal(hasUpstreamRelationship(safety, edges), true);
    const parents = resolveUpstreamParents({
      dataset: safety,
      datasets: [],
      lineageNodes: nodes,
      lineageEdges: edges,
    });
    assert.deepEqual(parents, [
      {
        datasetId: 'uuid-dm-v2-33334444',
        datasetName: 'SYN_DM_RAW_V2',
        relationship: 'DERIVED_FROM',
        canJump: true,
      },
      {
        datasetId: 'uuid-lab-v1-77778888',
        datasetName: 'SYN_LAB_RAW_V1',
        relationship: 'DERIVED_FROM',
        canJump: true,
      },
    ]);

    const activeScript = resolveUpstreamScriptInfo({
      dataset: safety,
      scripts: [],
      lineageNodes: nodes,
      lineageEdges: edges,
    });
    assert.equal(activeScript?.canJump, true);
    assert.equal(activeScript?.isDeleted, false);
    assert.equal(activeScript?.displayName, 'Build Dual-Parent Synthetic Safety Set');
    assert.equal(activeScript?.filename, 'syn_build_safety.py');

    const deletedScript = resolveUpstreamScriptInfo({
      dataset: safety,
      scripts: [],
      lineageNodes: nodes,
      lineageEdges: edges,
      deletedScriptIds: new Set(['uuid-sc-safety-55556666']),
      hasLockedProvenance: true,
    });
    assert.equal(deletedScript?.canJump, false);
    assert.equal(deletedScript?.isDeleted, true);
  });
});

describe('LineageRelationshipOpGuard (projectId, datasetId, ticket) race & finally spinner protection', () => {
  it('drops late success, late 422 error, and late finally from Dataset A after switching to Dataset B', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-proj-a');
    const guard = new LineageRelationshipOpGuard('testRelGuard');

    let activeScope = { projectId: 'syn-proj-a', datasetId: 'ds-a' };
    let loadingTicket = null as { scopeKey: string; ticket: number } | null;
    const banners: Array<{ scopeKey: string; kind: 'ok' | 'err'; text: string }> = [];

    let rejectReqA!: (err: unknown) => void;
    let resolveReqB!: (val: string) => void;

    const runA = guard.run({
      projectId: 'syn-proj-a',
      datasetId: 'ds-a',
      coordinator,
      getCurrentScope: () => activeScope,
      onStart: (h) => {
        loadingTicket = { scopeKey: h.scopeKey, ticket: h.ticket };
      },
      task: () =>
        new Promise<string>((_, reject) => {
          rejectReqA = reject;
        }),
      onSuccess: (val, h) => {
        banners.push({ scopeKey: h.scopeKey, kind: 'ok', text: val });
      },
      onError: (diag, h) => {
        banners.push({ scopeKey: h.scopeKey, kind: 'err', text: diag.message });
      },
      onSettled: (h) => {
        if (loadingTicket?.ticket === h.ticket) {
          loadingTicket = null;
        }
      },
    });

    // Switch to Dataset B while Dataset A request is still in-flight, and start Dataset B request
    activeScope = { projectId: 'syn-proj-a', datasetId: 'ds-b' };
    guard.setActiveScope('syn-proj-a', 'ds-b');

    const runB = guard.run({
      projectId: 'syn-proj-a',
      datasetId: 'ds-b',
      coordinator,
      getCurrentScope: () => activeScope,
      onStart: (h) => {
        loadingTicket = { scopeKey: h.scopeKey, ticket: h.ticket };
      },
      task: () =>
        new Promise<string>((resolve) => {
          resolveReqB = resolve;
        }),
      onSuccess: (val, h) => {
        banners.push({ scopeKey: h.scopeKey, kind: 'ok', text: val });
      },
      onError: (diag, h) => {
        banners.push({ scopeKey: h.scopeKey, kind: 'err', text: diag.message });
      },
      onSettled: (h) => {
        if (loadingTicket?.ticket === h.ticket) {
          loadingTicket = null;
        }
      },
    });

    const ticketB = loadingTicket?.ticket;
    assert.ok(ticketB && ticketB > 1);

    // Late 422 cycle rejection from Dataset A settles now -> MUST NOT pollute banners OR clear Dataset B spinner!
    rejectReqA({
      status: 422,
      code: 'LINEAGE_CYCLE_DETECTED',
      details: { cycle_display: 'SYN_A -> SYN_A' },
    });
    await runA;

    assert.equal(banners.length, 0);
    assert.deepEqual(loadingTicket, {
      scopeKey: 'syn-proj-a::ds-b',
      ticket: ticketB,
    });

    // Dataset B settles cleanly
    resolveReqB('UPDATED_DS_B');
    const resB = await runB;
    assert.equal(resB, 'UPDATED_DS_B');
    assert.deepEqual(banners, [
      { scopeKey: 'syn-proj-a::ds-b', kind: 'ok', text: 'UPDATED_DS_B' },
    ]);
    assert.equal(loadingTicket, null);
  });

  it('protects spinner across Dataset A (ticket 1) -> Dataset B -> Dataset A (ticket 2) and project epoch switch', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-proj-a');
    const guard = new LineageRelationshipOpGuard('testReentryGuard');

    let activeScope = { projectId: 'syn-proj-a', datasetId: 'ds-a' };
    const settledTickets: number[] = [];
    let resolveFirstA!: (val: string) => void;
    let resolveSecondA!: (val: string) => void;

    const firstA = guard.run({
      projectId: 'syn-proj-a',
      datasetId: 'ds-a',
      coordinator,
      getCurrentScope: () => activeScope,
      task: () =>
        new Promise<string>((resolve) => {
          resolveFirstA = resolve;
        }),
      onSettled: (h) => {
        settledTickets.push(h.ticket);
      },
    });

    // Hop to ds-b and back to ds-a with a fresh mutation (ticket 2)
    activeScope = { projectId: 'syn-proj-a', datasetId: 'ds-b' };
    guard.setActiveScope('syn-proj-a', 'ds-b');
    activeScope = { projectId: 'syn-proj-a', datasetId: 'ds-a' };
    guard.setActiveScope('syn-proj-a', 'ds-a');

    let secondHandleTicket = -1;
    const secondA = guard.run({
      projectId: 'syn-proj-a',
      datasetId: 'ds-a',
      coordinator,
      getCurrentScope: () => activeScope,
      onStart: (h) => {
        secondHandleTicket = h.ticket;
      },
      task: () =>
        new Promise<string>((resolve) => {
          resolveSecondA = resolve;
        }),
      onSettled: (h) => {
        settledTickets.push(h.ticket);
      },
    });

    // Late resolution of ticket 1 MUST NOT invoke onSettled while ticket 2 is in-flight!
    resolveFirstA('STALE_A_1');
    assert.equal(await firstA, null);
    assert.deepEqual(settledTickets, []);

    // Switch to Project B via ProjectEpochCoordinator -> aborts ticket 2 as well!
    activeScope = { projectId: 'syn-proj-b', datasetId: 'ds-x' };
    coordinator.advanceEpoch('syn-proj-b');
    resolveSecondA('LATE_AFTER_PROJECT_SWITCH');
    assert.equal(await secondA, null);
    assert.ok(secondHandleTicket > 1);
    assert.deepEqual(settledTickets, []);
  });
});
