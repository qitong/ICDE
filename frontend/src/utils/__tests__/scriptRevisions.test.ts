import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type {
  LineageGraphEdge,
  LineageManifestExportResult,
  ScriptRevisionSummary,
} from '../../types';
import {
  canApplyInspectedContract,
  classifyDownstreamAlignment,
  formatDiffStatsSummary,
  formatDownstreamAlignmentBadge,
  formatLockedScriptProvenance,
  formatRevisionChangeKindLabel,
  formatScriptRevisionBadge,
  formatShortSha256,
  formatSyntaxDiagnostic,
  ManifestExportRunner,
  resolveDatasetLockedScriptLabel,
  ScriptContractInspectionGuard,
  ScriptScopedRequestGuard,
  selectDefaultDiffPair,
  sortDownstreamImpactItems,
  sortRevisionsDesc,
  type ScriptContractDownstreamDataset,
} from '../scriptRevisions';
import { ProjectEpochCoordinator } from '../workspaceState';

const SHA_V1 = 'a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90';
const SHA_V2 = '8f3a1c2b9d0e1f2a3b4c5d6e7f8091a28f3a1c2b9d0e1f2a3b4c5d6e7f8091a2';

function makeRevision(
  revision_number: number,
  change_kind: 'initial' | 'edit' | 'rollback',
  code_sha256: string,
  source_revision_number: number | null = null
): ScriptRevisionSummary {
  return {
    id: `syn-rev-${revision_number}`,
    script_id: 'syn-script-01',
    project_id: 'syn-proj-01',
    revision_number,
    code_sha256,
    line_count: 8 + revision_number,
    byte_length: 180 + revision_number * 12,
    change_kind,
    source_revision_number,
    is_current: revision_number === 3,
    locked_datasets: [],
    created_at: `2026-12-14T10:0${revision_number}:00Z`,
  };
}

