import assert from 'node:assert/strict';
import { performance } from 'node:perf_hooks';
import { describe, it } from 'node:test';

import type {
  Dataset,
  MentionableItem,
  ReferenceDocumentSummary,
  ReferenceDocumentDetail,
  Script,
} from '../../types';
import {
  type ActiveReferenceRequestSlot,
  buildReferenceMentionPath,
  buildSectionDomId,
  formatReferenceFormatBadge,
  formatReferenceHitCitation,
  formatReferencePageBadge,
  formatTocOutlineLabel,
  insertMentionPathIntoMessage,
  insertMentionPathWithCursor,
  isValidReferenceBasename,
  mergeProjectReferencesIntoMentionables,
  parseInlineReferenceMentions,
  ReferenceRequestGuard,
  ReferenceSearchGuard,
  ReferenceCompareGuard,
  compareReferenceDocuments,
  diffReferenceParagraphs,
  splitTextWithQueryHighlights,
  validateClientReferenceFilename,
} from '../referenceLibrary';

function synCompareDoc(id: string, filename: string, clauses: Array<[string, string]>): ReferenceDocumentDetail {
  const summary = makeSynReference({ id, filename });
  return {
    ...summary,
    toc: [],
    sections: clauses.map(([heading, content], index) => ({
      id: `${id}-${index}`, reference_id: id, project_id: summary.project_id,
      section_index: index, heading_level: 2, section_number: null,
      heading_title: heading, section_path: heading, page_start: null, page_end: null,
      content, char_count: content.length,
    })),
  };
}

