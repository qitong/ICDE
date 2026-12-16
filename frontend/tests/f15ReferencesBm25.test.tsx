import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ChatInput } from '../src/components/chat/ChatInput';
import { MetadataView } from '../src/components/lineage/LineageView';
import { FileTree } from '../src/components/sidebar/FileTree';
import { ReferenceReaderView } from '../src/components/workspace/ReferenceReaderView';
import { AppProvider, useApp } from '../src/contexts/AppContext';
import { api, ApiError } from '../src/services/api';
import type {
  Dataset,
  DatasetMetadata,
  Project,
  ReferenceDocumentDetail,
  ReferenceDocumentSummary,
  ReferenceSearchResponse,
  Script,
} from '../src/types';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const SYN_PROJECT_ID = 'syn-proj-f15';

const SYN_SAP_SUMMARY: ReferenceDocumentSummary = {
  id: 'syn-ref-sap-1',
  project_id: SYN_PROJECT_ID,
  filename: 'SYNTH_SAP_v1.md',
  title: 'SYNTH-ONCO-15 Statistical Analysis Plan v1',
  file_type: 'md',
  file_size: 3200,
  sha256: 'a'.repeat(64),
  page_count: 5,
  section_count: 3,
  char_count: 1450,
  has_text_layer: true,
  parse_status: 'parsed',
  parse_warning: null,
  created_at: '2026-12-15T01:00:00Z',
  updated_at: '2026-12-15T01:00:00Z',
};

const SYN_SAP_DETAIL: ReferenceDocumentDetail = {
  ...SYN_SAP_SUMMARY,
  toc: [
    {
      section_id: 'sec-1',
      section_index: 0,
      heading_level: 1,
      section_number: '1',
      heading_title: 'Study Objectives',
      section_path: '1. Study Objectives',
      page_start: 1,
      page_end: 1,
      char_count: 220,
    },
    {
      section_id: 'sec-2',
      section_index: 1,
      heading_level: 2,
      section_number: '3.1',
      heading_title: '全分析集 Full Analysis Set (FAS)',
      section_path: '3. Analysis Populations > 3.1 全分析集 Full Analysis Set (FAS)',
      page_start: 2,
      page_end: 3,
      char_count: 480,
    },
    {
      section_id: 'sec-3',
      section_index: 2,
      heading_level: 2,
      section_number: '4.2',
      heading_title: 'Exclusion Criteria',
      section_path: '4. Eligibility > 4.2 Exclusion Criteria',
      page_start: 4,
      page_end: 5,
      char_count: 510,
    },
  ],
  sections: [
    {
      id: 'sec-1',
      reference_id: SYN_SAP_SUMMARY.id,
      project_id: SYN_PROJECT_ID,
      section_index: 0,
      heading_level: 1,
      section_number: '1',
      heading_title: 'Study Objectives',
      section_path: '1. Study Objectives',
      page_start: 1,
      page_end: 1,
      content: 'Evaluate synthetic progression-free survival in SYNTH-ONCO-15.',
      char_count: 62,
    },
    {
      id: 'sec-2',
      reference_id: SYN_SAP_SUMMARY.id,
      project_id: SYN_PROJECT_ID,
      section_index: 1,
      heading_level: 2,
      section_number: '3.1',
      heading_title: '全分析集 Full Analysis Set (FAS)',
      section_path: '3. Analysis Populations > 3.1 全分析集 Full Analysis Set (FAS)',
      page_start: 2,
      page_end: 3,
      content:
        '全分析集 (FAS) comprises all randomized SYNTH-* subjects who received at least one dose of study intervention.',
      char_count: 106,
    },
    {
      id: 'sec-3',
      reference_id: SYN_SAP_SUMMARY.id,
      project_id: SYN_PROJECT_ID,
      section_index: 2,
      heading_level: 2,
      section_number: '4.2',
      heading_title: 'Exclusion Criteria',
      section_path: '4. Eligibility > 4.2 Exclusion Criteria',
      page_start: 4,
      page_end: 5,
      content:
        'Subjects with baseline QTcF > 470 ms or uncontrolled synthetic lab abnormality are excluded.',
      char_count: 92,
    },
  ],
};