describe('PIS-F18 scriptRevisions pure helpers & epoch race guards', () => {
  it('sorts revisions descending without mutating input and selects default diff pair', () => {
    const r1 = makeRevision(1, 'initial', SHA_V1);
    const r2 = makeRevision(2, 'edit', SHA_V2);
    const r3 = makeRevision(3, 'rollback', SHA_V1, 1);
    const unsorted = [r1, r3, r2];

    const sorted = sortRevisionsDesc(unsorted);
    assert.deepEqual(
      sorted.map((r) => r.revision_number),
      [3, 2, 1]
    );
    assert.deepEqual(
      unsorted.map((r) => r.revision_number),
      [1, 3, 2]
    );

    assert.deepEqual(selectDefaultDiffPair(sorted), {
      fromRevision: 2,
      toRevision: 3,
    });
    assert.deepEqual(selectDefaultDiffPair([r1]), {
      fromRevision: 1,
      toRevision: 1,
    });
    assert.equal(selectDefaultDiffPair([]), null);
  });

  it('formats revision badges, change kind labels, diff stats, and locked script provenance', () => {
    assert.equal(formatShortSha256(SHA_V2), '8f3a1c2b');
    assert.equal(formatScriptRevisionBadge(2, SHA_V2), 'v2 · sha256:8f3a1c2b');
    assert.equal(formatScriptRevisionBadge(1, ''), 'v1');

    assert.equal(formatRevisionChangeKindLabel('initial', null), 'initial');
    assert.equal(formatRevisionChangeKindLabel('edit', null), 'edit');
    assert.equal(formatRevisionChangeKindLabel('rollback', 1), 'rollback from v1');

    assert.equal(
      formatDiffStatsSummary({ added_lines: 3, removed_lines: 2, unchanged_lines: 7 }),
      '+3 / -2 · 7 unchanged'
    );

    assert.equal(
      formatLockedScriptProvenance(1, SHA_V1),
      'Locked Script: v1 · sha256:a1b2c3d4'
    );

    const edges: LineageGraphEdge[] = [
      {
        id: 'e1',
        source_id: 'syn-raw-1',
        target_id: 'syn-fas-1',
        relationship: 'derived_from',
        script_id: 'syn-script-01',
        script_name: 'syn_derive_fas.py',
        script_revision_number: 1,
        script_code_sha256: SHA_V1,
      },
    ];
    assert.equal(
      resolveDatasetLockedScriptLabel('syn-fas-1', edges),
      'Locked Script: v1 · sha256:a1b2c3d4'
    );
    assert.equal(resolveDatasetLockedScriptLabel('syn-raw-1', edges), null);
  });

  it('invalidates & aborts stale list/diff/rollback requests on rapid script or project switch', () => {
    const coordinator = new ProjectEpochCoordinator('syn-proj-a');
    const guard = new ScriptScopedRequestGuard(coordinator, 'syn-proj-a', 'syn-script-1');

    const listTicket1 = guard.begin('list', 'syn-proj-a', 'syn-script-1');
    const diffTicket1 = guard.begin('diff', 'syn-proj-a', 'syn-script-1');
    assert.equal(listTicket1.isCurrent(), true);
    assert.equal(diffTicket1.isCurrent(), true);

    // Rapid switch to syn-script-2 inside same project -> aborts script-1 tickets
    guard.setScope('syn-proj-a', 'syn-script-2');
    assert.equal(listTicket1.isCurrent(), false);
    assert.equal(listTicket1.signal.aborted, true);
    assert.equal(diffTicket1.isCurrent(), false);
    assert.equal(diffTicket1.signal.aborted, true);

    const rollbackTicket2 = guard.begin('rollback', 'syn-proj-a', 'syn-script-2');
    assert.equal(rollbackTicket2.isCurrent(), true);

    // Project switch via ProjectEpochCoordinator -> aborts script-2 rollback ticket immediately
    coordinator.advanceEpoch('syn-proj-b');
    assert.equal(rollbackTicket2.isCurrent(), false);
    assert.equal(rollbackTicket2.signal.aborted, true);
  });

  it('guards ManifestExportRunner against re-entrancy and drops stale downloads on project switch', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-proj-a');
    const runner = new ManifestExportRunner(coordinator);
    const downloaded: string[] = [];

    let resolveFirst!: (val: LineageManifestExportResult) => void;
    const slowFetch = () =>
      new Promise<LineageManifestExportResult>((resolve) => {
        resolveFirst = resolve;
      });

    const firstExportPromise = runner.runExport('syn-proj-a', slowFetch, (res) => {
      downloaded.push(res.filename);
    });

    // Re-entrant click while busy -> skipped_busy
    const duplicateClick = await runner.runExport('syn-proj-a', slowFetch, (res) => {
      downloaded.push(res.filename);
    });
    assert.equal(duplicateClick.status, 'skipped_busy');

    // Switch project mid-flight -> cancels & drops stale Project A export
    coordinator.advanceEpoch('syn-proj-b');
    runner.resetForProjectChange('syn-proj-b');
    resolveFirst({
      content: '{}',
      filename: 'icde-lineage-manifest-syn-proj-a.json',
      contentType: 'application/json',
    });

    const firstOutcome = await firstExportPromise;
    assert.equal(firstOutcome.status, 'aborted_or_stale');
    assert.equal(downloaded.length, 0);

    // Fresh export on Project B succeeds cleanly
    const secondOutcome = await runner.runExport(
      'syn-proj-b',
      async (pid) => ({
        content: '{"schema_version":"1.0"}',
        filename: `icde-lineage-manifest-${pid}.json`,
        contentType: 'application/json',
      }),
      (res) => {
        downloaded.push(res.filename);
      }
    );
    assert.equal(secondOutcome.status, 'exported');
    assert.deepEqual(downloaded, ['icde-lineage-manifest-syn-proj-b.json']);
  });
});