describe('PIS-C24 SYN-REF-DIFF-01/02 pure clause comparison', () => {
  const before = synCompareDoc('syn-v1', 'SYN_SAP_v1.md', [
    ['1. Objectives', 'SYN objective remains.'],
    ['3.2 Endpoint Window', 'SYN common paragraph.\n\nSYN endpoint within 28 days.'],
    ['4.1 Exploratory', 'SYN exploratory analysis.'],
  ]);
  const after = synCompareDoc('syn-v2', 'SYN_SAP_v2.md', [
    ['1. Objectives', 'SYN objective remains.'],
    ['3.2  Endpoint Window', 'SYN common paragraph.\n\nSYN endpoint within 30 days.'],
    ['5. Sensitivity', 'SYN sensitivity analysis.'],
  ]);

  it('pairs normalized chapter paths, marks paragraph edits, and reverses additions/removals', () => {
    const forward = compareReferenceDocuments(before, after);
    assert.deepEqual(forward.counts, { added: 1, removed: 1, modified: 1, same: 1 });
    const edited = forward.clauses.find((clause) => clause.status === 'modified');
    assert.deepEqual(edited?.paragraphs, [
      { kind: 'same', text: 'SYN common paragraph.' },
      { kind: 'removed', text: 'SYN endpoint within 28 days.' },
      { kind: 'added', text: 'SYN endpoint within 30 days.' },
    ]);
    const reverse = compareReferenceDocuments(after, before);
    assert.deepEqual(reverse.counts, { added: 1, removed: 1, modified: 1, same: 1 });
    assert.equal(reverse.clauses.find((clause) => clause.title === '4.1 Exploratory')?.status, 'added');
    assert.equal(reverse.clauses.find((clause) => clause.title === '5. Sensitivity')?.status, 'removed');
    assert.equal(buildReferenceMentionPath(after.filename), '@references/SYN_SAP_v2.md');
    assert.equal(buildReferenceMentionPath('SYN_v1..2.md'), '@references/SYN_v1..2.md');
  });

  it('keeps repeated titles distinct, joins parser Part chunks, and emits minimal Myers edits', () => {
    const first = synCompareDoc('syn-a', 'SYN_PROTOCOL_v1.md', [
      ['SYN Safety', 'A'], ['SYN Safety', 'B'],
      ['SYN Long', 'one\n\ntwo'], ['SYN Long (Part 2/2)', 'three'],
    ]);
    const second = synCompareDoc('syn-b', 'SYN_PROTOCOL_v2.md', [
      ['SYN Safety', 'A'], ['SYN Safety', 'C'],
      ['SYN Long', 'one\n\ntwo'], ['SYN Long (Part 2/2)', 'three'],
    ]);
    const compared = compareReferenceDocuments(first, second);
    assert.deepEqual(compared.counts, { added: 0, removed: 0, modified: 1, same: 2 });
    assert.deepEqual(diffReferenceParagraphs(['A', 'B', 'C'], ['A', 'C', 'D']), [
      { kind: 'same', text: 'A' }, { kind: 'removed', text: 'B' },
      { kind: 'same', text: 'C' }, { kind: 'added', text: 'D' },
    ]);
  });

  it('rejects same document, foreign project, and scanned/no-text or parse-error documents', () => {
    assert.throws(() => compareReferenceDocuments(before, before), /different references/);
    assert.throws(() => compareReferenceDocuments(before, { ...after, project_id: 'syn-other' }), /same project/);
    assert.throws(() => compareReferenceDocuments(before, { ...after, has_text_layer: false, parse_status: 'no_text_layer' }), /无可用文本层/);
    assert.throws(() => compareReferenceDocuments(before, { ...after, parse_status: 'error' }), /无可用文本层/);
  });

  it('invalidates delayed responses across side changes, project switches, and close/reopen', () => {
    const guard = new ReferenceCompareGuard();
    const first = guard.begin('syn-project-a', 'syn-v1', 'syn-v2');
    const second = guard.begin('syn-project-a', 'syn-v1', 'syn-v3');
    assert.equal(first.signal.aborted, true);
    assert.equal(first.isCurrent('syn-project-a', 'syn-v1', 'syn-v2', true), false);
    assert.equal(second.isCurrent('syn-project-b', 'syn-v1', 'syn-v3', true), false);
    assert.equal(second.isCurrent('syn-project-a', 'syn-v1', 'syn-v3', false), false);
    guard.abort();
    const reopened = guard.begin('syn-project-a', 'syn-v1', 'syn-v2');
    assert.equal(first.isCurrent('syn-project-a', 'syn-v1', 'syn-v2', true), false);
    assert.equal(reopened.isCurrent('syn-project-a', 'syn-v1', 'syn-v2', true), true);
    assert.equal(first.settle(reopened.slot)?.ticket, reopened.slot.ticket);
    assert.equal(reopened.settle(reopened.slot), null);
  });
});
import { filterProjectAssetTree } from '../treeFilter';
import { LineageRelationshipOpGuard } from '../lineageWritePath';
import { ProjectEpochCoordinator } from '../workspaceState';

function makeSynReference(
  overrides: Partial<ReferenceDocumentSummary> & { id: string; filename: string }
): ReferenceDocumentSummary {
  return {
    id: overrides.id,
    project_id: overrides.project_id ?? 'syn-proj-alpha',
    filename: overrides.filename,
    title: overrides.title ?? overrides.filename,
    file_type: overrides.file_type ?? 'md',
    file_size: overrides.file_size ?? 4096,
    sha256:
      overrides.sha256 ??
      '1111111122222222333333334444444455555555666666667777777788888888',
    page_count: overrides.page_count ?? null,
    section_count: overrides.section_count ?? 4,
    char_count: overrides.char_count ?? 1820,
    has_text_layer: overrides.has_text_layer ?? true,
    parse_status: overrides.parse_status ?? 'parsed',
    parse_warning: overrides.parse_warning ?? null,
    created_at: overrides.created_at ?? '2026-12-15T01:00:00Z',
    updated_at: overrides.updated_at ?? '2026-12-15T01:00:00Z',
  };
}