const SYN_SCANNED_SUMMARY: ReferenceDocumentSummary = {
  id: 'syn-ref-scan-1',
  project_id: SYN_PROJECT_ID,
  filename: 'SYNTH_SCANNED_PROTOCOL.pdf',
  title: 'SYNTH_SCANNED_PROTOCOL',
  file_type: 'pdf',
  file_size: 1840,
  sha256: 'b'.repeat(64),
  page_count: 2,
  section_count: 0,
  char_count: 0,
  has_text_layer: false,
  parse_status: 'no_text_layer',
  parse_warning:
    'No embedded text layer detected in this PDF (likely a scanned or image-only document). External/cloud OCR is disabled by ICDE local data governance.',
  created_at: '2026-12-15T01:05:00Z',
  updated_at: '2026-12-15T01:05:00Z',
};

const SYN_SCANNED_DETAIL: ReferenceDocumentDetail = {
  ...SYN_SCANNED_SUMMARY,
  toc: [],
  sections: [],
};

function F15HarnessInitializer({
  references,
  selectedReferenceId,
  children,
}: {
  references: ReferenceDocumentSummary[];
  selectedReferenceId: string | null;
  children: React.ReactNode;
}) {
  const { dispatch, projectEpochCoordinator } = useApp();
  React.useEffect(() => {
    projectEpochCoordinator.syncProjectId(SYN_PROJECT_ID);
    dispatch({ type: 'SET_CURRENT_PROJECT', payload: SYN_PROJECT_ID });
    dispatch({ type: 'SET_REFERENCES', payload: references });
    dispatch({ type: 'SET_SELECTED_REFERENCE', payload: selectedReferenceId });
    dispatch({ type: 'SET_ACTIVE_TAB', payload: 'reference' });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return <>{children}</>;
}

async function flushUi(ms = 10): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

function setNativeInputValue(
  el: HTMLInputElement | HTMLTextAreaElement,
  value: string
): void {
  const proto =
    el instanceof HTMLTextAreaElement
      ? window.HTMLTextAreaElement.prototype
      : window.HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
  setter?.call(el, value);
}

describe('PIS-F15 ReferenceReaderView, FileTree references/ & ChatInput @references/', () => {
  let container: HTMLDivElement;
  let root: Root;
  let activeMockReferences: ReferenceDocumentSummary[] = [SYN_SAP_SUMMARY];
  const scrollIntoViewMock = vi.fn();

  beforeEach(() => {
    activeMockReferences = [SYN_SAP_SUMMARY];
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    scrollIntoViewMock.mockReset();
    Element.prototype.scrollIntoView = scrollIntoViewMock;

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;

      if (url.endsWith('/api/projects')) {
        return new Response(
          JSON.stringify([
            {
              id: SYN_PROJECT_ID,
              name: 'SYN-PROJ-F15',
              description: 'Synthetic Reference BM25 Test Project',
              created_at: '2026-12-15T00:00:00Z',
              updated_at: '2026-12-15T00:00:00Z',
            },
          ]),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      if (url.includes('/api/projects/unassigned')) {
        return new Response(
          JSON.stringify({
            dataset_count: 0,
            script_count: 0,
            datasets: [],
            scripts: [],
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      if (url.includes('/api/projects/') && url.endsWith('/tree')) {
        return new Response(
          JSON.stringify({
            project_id: SYN_PROJECT_ID,
            project_name: 'SYN-PROJ-F15',
            studies: [],
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      if (
        url.includes('/api/references?') &&
        !url.includes('/api/references/search')
      ) {
        return new Response(JSON.stringify(activeMockReferences), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }

      if (url.includes(`/api/references/${SYN_SAP_SUMMARY.id}`)) {
        return new Response(JSON.stringify(SYN_SAP_DETAIL), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }

      if (url.includes(`/api/references/${SYN_SCANNED_SUMMARY.id}`)) {
        return new Response(JSON.stringify(SYN_SCANNED_DETAIL), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }

      if (url.includes('/api/references/search') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body || '{}')) as { query?: string };
        const searchPayload: ReferenceSearchResponse = {
          project_id: SYN_PROJECT_ID,
          query: body.query || 'Exclusion Criteria',
          reference_id: SYN_SAP_SUMMARY.id,
          top_k: 5,
          max_total_chars: 4000,
          total_chars_returned: 92,
          hit_count: 1,
          hits: [
            {
              section_id: 'sec-3',
              reference_id: SYN_SAP_SUMMARY.id,
              filename: SYN_SAP_SUMMARY.filename,
              document_title: SYN_SAP_SUMMARY.title,
              section_index: 2,
              heading_level: 2,
              section_number: '4.2',
              heading_title: 'Exclusion Criteria',
              section_path: '4. Eligibility > 4.2 Exclusion Criteria',
              page_start: 4,
              page_end: 5,
              score: 4.82,
              excerpt:
                'Subjects with baseline QTcF > 470 ms or uncontrolled synthetic lab abnormality are excluded.',
              char_count: 92,
            },
          ],
          degraded_references: [],
          warning: null,
        };
        return new Response(JSON.stringify(searchPayload), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }

      if (url.includes('/api/chat/mentionables')) {
        return new Response(
          JSON.stringify({
            datasets: [],
            files: [],
            scripts: [],
            references: [
              {
                id: SYN_SAP_SUMMARY.id,
                name: SYN_SAP_SUMMARY.filename,
                title: SYN_SAP_SUMMARY.title,
                path: '@references/SYNTH_SAP_v1.md',
                file_type: 'md',
                page_count: 5,
                section_count: 3,
                has_text_layer: true,
                parse_status: 'parsed',
              },
            ],
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    vi.restoreAllMocks();
  });

  it('renders chapter TOC outline, jumps to clicked section, and executes inline BM25 clause search jump', async () => {
    await act(async () => {
      root.render(
        <AppProvider>
          <F15HarnessInitializer
            references={[SYN_SAP_SUMMARY]}
            selectedReferenceId={SYN_SAP_SUMMARY.id}
          >
            <ReferenceReaderView />
          </F15HarnessInitializer>
        </AppProvider>
      );
    });
    await flushUi();

    const tocOutline = container.querySelector('[data-testid="reference-toc-outline"]');
    expect(tocOutline).not.toBeNull();
    expect(tocOutline?.textContent).toContain('3.1 全分析集 Full Analysis Set (FAS)');
    expect(tocOutline?.textContent).toContain('4.2 Exclusion Criteria');

    // Click TOC item -> scrolls & focuses exact section
    const tocFasBtn = container.querySelector(
      '[data-testid="toc-item-sec-2"]'
    ) as HTMLButtonElement;
    expect(tocFasBtn).not.toBeNull();
    await act(async () => {
      tocFasBtn.click();
    });
    expect(scrollIntoViewMock).toHaveBeenCalled();

    // Run inline Okapi BM25 clause search and click hit to jump to sec-3
    const searchInput = container.querySelector(
      '[data-testid="reference-bm25-search-input"]'
    ) as HTMLInputElement;
    expect(searchInput).not.toBeNull();

    await act(async () => {
      setNativeInputValue(searchInput, 'Exclusion Criteria');
      searchInput.dispatchEvent(new Event('input', { bubbles: true }));
      searchInput.dispatchEvent(new Event('change', { bubbles: true }));
    });

    const searchBtn = container.querySelector(
      '[data-testid="reference-bm25-search-btn"]'
    ) as HTMLButtonElement;
    await act(async () => {
      searchBtn.click();
    });
    await flushUi();

    const resultsBox = container.querySelector('[data-testid="reference-bm25-results"]');
    expect(resultsBox).not.toBeNull();
    expect(resultsBox?.textContent).toContain('4. Eligibility > 4.2 Exclusion Criteria');
    expect(resultsBox?.textContent).toContain('pp.4-5');

    scrollIntoViewMock.mockClear();
    const hitBtn = container.querySelector(
      '[data-testid="bm25-hit-sec-3"]'
    ) as HTMLButtonElement;
    expect(hitBtn).not.toBeNull();
    await act(async () => {
      hitBtn.click();
    });
    expect(scrollIntoViewMock).toHaveBeenCalledTimes(1);
  });

  it('displays prominent non-crashing degradation banner for scanned PDF (has_text_layer=false) and badge in FileTree', async () => {
    activeMockReferences = [SYN_SCANNED_SUMMARY];
    await act(async () => {
      root.render(
        <AppProvider>
          <F15HarnessInitializer
            references={[SYN_SCANNED_SUMMARY]}
            selectedReferenceId={SYN_SCANNED_SUMMARY.id}
          >
            <div className="flex">
              <FileTree />
              <ReferenceReaderView />
            </div>
          </F15HarnessInitializer>
        </AppProvider>
      );
    });
    await flushUi();

    const banner = container.querySelector('[data-testid="reference-no-text-layer-banner"]');
    expect(banner).not.toBeNull();
    expect(banner?.textContent).toContain('No Embedded Text Layer Detected');
    expect(banner?.textContent).toContain('External/cloud OCR is disabled');

    const treeNoTextBadge = container.querySelector(
      `[data-testid="tree-reference-no-text-${SYN_SCANNED_SUMMARY.id}"]`
    );
    expect(treeNoTextBadge).not.toBeNull();
  });

  it('autocompletes and inserts @references/SYNTH_SAP_v1.md in ChatInput', async () => {
    await act(async () => {
      root.render(
        <AppProvider>
          <F15HarnessInitializer
            references={[SYN_SAP_SUMMARY]}
            selectedReferenceId={SYN_SAP_SUMMARY.id}
          >
            <ChatInput />
          </F15HarnessInitializer>
        </AppProvider>
      );
    });
    await flushUi();

    const textarea = container.querySelector('textarea') as HTMLTextAreaElement;
    expect(textarea).not.toBeNull();

    await act(async () => {
      setNativeInputValue(textarea, 'Explain FAS population in @ref');
      textarea.selectionStart = textarea.value.length;
      textarea.selectionEnd = textarea.value.length;
      textarea.dispatchEvent(new Event('change', { bubbles: true }));
      textarea.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await flushUi(200);

    expect(container.textContent).toContain('References');
    expect(container.textContent).toContain('@references/SYNTH_SAP_v1.md');

    const optionButtons = Array.from(container.querySelectorAll('button'));
    const refOption = optionButtons.find((btn) =>
      btn.textContent?.includes('@references/SYNTH_SAP_v1.md')
    );
    expect(refOption).toBeDefined();

    await act(async () => {
      refOption?.click();
    });
    await flushUi();

    expect(textarea.value).toBe('Explain FAS population in @references/SYNTH_SAP_v1.md ');
    expect(textarea.selectionStart).toBe(textarea.value.length);
    expect(textarea.selectionEnd).toBe(textarea.value.length);
    expect(container.textContent).toContain('SYNTH_SAP_v1.md');
  });

  it('places caret deterministically right after mid-draft @references/ autocomplete insertion (offset 36, not end 49)', async () => {
    const synDoubleDotSummary: ReferenceDocumentSummary = {
      ...SYN_SAP_SUMMARY,
      id: 'syn-ref-dd-2',
      filename: 'SYN_v1..2.md',
      title: 'SYN Amendment v1..2',
    };
    activeMockReferences = [SYN_SAP_SUMMARY, synDoubleDotSummary];

    await act(async () => {
      root.render(
        <AppProvider>
          <F15HarnessInitializer
            references={[SYN_SAP_SUMMARY, synDoubleDotSummary]}
            selectedReferenceId={SYN_SAP_SUMMARY.id}
          >
            <ChatInput />
          </F15HarnessInitializer>
        </AppProvider>
      );
    });
    await flushUi();

    const textarea = container.querySelector('textarea') as HTMLTextAreaElement;
    expect(textarea).not.toBeNull();

    // Draft "Explain @ref then continue" with caret immediately after "@ref" (index 12)
    await act(async () => {
      setNativeInputValue(textarea, 'Explain @ref then continue');
      textarea.setSelectionRange(12, 12);
      textarea.dispatchEvent(new Event('change', { bubbles: true }));
      textarea.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await flushUi(200);

    expect(container.textContent).toContain('@references/SYNTH_SAP_v1.md');
    expect(container.textContent).toContain('@references/SYN_v1..2.md');

    const optionButtons = Array.from(container.querySelectorAll('button'));
    const refOption = optionButtons.find((btn) =>
      btn.textContent?.includes('@references/SYNTH_SAP_v1.md')
    );
    expect(refOption).toBeDefined();

    await act(async () => {
      refOption?.click();
    });
    await flushUi();

    expect(textarea.value).toBe('Explain @references/SYNTH_SAP_v1.md then continue');
    expect(textarea.value.length).toBe(49);
    expect(textarea.selectionStart).toBe(36);
    expect(textarea.selectionEnd).toBe(36);
  });

  it('joint #22 x #15 project-switch race: discards stale Project A reference detail/BM25 search and #22 relationship/script-jump responses after switching to Project B', async () => {
    const projA: Project = {
      id: SYN_PROJECT_ID,
      name: 'SYN-JOINT-PROJ-A',
      description: 'Synthetic Project A',
      dataset_count: 2,
      script_count: 1,
      conversation_count: 0,
      created_at: '2026-12-15T00:00:00Z',
      updated_at: '2026-12-15T00:00:00Z',
    };
    const projB: Project = {
      id: 'syn-proj-f15-beta',
      name: 'SYN-JOINT-PROJ-B',
      description: 'Synthetic Project B',
      dataset_count: 1,
      script_count: 0,
      conversation_count: 0,
      created_at: '2026-12-15T00:00:00Z',
      updated_at: '2026-12-15T00:00:00Z',
    };

    const betaRefSummary: ReferenceDocumentSummary = {
      id: 'syn-ref-beta-1',
      project_id: projB.id,
      filename: 'SYNTH_BETA_PROTOCOL.md',
      title: 'SYNTH-BETA Protocol v1',
      file_type: 'md',
      file_size: 2048,
      sha256: 'c'.repeat(64),
      page_count: 2,
      section_count: 1,
      char_count: 320,
      has_text_layer: true,
      parse_status: 'parsed',
      parse_warning: null,
      created_at: '2026-12-15T02:00:00Z',
      updated_at: '2026-12-15T02:00:00Z',
    };
    const betaRefDetail: ReferenceDocumentDetail = {
      ...betaRefSummary,
      toc: [
        {
          section_id: 'beta-sec-1',
          section_index: 0,
          heading_level: 1,
          section_number: '1',
          heading_title: 'Beta Primary Endpoint',
          section_path: '1. Beta Primary Endpoint',
          page_start: 1,
          page_end: 1,
          char_count: 120,
        },
      ],
      sections: [
        {
          id: 'beta-sec-1',
          reference_id: betaRefSummary.id,
          project_id: projB.id,
          section_index: 0,
          heading_level: 1,
          section_number: '1',
          heading_title: 'Beta Primary Endpoint',
          section_path: '1. Beta Primary Endpoint',
          page_start: 1,
          page_end: 1,
          content: 'SYN-BETA-EXCLUSIVE-CLAUSE: Evaluate Week 12 synthetic biomarker response.',
          char_count: 73,
        },
      ],
    };

    const alphaRaw: Dataset = {
      id: 'syn-alpha-raw',
      name: 'SYN_ALPHA_RAW',
      description: null,
      type: 'RAW',
      file_count: 1,
      total_size: 1024,
      row_count: 20,
      column_count: 4,
      parent_dataset_id: null,
      crf_version: null,
      source_dataset_id: null,
      script_id: null,
      patient_id_column: 'SUBJID',
      is_stale: false,
      stale_reason: null,
      is_manual: false,
      project_id: projA.id,
      study_name: 'SYN-A',
      version_name: 'v1.0',
      created_at: '2026-12-15T01:00:00Z',
      updated_at: '2026-12-15T01:00:00Z',
    };
    const alphaDerived: Dataset = {
      ...alphaRaw,
      id: 'syn-alpha-derived',
      name: 'SYN_ALPHA_DERIVED',
      type: 'DERIVED',
      source_dataset_id: alphaRaw.id,
      script_id: 'syn-alpha-uncached-script',
    };
    const betaRaw: Dataset = {
      ...alphaRaw,
      id: 'syn-beta-raw',
      name: 'SYN_BETA_RAW',
      project_id: projB.id,
      study_name: 'SYN-B',
    };

    const alphaMeta: DatasetMetadata = {
      dataset: { id: alphaDerived.id, name: alphaDerived.name, type: 'DERIVED' },
      ancestors: [],
      descendants: [],
      nodes: [
        { id: alphaRaw.id, name: alphaRaw.name, type: 'RAW', is_focused: false },
        { id: alphaDerived.id, name: alphaDerived.name, type: 'DERIVED', is_focused: true },
      ],
      edges: [
        {
          id: 'e-alpha-raw-der',
          source_id: alphaRaw.id,
          target_id: alphaDerived.id,
          parent_name: alphaRaw.name,
          child_name: alphaDerived.name,
          relationship: 'derived_from',
          script_id: 'syn-alpha-uncached-script',
          script_name: 'syn_alpha_step.py',
          script_display_name: 'Alpha Uncached Script',
        },
      ],
    };
    const betaMeta: DatasetMetadata = {
      dataset: { id: betaRaw.id, name: betaRaw.name, type: 'RAW' },
      ancestors: [],
      descendants: [],
      nodes: [{ id: betaRaw.id, name: betaRaw.name, type: 'RAW', is_focused: true }],
      edges: [],
    };

    let resolveAlphaRefDetail!: (detail: ReferenceDocumentDetail) => void;
    let resolveAlphaSearch!: (res: ReferenceSearchResponse) => void;
    let rejectAlphaRelUpdate!: (err: unknown) => void;
    let resolveAlphaScript!: (sc: Script) => void;

    vi.spyOn(api, 'listProjects').mockRejectedValueOnce(new Error('skip auto-boot'));
    vi.spyOn(api, 'getReference').mockImplementation(async (refId: string) => {
      if (refId === SYN_SAP_SUMMARY.id) {
        return new Promise<ReferenceDocumentDetail>((resolve) => {
          resolveAlphaRefDetail = resolve;
        });
      }
      return betaRefDetail;
    });
    vi.spyOn(api, 'searchReferences').mockImplementationOnce(
      () =>
        new Promise<ReferenceSearchResponse>((resolve) => {
          resolveAlphaSearch = resolve;
        })
    );
    vi.spyOn(api, 'updateDatasetRelationship').mockImplementationOnce(
      () =>
        new Promise<Dataset>((_, reject) => {
          rejectAlphaRelUpdate = reject;
        })
    );
    vi.spyOn(api, 'getScript').mockImplementationOnce(
      () =>
        new Promise<Script>((resolve) => {
          resolveAlphaScript = resolve;
        })
    );

    function JointSwitchHarness() {
      const { dispatch, projectEpochCoordinator } = useApp();
      React.useEffect(() => {
        projectEpochCoordinator.syncProjectId(projA.id);
        dispatch({ type: 'SET_PROJECTS', payload: [projA, projB] });
        dispatch({ type: 'SET_CURRENT_PROJECT', payload: projA.id });
        dispatch({ type: 'SET_REFERENCES', payload: [SYN_SAP_SUMMARY] });
        dispatch({ type: 'SET_SELECTED_REFERENCE', payload: SYN_SAP_SUMMARY.id });
        dispatch({ type: 'SET_DATASETS', payload: [alphaRaw, alphaDerived] });
        dispatch({ type: 'SET_SCRIPTS', payload: [] });
        dispatch({ type: 'SET_SELECTED_DATASET', payload: alphaDerived.id });
        dispatch({ type: 'SET_METADATA_DATA', payload: alphaMeta });
      }, [dispatch, projectEpochCoordinator]);

      const handleSwitchToProjectB = () => {
        projectEpochCoordinator.advanceEpoch(projB.id);
        dispatch({ type: 'RESET_PROJECT_WORKSPACE', payload: projB.id });
        dispatch({ type: 'SET_REFERENCES', payload: [betaRefSummary] });
        dispatch({ type: 'SET_SELECTED_REFERENCE', payload: betaRefSummary.id });
        dispatch({ type: 'SET_DATASETS', payload: [betaRaw] });
        dispatch({ type: 'SET_SCRIPTS', payload: [] });
        dispatch({ type: 'SET_SELECTED_DATASET', payload: betaRaw.id });
        dispatch({ type: 'SET_METADATA_DATA', payload: betaMeta });
      };

      return (
        <div>
          <button
            type="button"
            data-testid="test-switch-to-proj-b"
            onClick={handleSwitchToProjectB}
          >
            Switch Project B
          </button>
          <ReferenceReaderView />
          <MetadataView />
        </div>
      );
    }

    await act(async () => {
      root.render(
        <AppProvider>
          <JointSwitchHarness />
        </AppProvider>
      );
    });
    await flushUi();

    // Trigger in-flight Project A BM25 search (#15) + Unbind & Script Jump (#22)
    const searchInput = container.querySelector(
      '[data-testid="reference-bm25-search-input"]'
    ) as HTMLInputElement;
    await act(async () => {
      setNativeInputValue(searchInput, 'Exclusion Criteria');
      searchInput.dispatchEvent(new Event('input', { bubbles: true }));
      searchInput.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await act(async () => {
      (container.querySelector('[data-testid="reference-bm25-search-btn"]') as HTMLButtonElement).click();
      (container.querySelector('[data-testid="unbind-relationship-btn"]') as HTMLButtonElement).click();
      (container.querySelector('[data-testid="jump-upstream-script-btn"]') as HTMLButtonElement).click();
    });

    // Switch workspace to Project B BEFORE Project A's promises resolve
    await act(async () => {
      (container.querySelector('[data-testid="test-switch-to-proj-b"]') as HTMLButtonElement).click();
    });
    await flushUi();

    // Now settle all delayed Project A promises (detail, BM25 search, 422 cycle error, script jump)
    await act(async () => {
      resolveAlphaRefDetail(SYN_SAP_DETAIL);
      resolveAlphaSearch({
        project_id: projA.id,
        query: 'Exclusion Criteria',
        reference_id: SYN_SAP_SUMMARY.id,
        top_k: 5,
        max_total_chars: 4000,
        total_chars_returned: 92,
        hit_count: 1,
        hits: [
          {
            section_id: 'sec-3',
            reference_id: SYN_SAP_SUMMARY.id,
            filename: SYN_SAP_SUMMARY.filename,
            document_title: SYN_SAP_SUMMARY.title,
            section_index: 2,
            heading_level: 2,
            section_number: '4.2',
            heading_title: 'Exclusion Criteria',
            section_path: '4. Eligibility > 4.2 Exclusion Criteria',
            page_start: 4,
            page_end: 5,
            score: 4.82,
            excerpt: 'STALE_PROJECT_A_BM25_EXCERPT',
            char_count: 92,
          },
        ],
        degraded_references: [],
        warning: null,
      });
      rejectAlphaRelUpdate(
        new ApiError(422, 'LINEAGE_CYCLE_DETECTED: SYN_ALPHA_RAW -> SYN_ALPHA_RAW', {
          code: 'LINEAGE_CYCLE_DETECTED',
          details: { cycle_display: 'SYN_ALPHA_RAW -> SYN_ALPHA_RAW' },
        })
      );
      resolveAlphaScript({
        id: 'syn-alpha-uncached-script',
        project_id: projA.id,
        name: 'syn_alpha_step',
        display_name: 'STALE_ALPHA_SCRIPT_VIEW',
        description: 'Stale script',
        code: 'def transform(df): return df',
        keywords: null,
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
      });
    });
    await flushUi();

    // Project B's ReferenceReaderView and MetadataView remain 100% intact with zero Project A contamination!
    expect(container.textContent).toContain('SYNTH_BETA_PROTOCOL.md');
    expect(container.textContent).toContain('SYN-BETA-EXCLUSIVE-CLAUSE');
    expect(container.textContent).not.toContain('SYNTH-ONCO-15 Statistical Analysis Plan v1');
    expect(container.textContent).not.toContain('STALE_PROJECT_A_BM25_EXCERPT');
    expect(container.querySelector('[data-testid="reference-bm25-results"]')).toBeNull();

    expect(container.textContent).toContain('SYN_BETA_RAW');
    expect(container.querySelector('[data-testid="relationship-error-banner"]')).toBeNull();
    expect(container.textContent).not.toContain('SYN_ALPHA_DERIVED');
    expect(container.textContent).not.toContain('STALE_ALPHA_SCRIPT_VIEW');
  });
});