describe('PIS-C23 script contract inspection helpers & race guard', () => {
  it('classifies alignment, badges, syntax diagnostics, and apply eligibility', () => {
    assert.equal(
      classifyDownstreamAlignment({
        is_stale: true,
        locked_revision_number: 1,
        locked_code_sha256: SHA_V1,
        current_revision_number: 2,
        current_code_sha256: SHA_V2,
      }),
      'stale'
    );
    assert.equal(
      classifyDownstreamAlignment({
        is_stale: false,
        locked_revision_number: 2,
        locked_code_sha256: SHA_V2,
        current_revision_number: 2,
        current_code_sha256: SHA_V2,
      }),
      'aligned_latest'
    );
    assert.equal(
      formatDownstreamAlignmentBadge(
        { alignment_status: 'locked_older_revision', locked_revision_number: 1, is_stale: false },
        2
      ),
      '锁定旧修订 r1'
    );
    assert.equal(
      formatSyntaxDiagnostic({ message: 'invalid syntax', lineno: 1, offset: 12, text: 'def broken(:' }),
      '行 1, 列 12'
    );
    assert.equal(
      canApplyInspectedContract({
        is_current_revision: true,
        parse_status: 'ok',
        entry_function: 'derive_syn_fas',
        proposed_parameters_schema: { type: 'object', properties: {}, required: [] },
      }),
      true
    );
    assert.equal(
      canApplyInspectedContract({
        is_current_revision: false,
        parse_status: 'ok',
        entry_function: 'derive_syn_fas',
        proposed_parameters_schema: { type: 'object', properties: {}, required: [] },
      }),
      false
    );
    assert.equal(
      canApplyInspectedContract(
        {
          is_current_revision: true,
          parse_status: 'ok',
          entry_function: 'derive_syn_fas',
          proposed_parameters_schema: { type: 'object', properties: {}, required: [] },
          inspected_revision_number: 1,
          inspected_code_sha256: SHA_V1,
        },
        { current_revision_number: 2, code_sha256: SHA_V2 }
      ),
      false
    );
  });

  it('sorts downstream items stale first then locked then aligned', () => {
    const items: ScriptContractDownstreamDataset[] = [
      {
        dataset_id: 'b',
        dataset_name: 'SYN_FAS_FINAL',
        version: 'v1',
        version_name: 'v1',
        study_name: null,
        parent_dataset_id: null,
        source_dataset_id: null,
        locked_revision_number: 2,
        locked_code_sha256: SHA_V2,
        is_stale: false,
        stale_reason: null,
        alignment_status: 'aligned_latest',
      },
      {
        dataset_id: 'a',
        dataset_name: 'SYN_FAS_IA1',
        version: 'v1',
        version_name: 'v1',
        study_name: null,
        parent_dataset_id: null,
        source_dataset_id: null,
        locked_revision_number: 1,
        locked_code_sha256: SHA_V1,
        is_stale: false,
        stale_reason: null,
        alignment_status: 'locked_older_revision',
      },
      {
        dataset_id: 'c',
        dataset_name: 'SYN_FAS_STALE',
        version: 'v1',
        version_name: 'v1',
        study_name: null,
        parent_dataset_id: null,
        source_dataset_id: null,
        locked_revision_number: 1,
        locked_code_sha256: SHA_V1,
        is_stale: true,
        stale_reason: 'SYN',
        alignment_status: 'stale',
      },
    ];
    assert.deepEqual(
      sortDownstreamImpactItems(items).map((item) => item.dataset_name),
      ['SYN_FAS_STALE', 'SYN_FAS_IA1', 'SYN_FAS_FINAL']
    );
  });

  it('aborts in-flight inspection on script, revision, and project-to-null switches', () => {
    const guard = new ScriptContractInspectionGuard('syn-proj-a', 'syn-script-1', 2);
    const first = guard.begin('syn-proj-a', 'syn-script-1', 2);
    assert.equal(first.isCurrent(), true);

    const switchedScript = guard.begin('syn-proj-a', 'syn-script-2', 2);
    assert.equal(first.isCurrent(), false);
    assert.equal(first.signal.aborted, true);
    assert.equal(switchedScript.isCurrent(), true);

    const switchedRev = guard.begin('syn-proj-a', 'syn-script-2', 1);
    assert.equal(switchedScript.isCurrent(), false);
    assert.equal(switchedRev.isCurrent(), true);

    guard.setScope('syn-proj-b', 'syn-script-2', 1);
    assert.equal(switchedRev.isCurrent(), false);
    assert.equal(switchedRev.signal.aborted, true);

    const pendingB = guard.begin('syn-proj-b', 'syn-script-3', 1);
    guard.setScope(null, null, null);
    assert.equal(pendingB.isCurrent(), false);
    assert.equal(pendingB.signal.aborted, true);
    assert.equal(guard.shouldClearSnapshot(), true);
  });
});