function makeSynDataset(id: string, name: string): Dataset {
  return {
    id,
    name,
    description: 'SYN dataset',
    type: 'RAW',
    file_count: 1,
    total_size: 1024,
    row_count: 40,
    column_count: 6,
    files: [
      {
        id: `${id}-f1`,
        file_name: `${name}.csv`,
        original_name: `${name}.csv`,
        file_type: 'csv',
        file_size: 1024,
        row_count: 40,
        column_count: 6,
        parse_status: 'parsed',
        parse_error: null,
        created_at: '2026-12-15T00:00:00Z',
      },
    ],
    parent_dataset_id: null,
    crf_version: 'v1.0',
    source_dataset_id: null,
    script_id: null,
    patient_id_column: 'SUBJID',
    is_stale: false,
    stale_reason: null,
    is_manual: false,
    project_id: 'syn-proj-alpha',
    study_name: 'SYN-STUDY-15',
    version_name: 'v1.0',
    created_at: '2026-12-15T00:00:00Z',
    updated_at: '2026-12-15T00:00:00Z',
  };
}

function makeSynScript(id: string, name: string): Script {
  return {
    id,
    project_id: 'syn-proj-alpha',
    name,
    display_name: name,
    description: 'SYN script',
    code: 'def transform(df): return df',
    keywords: ['SYN'],
    language: 'python',
    input_requirements: null,
    output_description: null,
    parameters_schema: null,
    returns_schema: null,
    functions: null,
    use_cases: null,
    example_calls: null,
    created_by: 'user',
    created_from_prompt: null,
    usage_count: 0,
    last_used_at: null,
    version: 1,
    parent_script_id: null,
    created_at: '2026-12-15T00:00:00Z',
    updated_at: '2026-12-15T00:00:00Z',
  };
}

describe('referenceLibrary (PIS-F15): @references/ mentions, TOC navigation, ticket race guard & 1,000-node tree benchmark', () => {
  it('parses inline @references/<filename> mentions (including SYN_v1..2.md and trailing periods) and computes exact mid-draft caret offsets', () => {
    const parsed = parseInlineReferenceMentions(
      'Check @references/SYNTH_SAP_v1.md and (@references/SYNTH_PROTOCOL_5P.pdf), plus @references/SYNTH_SAP_v1.md!'
    );
    assert.deepEqual(parsed, ['SYNTH_SAP_v1.md', 'SYNTH_PROTOCOL_5P.pdf']);

    // Double-dot valid basenames (`SYN_v1..2.md`) and trailing sentence period (`@references/SYN_v1..2.md.`)
    const parsedDoubleDot = parseInlineReferenceMentions(
      'Check @references/SYN_v1..2.md. Also compare @references/SYNTH_SAP_v1.2.md and ignore @references/../../SYN_ESCAPE.md.'
    );
    assert.deepEqual(parsedDoubleDot, ['SYN_v1..2.md', 'SYNTH_SAP_v1.2.md']);
    assert.equal(isValidReferenceBasename('SYN_v1..2.md'), true);
    assert.equal(isValidReferenceBasename('../../SYN_ESCAPE.md'), false);
    assert.equal(isValidReferenceBasename('..\\SYN_ESCAPE.txt'), false);
    assert.equal(isValidReferenceBasename('..'), false);

    // End-of-draft insertion
    const msg = 'Summarize FAS definition in @ref';
    const atIndex = msg.lastIndexOf('@');
    const endInsert = insertMentionPathWithCursor(
      msg,
      atIndex,
      'ref',
      buildReferenceMentionPath('SYNTH_SAP_v1.md')
    );
    assert.equal(endInsert.text, 'Summarize FAS definition in @references/SYNTH_SAP_v1.md ');
    assert.equal(endInsert.cursorIndex, endInsert.text.length);
    assert.equal(
      insertMentionPathIntoMessage(
        msg,
        atIndex,
        'ref',
        buildReferenceMentionPath('SYNTH_SAP_v1.md')
      ),
      endInsert.text
    );

    // Mid-draft insertion (`"Explain @ref then continue"`, caret at 12 -> length 49, caret 36, no double space)
    const midDraft = 'Explain @ref then continue';
    const midInsert = insertMentionPathWithCursor(
      midDraft,
      8,
      'ref',
      buildReferenceMentionPath('SYNTH_SAP_v1.md')
    );
    assert.equal(midInsert.text, 'Explain @references/SYNTH_SAP_v1.md then continue');
    assert.equal(midInsert.text.length, 49);
    assert.equal(midInsert.cursorIndex, 36);
    assert.equal(midInsert.text.slice(0, midInsert.cursorIndex), 'Explain @references/SYNTH_SAP_v1.md ');
  });

  it('merges active-project references into @ mentionables without leaking cross-project references', () => {
    const baseItems: MentionableItem[] = [
      {
        type: 'dataset',
        id: 'syn-ds-1',
        name: 'SYNTH_ADSL',
        path: '@SYNTH_ADSL',
      },
    ];
    const refs: ReferenceDocumentSummary[] = [
      makeSynReference({
        id: 'ref-a1',
        project_id: 'syn-proj-alpha',
        filename: 'SYNTH_SAP_v1.md',
        title: 'Synthetic Oncology Statistical Analysis Plan v1',
      }),
      makeSynReference({
        id: 'ref-a2',
        project_id: 'syn-proj-alpha',
        filename: 'SYNTH_SCANNED.pdf',
        file_type: 'pdf',
        has_text_layer: false,
        parse_status: 'no_text_layer',
      }),
      makeSynReference({
        id: 'ref-b1',
        project_id: 'syn-proj-beta',
        filename: 'SYNTH_FOREIGN_SECRET.md',
      }),
    ];

    const mergedAll = mergeProjectReferencesIntoMentionables(
      baseItems,
      refs,
      'syn-proj-alpha',
      'references/'
    );
    assert.equal(mergedAll.length, 3);
    assert.ok(mergedAll.some((i) => i.path === '@references/SYNTH_SAP_v1.md'));
    assert.ok(mergedAll.some((i) => i.path === '@references/SYNTH_SCANNED.pdf'));
    assert.ok(!mergedAll.some((i) => i.path.includes('SYNTH_FOREIGN_SECRET')));

    const filteredSap = mergeProjectReferencesIntoMentionables(
      [],
      refs,
      'syn-proj-alpha',
      'SAP'
    );
    assert.equal(filteredSap.length, 1);
    assert.equal(filteredSap[0].id, 'ref-a1');
  });

  it('validates client reference extensions and formats TOC labels, page badges, citations, and query highlights', () => {
    assert.equal(validateClientReferenceFilename('SYNTH_SAP_v1.md').valid, true);
    assert.equal(validateClientReferenceFilename('SYNTH_SAP_v1.2.md').valid, true);
    assert.equal(validateClientReferenceFilename('SYN_v1..2.md').valid, true);
    assert.equal(validateClientReferenceFilename('SYNTH_PROTOCOL_5P.PDF').valid, true);
    assert.equal(validateClientReferenceFilename('SYNTH_AMENDMENT.docx').valid, true);
    assert.equal(validateClientReferenceFilename('SYNTH_NOTES.txt').valid, true);
    assert.equal(validateClientReferenceFilename('SYN_PROTOCOL_USDM_v1.json').valid, true);
    assert.equal(validateClientReferenceFilename('SYN_script.py.json').valid, false);
    assert.equal(validateClientReferenceFilename('payload.sh').valid, false);
    assert.equal(validateClientReferenceFilename('payload.exe').valid, false);
    assert.equal(validateClientReferenceFilename('SYN_script.py.md').valid, false);
    assert.equal(validateClientReferenceFilename('SYN_macro.docm.docx').valid, false);
    assert.equal(validateClientReferenceFilename('../../SYN_ESCAPE.md').valid, false);
    assert.equal(validateClientReferenceFilename('..\\SYN_ESCAPE.txt').valid, false);

    assert.equal(formatReferenceFormatBadge('docx'), 'DOCX');
    assert.equal(formatReferencePageBadge(3, 3), 'p.3');
    assert.equal(formatReferencePageBadge(3, 5), 'pp.3-5');
    assert.equal(formatReferencePageBadge(null, null), null);
    assert.equal(buildSectionDomId('sec-101'), 'reference-section-sec-101');

    assert.equal(
      formatTocOutlineLabel({
        section_number: '3.1',
        heading_title: 'Full Analysis Set (FAS)',
      }),
      '3.1 Full Analysis Set (FAS)'
    );
    assert.equal(
      formatReferenceHitCitation({
        filename: 'SYNTH_PROTOCOL_5P.pdf',
        section_path: '4. Eligibility > 4.2 Exclusion Criteria',
        page_start: 3,
        page_end: 3,
      }),
      '[Reference: SYNTH_PROTOCOL_5P.pdf | Section: 4. Eligibility > 4.2 Exclusion Criteria | Page: p.3]'
    );

    const segs = splitTextWithQueryHighlights(
      '全分析集 (FAS) includes all randomized subjects meeting eligibility criteria.',
      '全分析集 FAS'
    );
    const highlighted = segs.filter((s) => s.highlighted).map((s) => s.text);
    assert.deepEqual(highlighted, ['全分析集', 'FAS']);
  });

  it('prevents stale overwrite and stuck spinner across A -> B -> A and Project A -> Project B switches', () => {
    const guard = new ReferenceRequestGuard();
    let loadingSlot: ActiveReferenceRequestSlot | null = null;

    // 1) Start Ref A (ticket 1)
    const reqA1 = guard.begin('syn-proj-alpha', 'ref-A');
    loadingSlot = reqA1.slot;
    assert.equal(reqA1.isCurrent('syn-proj-alpha', 'ref-A'), true);

    // 2) Switch to Ref B (ticket 2) -> aborts ticket 1
    const reqB = guard.begin('syn-proj-alpha', 'ref-B');
    loadingSlot = reqB.slot;
    assert.equal(reqA1.signal.aborted, true);
    assert.equal(reqA1.isCurrent('syn-proj-alpha', 'ref-B'), false);

    // 3) Rapidly switch back to Ref A (ticket 3) -> aborts ticket 2; ticket 1 MUST still NOT be current!
    const reqA2 = guard.begin('syn-proj-alpha', 'ref-A');
    loadingSlot = reqA2.slot;
    assert.equal(reqB.signal.aborted, true);
    assert.equal(reqA1.isCurrent('syn-proj-alpha', 'ref-A'), false);
    assert.equal(reqA2.isCurrent('syn-proj-alpha', 'ref-A'), true);

    // Stale finally blocks from ticket 1 & ticket 2 MUST NOT clear ticket 3's loadingSlot
    loadingSlot = reqA1.settle(loadingSlot);
    assert.equal(loadingSlot?.ticket, reqA2.slot.ticket);
    loadingSlot = reqB.settle(loadingSlot);
    assert.equal(loadingSlot?.ticket, reqA2.slot.ticket);

    // If active project changes to Project B before ticket 3 settles, ticket 3 rejects stale write
    assert.equal(reqA2.isCurrent('syn-proj-beta', 'ref-A'), false);

    // Settling ticket 3 clears loadingSlot cleanly
    loadingSlot = reqA2.settle(loadingSlot);
    assert.equal(loadingSlot, null);

    // Search guard also isolates stale tickets
    const searchGuard = new ReferenceSearchGuard();
    const s1 = searchGuard.begin('syn-proj-alpha', 'ref-A', 'Exclusion');
    const s2 = searchGuard.begin('syn-proj-alpha', 'ref-A', 'FAS');
    assert.equal(s1.signal.aborted, true);
    assert.equal(s1.isCurrent('syn-proj-alpha', 'ref-A'), false);
    assert.equal(s2.isCurrent('syn-proj-alpha', 'ref-A'), true);
    assert.equal(s1.settle(s2.slot)?.ticket, s2.slot.ticket);
    assert.equal(s2.settle(s2.slot), null);
  });

  it('filters 1,000+ workspace nodes including references/ well under < 16ms', () => {
    const datasets: Dataset[] = [];
    const scripts: Script[] = [];
    const references: ReferenceDocumentSummary[] = [];

    // 300 datasets (each with 1 file = 600 nodes) + 200 scripts + 250 references = 1,050 nodes
    for (let i = 0; i < 300; i++) {
      datasets.push(makeSynDataset(`ds-${i}`, `SYN_DATASET_${i}`));
    }
    for (let i = 0; i < 200; i++) {
      scripts.push(makeSynScript(`sc-${i}`, `syn_script_${i}`));
    }
    for (let i = 0; i < 250; i++) {
      references.push(
        makeSynReference({
          id: `ref-${i}`,
          filename: i === 199 ? 'SYNTH_TARGET_SAP_AMENDMENT.docx' : `SYNTH_REF_DOC_${i}.md`,
          title: i === 199 ? 'Target Oncology SAP Amendment' : `Synthetic Protocol ${i}`,
          file_type: i === 199 ? 'docx' : 'md',
        })
      );
    }

    const baseExpanded = new Set<string>(['folder-datasets', 'folder-scripts']);

    // Warm-up JIT once, then measure deterministic single-pass filter time
    filterProjectAssetTree(datasets, scripts, 'TARGET_SAP', baseExpanded, references);

    const t0 = performance.now();
    const res = filterProjectAssetTree(
      datasets,
      scripts,
      'TARGET_SAP',
      baseExpanded,
      references
    );
    const elapsedMs = performance.now() - t0;

    assert.equal(res.isSearching, true);
    assert.equal(res.visibleReferences.length, 1);
    assert.equal(res.visibleReferences[0].filename, 'SYNTH_TARGET_SAP_AMENDMENT.docx');
    assert.equal(res.effectiveExpandedFolders.has('folder-references'), true);
    assert.ok(
      elapsedMs < 16,
      `Expected 1,050-node tree filter with references < 16ms, got ${elapsedMs.toFixed(2)}ms`
    );
  });

  it('joint #22 x #15 async race guard: discards stale Project A reference detail/search and #22 relationship/script-jump promises on ProjectEpochCoordinator switch to Project B', async () => {
    const coordinator = new ProjectEpochCoordinator('syn-proj-alpha');
    const refDetailGuard = new ReferenceRequestGuard();
    const refSearchGuard = new ReferenceSearchGuard();
    const relGuard = new LineageRelationshipOpGuard('lineageRelationshipWrite');
    const scriptJumpGuard = new LineageRelationshipOpGuard('lineageScriptJump');

    let activeProjectId = 'syn-proj-alpha';
    let activeReferenceId = 'ref-alpha-sap';
    let activeDatasetId = 'ds-alpha-derived';

    let committedRefTitle = 'SYNTH_ALPHA_INITIAL';
    let committedSearchExcerpt = 'ALPHA_INITIAL_EXCERPT';
    let committedLineageDatasetId = 'ds-alpha-derived';
    let committedLineageError: string | null = null;
    let committedOpenedScriptId: string | null = null;

    // Deferred promises for Project A in-flight operations
    let resolveAlphaRefDetail!: (title: string) => void;
    let resolveAlphaRefSearch!: (excerpt: string) => void;
    let rejectAlphaRelCycle!: (err: unknown) => void;
    let resolveAlphaScriptJump!: (scriptId: string) => void;

    const alphaRefDetailPromise = new Promise<string>((resolve) => {
      resolveAlphaRefDetail = resolve;
    });
    const alphaRefSearchPromise = new Promise<string>((resolve) => {
      resolveAlphaRefSearch = resolve;
    });

    // 1. Start Project A in-flight reference detail & BM25 search (#15)
    const alphaDetailReq = refDetailGuard.begin('syn-proj-alpha', 'ref-alpha-sap');
    const alphaSearchReq = refSearchGuard.begin('syn-proj-alpha', 'ref-alpha-sap', 'FAS');

    const alphaDetailFlow = (async () => {
      const title = await alphaRefDetailPromise;
      if (alphaDetailReq.isCurrent(activeProjectId, activeReferenceId)) {
        committedRefTitle = title;
      }
    })();

    const alphaSearchFlow = (async () => {
      const excerpt = await alphaRefSearchPromise;
      if (alphaSearchReq.isCurrent(activeProjectId, activeReferenceId)) {
        committedSearchExcerpt = excerpt;
      }
    })();

    // 2. Start Project A in-flight #22 PUT /relationship & upstream script jump bound to ProjectEpochCoordinator
    const alphaRelFlow = relGuard.run({
      projectId: 'syn-proj-alpha',
      datasetId: 'ds-alpha-derived',
      coordinator,
      getCurrentScope: () => ({ projectId: activeProjectId, datasetId: activeDatasetId }),
      task: () =>
        new Promise<Dataset>((_, reject) => {
          rejectAlphaRelCycle = reject;
        }),
      onSuccess: (ds) => {
        committedLineageDatasetId = ds.id;
      },
      onError: (diag) => {
        committedLineageError = diag.message;
      },
    });

    const alphaScriptJumpFlow = scriptJumpGuard.run({
      projectId: 'syn-proj-alpha',
      datasetId: 'ds-alpha-derived',
      coordinator,
      getCurrentScope: () => ({ projectId: activeProjectId, datasetId: activeDatasetId }),
      task: () =>
        new Promise<string>((resolve) => {
          resolveAlphaScriptJump = resolve;
        }),
      onSuccess: (scriptId) => {
        committedOpenedScriptId = scriptId;
      },
    });

    // 3. Switch active workspace to Project B BEFORE any Project A promise settles!
    activeProjectId = 'syn-proj-beta';
    activeReferenceId = 'ref-beta-protocol';
    activeDatasetId = 'ds-beta-raw';
    coordinator.advanceEpoch('syn-proj-beta');
    refDetailGuard.abort();
    refSearchGuard.abort();
    relGuard.setActiveScope('syn-proj-beta', 'ds-beta-raw');
    scriptJumpGuard.setActiveScope('syn-proj-beta', 'ds-beta-raw');

    // Commit Project B's fresh reference & lineage workspace state
    committedRefTitle = 'SYNTH_BETA_PROTOCOL_V1';
    committedSearchExcerpt = 'SYN_BETA_EXCLUSION_CLAUSE';
    committedLineageDatasetId = 'ds-beta-raw';
    committedLineageError = null;
    committedOpenedScriptId = null;

    assert.equal(alphaDetailReq.signal.aborted, true);
    assert.equal(alphaSearchReq.signal.aborted, true);

    // 4. Settle all delayed Project A promises (including a stale 422 LINEAGE_CYCLE_DETECTED)
    resolveAlphaRefDetail('STALE_ALPHA_SAP_TITLE');
    resolveAlphaRefSearch('STALE_ALPHA_FAS_EXCERPT');
    rejectAlphaRelCycle({
      status: 422,
      code: 'LINEAGE_CYCLE_DETECTED',
      details: {
        code: 'LINEAGE_CYCLE_DETECTED',
        cycle_display: 'SYN_ALPHA_A -> SYN_ALPHA_B -> SYN_ALPHA_A',
      },
    });
    resolveAlphaScriptJump('stale-alpha-script-id');

    const [relRes, jumpRes] = await Promise.all([
      alphaRelFlow,
      alphaScriptJumpFlow,
      alphaDetailFlow,
      alphaSearchFlow,
    ]);

    assert.equal(relRes, null);
    assert.equal(jumpRes, null);

    // 5. Project B's reference and lineage workspace state MUST remain 100% intact!
    assert.equal(committedRefTitle, 'SYNTH_BETA_PROTOCOL_V1');
    assert.equal(committedSearchExcerpt, 'SYN_BETA_EXCLUSION_CLAUSE');
    assert.equal(committedLineageDatasetId, 'ds-beta-raw');
    assert.equal(committedLineageError, null);
    assert.equal(committedOpenedScriptId, null);
  });
});
