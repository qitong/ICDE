import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type {
  ReferenceDocumentDetail,
  ReferenceDocumentSummary,
  UsdmProtocolDiffResponse,
  UsdmProtocolStructureResponse,
} from '../src/types';
import { api } from '../src/services/api';
import { ReferenceReaderView } from '../src/components/workspace/ReferenceReaderView';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const app = vi.hoisted(() => ({
  project: 'syn-project-c30',
  references: [] as ReferenceDocumentSummary[],
  selected: 'syn-usdm-v1' as string | null,
  viewReference: vi.fn(),
}));

vi.mock('../src/contexts/AppContext', () => ({
  useApp: () => ({
    state: {
      currentProjectId: app.project,
      references: app.references,
      selectedReferenceId: app.selected,
    },
    viewReference: app.viewReference,
  }),
}));

function makeRefDetail(
  id: string,
  filename: string,
  fileType: 'json' | 'md',
  clauses: Array<[string, string]> = [['1 Study Overview', 'SYN overview clause.']]
): ReferenceDocumentDetail {
  const sections = clauses.map(([heading, content], idx) => ({
    id: `${id}-sec-${idx}`,
    reference_id: id,
    project_id: 'syn-project-c30',
    section_index: idx,
    heading_level: 2,
    section_number: null,
    heading_title: heading,
    section_path: heading,
    page_start: null,
    page_end: null,
    content,
    char_count: content.length,
  }));
  return {
    id,
    project_id: 'syn-project-c30',
    filename,
    title: filename,
    file_type: fileType,
    file_size: 2048,
    sha256: 'b'.repeat(64),
    page_count: null,
    section_count: sections.length,
    char_count: sections.reduce((sum, s) => sum + s.char_count, 0),
    has_text_layer: true,
    parse_status: 'parsed',
    parse_warning: null,
    created_at: '2026-12-26T00:00:00Z',
    updated_at: '2026-12-26T00:00:00Z',
    toc: sections.map((s) => ({
      section_id: s.id,
      section_index: s.section_index,
      heading_level: s.heading_level,
      section_number: s.section_number,
      heading_title: s.heading_title,
      section_path: s.section_path,
      page_start: s.page_start,
      page_end: s.page_end,
      char_count: s.char_count,
    })),
    sections,
  };
}

const usdmV1Detail = makeRefDetail('syn-usdm-v1', 'SYN_PROTOCOL_USDM_v1.json', 'json');
const usdmV2Detail = makeRefDetail('syn-usdm-v2', 'SYN_PROTOCOL_USDM_v2.json', 'json');
const usdmMinimalDetail = makeRefDetail('syn-usdm-min', 'SYN_PROTOCOL_USDM_MINIMAL.json', 'json');
const mdV1Detail = makeRefDetail('syn-md-v1', 'SYN_SAP_v1.md', 'md', [
  ['1. Objectives', 'SYN text objective v1.'],
]);
const mdV2Detail = makeRefDetail('syn-md-v2', 'SYN_SAP_v2.md', 'md', [
  ['1. Objectives', 'SYN text objective v2.'],
]);

const usdmV1Structure: UsdmProtocolStructureResponse = {
  schema_version: 'icde.usdm.v1',
  reference_id: 'syn-usdm-v1',
  project_id: 'syn-project-c30',
  filename: 'SYN_PROTOCOL_USDM_v1.json',
  sha256: '1'.repeat(64),
  file_size: 4096,
  usdm_version: '4.0.0',
  study: {
    usdm_version: '4.0.0',
    study_id: 'syn-study-001',
    study_name: 'SYN-ONC-401',
    study_label: 'Synthetic Phase II Oncology Protocol (USDM v4.0)',
    study_description: 'Synthetic USDM v4.0 digital protocol fixture.',
    version_identifier: '1.0',
    study_design_count: 1,
  },
  arms: [
    {
      key: 'id:arm-exp',
      id: 'arm-exp',
      name: 'Experimental Arm',
      label: 'SYN-DRUG-A 100mg',
      description: 'Oral SYN-DRUG-A once daily.',
      arm_type: 'Investigational Arm (C174266)',
      data_origin_type: 'Collected (C188863)',
      design_name: 'SYN-Parallel-Design',
    },
    {
      key: 'id:arm-ctrl',
      id: 'arm-ctrl',
      name: 'Control Arm',
      label: 'SYN-PLACEBO',
      description: 'Matched placebo once daily.',
      arm_type: 'Placebo Comparator Arm (C49648)',
      data_origin_type: 'Collected (C188863)',
      design_name: 'SYN-Parallel-Design',
    },
  ],
  epochs: [
    {
      key: 'id:ep-scr',
      id: 'ep-scr',
      name: 'Screening',
      epoch_type: 'Screening (C48262)',
      sequence_order: 1,
    },
    {
      key: 'id:ep-trt',
      id: 'ep-trt',
      name: 'Treatment',
      epoch_type: 'Treatment (C101526)',
      sequence_order: 2,
    },
  ],
  encounters: [
    {
      key: 'id:enc-v2',
      id: 'enc-v2',
      name: 'V2 Week 4',
      epoch_name: 'Treatment',
      timing_value: 'Day 28',
      window_before: '-3d',
      window_after: '+3d',
      window_label: '-3d / +3d',
      activities: ['Central Hematology Lab'],
    },
  ],
  eligibility_criteria: [
    {
      key: 'id:ec-inc-1',
      id: 'ec-inc-1',
      identifier: 'INC-01',
      name: 'Adult Age',
      category: 'inclusion',
      category_label: 'Inclusion',
      text: 'Age >= 18 years at informed consent.',
    },
    {
      key: 'id:ec-exc-1',
      id: 'ec-exc-1',
      identifier: 'EXC-01',
      name: 'Prior Therapy',
      category: 'exclusion',
      category_label: 'Exclusion',
      text: 'Prior exposure to SYN-DRUG-A within 90 days.',
    },
  ],
  endpoints: [
    {
      key: 'id:ep-pfs',
      id: 'ep-pfs',
      name: 'Progression-Free Survival (PFS)',
      level: 'Primary',
      objective_name: 'Primary Efficacy Objective',
      description: 'Time from randomization to progression or death.',
    },
  ],
  estimands: [
    {
      key: 'id:est-pfs-1',
      id: 'est-pfs-1',
      name: 'Primary PFS Estimand',
      population_summary: 'All randomized FAS subjects',
      treatment: 'SYN-DRUG-A 100mg QD, SYN-PLACEBO QD',
      variable_of_interest: 'Progression-Free Survival (PFS)',
      summary_measure: 'Stratified Cox Hazard Ratio and 95% CI',
      intercurrent_events: [
        {
          id: 'ice-1',
          name: 'Treatment Discontinuation',
          strategy: 'Treatment Policy',
          text: 'Discontinuation for toxicity',
        },
      ],
    },
  ],
  missing_optional_sections: [],
  warnings: [],
  read_only_notice:
    'Read-only CDISC USDM v4.0 digital protocol view (0o444 immutable source). NOT compiled into F06 cohort rules.',
};

const usdmMinimalStructure: UsdmProtocolStructureResponse = {
  ...usdmV1Structure,
  reference_id: 'syn-usdm-min',
  filename: 'SYN_PROTOCOL_USDM_MINIMAL.json',
  estimands: [],
  missing_optional_sections: ['estimands'],
  warnings: [
    "Optional USDM v4.0 section 'estimands' is absent or empty; degraded to read-only empty state.",
  ],
};

const usdmDiffV1ToV2: UsdmProtocolDiffResponse = {
  schema_version: 'icde.usdm_diff.v1',
  project_id: 'syn-project-c30',
  base_reference_id: 'syn-usdm-v1',
  base_filename: 'SYN_PROTOCOL_USDM_v1.json',
  base_sha256: '1'.repeat(64),
  base_usdm_version: '4.0.0',
  target_reference_id: 'syn-usdm-v2',
  target_filename: 'SYN_PROTOCOL_USDM_v2.json',
  target_sha256: '2'.repeat(64),
  target_usdm_version: '4.0.0',
  counts: { added: 1, removed: 0, modified: 1, unchanged: 5 },
  sections: {
    arms: { section: 'arms', added: 0, removed: 0, modified: 0, unchanged: 2, total: 2, items: [] },
    epochs: { section: 'epochs', added: 0, removed: 0, modified: 0, unchanged: 1, total: 1, items: [] },
    encounters: {
      section: 'encounters',
      added: 0,
      removed: 0,
      modified: 1,
      unchanged: 0,
      total: 1,
      items: [
        {
          section: 'encounters',
          key: 'id:enc-v2',
          display_name: 'V2 Week 4',
          status: 'modified',
          base_item: { name: 'V2 Week 4', window_label: '-3d / +3d' },
          target_item: { name: 'V2 Week 4', window_label: '-5d / +5d' },
          field_changes: [
            {
              field: 'window_label',
              path: '/encounters/id:enc-v2/window_label',
              base_value: '-3d / +3d',
              target_value: '-5d / +5d',
            },
          ],
        },
      ],
    },
    eligibility_criteria: {
      section: 'eligibility_criteria',
      added: 1,
      removed: 0,
      modified: 0,
      unchanged: 1,
      total: 2,
      items: [
        {
          section: 'eligibility_criteria',
          key: 'id:ec-inc-1',
          display_name: 'INC-01 · Adult Age',
          status: 'unchanged',
          base_item: { name: 'Adult Age', text: 'Age >= 18 years.' },
          target_item: { name: 'Adult Age', text: 'Age >= 18 years.' },
          field_changes: [],
        },
        {
          section: 'eligibility_criteria',
          key: 'id:ec-exc-3',
          display_name: 'EXC-03 · QTcF Prolongation',
          status: 'added',
          base_item: null,
          target_item: {
            identifier: 'EXC-03',
            category: 'exclusion',
            text: 'Baseline QTcF > 470 ms on triplicate ECG.',
          },
          field_changes: [],
        },
      ],
    },
    endpoints: { section: 'endpoints', added: 0, removed: 0, modified: 0, unchanged: 1, total: 1, items: [] },
    estimands: { section: 'estimands', added: 0, removed: 0, modified: 0, unchanged: 0, total: 0, items: [] },
  },
  warnings: [],
  read_only_notice:
    'Read-only CDISC USDM v4.0 digital protocol view (0o444 immutable source). NOT compiled into F06 cohort rules.',
};

async function settle() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

function changeSelect(container: HTMLElement, testid: string, value: string) {
  const select = container.querySelector(`[data-testid="${testid}"]`) as HTMLSelectElement;
  select.value = value;
  select.dispatchEvent(new Event('change', { bubbles: true }));
}

describe('PIS-C30 CDISC USDM v4.0 reader view and dual-version structural diff', () => {
  let container: HTMLDivElement;
  let root: Root;
  const allDocs = [usdmV1Detail, usdmV2Detail, usdmMinimalDetail, mdV1Detail, mdV2Detail];

  beforeEach(() => {
    localStorage.clear();
    app.project = 'syn-project-c30';
    app.references = allDocs;
    app.selected = 'syn-usdm-v1';
    app.viewReference.mockReset();

    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);

    vi.spyOn(api, 'getReference').mockImplementation(async (id) => {
      const found = allDocs.find((d) => d.id === id);
      if (!found) throw new Error('404');
      return found;
    });
    vi.spyOn(api, 'getReferenceUsdm').mockImplementation(async (id) => {
      if (id === 'syn-usdm-min') return usdmMinimalStructure;
      return { ...usdmV1Structure, reference_id: id };
    });
    vi.spyOn(api, 'diffReferenceUsdm').mockImplementation(async (_pid, baseId, targetId) => {
      if (baseId === 'syn-usdm-v2' && targetId === 'syn-usdm-v1') {
        return {
          ...usdmDiffV1ToV2,
          base_reference_id: 'syn-usdm-v2',
          base_filename: 'SYN_PROTOCOL_USDM_v2.json',
          target_reference_id: 'syn-usdm-v1',
          target_filename: 'SYN_PROTOCOL_USDM_v1.json',
          counts: { added: 0, removed: 1, modified: 1, unchanged: 5 },
        };
      }
      return usdmDiffV1ToV2;
    });
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    vi.restoreAllMocks();
  });

  it('renders all 4 USDM v4.0 read-only sections and switches cleanly to Clauses & TOC', async () => {
    await act(async () => root.render(<ReferenceReaderView />));
    await settle();

    expect(container.querySelector('[data-testid="usdm-protocol-view"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="usdm-version-badge"]')?.textContent).toContain('4.0.0');
    expect(container.querySelector('[data-testid="usdm-readonly-notice"]')?.textContent).toContain('F06');
    expect(container.querySelectorAll('[data-testid="usdm-arm-card"]')).toHaveLength(2);
    expect(container.querySelectorAll('[data-testid="usdm-epoch-pill"]')).toHaveLength(2);
    expect(container.querySelectorAll('[data-testid="usdm-encounter-row"]')).toHaveLength(1);
    expect(container.querySelectorAll('[data-testid="usdm-criterion-inclusion"]')).toHaveLength(1);
    expect(container.querySelectorAll('[data-testid="usdm-criterion-exclusion"]')).toHaveLength(1);
    expect(container.querySelectorAll('[data-testid="usdm-endpoint-card"]')).toHaveLength(1);
    expect(container.querySelectorAll('[data-testid="usdm-estimand-card"]')).toHaveLength(1);
    expect(container.querySelector('[data-testid="usdm-missing-sections-banner"]')).toBeNull();

    // Switch to Clauses & TOC mode and back
    await act(async () => {
      (container.querySelector('[data-testid="usdm-view-clauses-btn"]') as HTMLButtonElement).click();
    });
    expect(container.querySelector('[data-testid="reference-toc-outline"]')).not.toBeNull();
    await act(async () => {
      (container.querySelector('[data-testid="usdm-view-structured-btn"]') as HTMLButtonElement).click();
    });
    expect(container.querySelector('[data-testid="usdm-protocol-view"]')).not.toBeNull();
  });

  it('degrades gracefully when optional USDM sections (estimands) are missing', async () => {
    app.selected = 'syn-usdm-min';
    await act(async () => root.render(<ReferenceReaderView />));
    await settle();

    const banner = container.querySelector('[data-testid="usdm-missing-sections-banner"]');
    expect(banner).not.toBeNull();
    expect(banner?.textContent).toContain('Estimands');
    expect(container.querySelector('[data-testid="usdm-estimands-degraded-empty"]')).not.toBeNull();
  });

  it('renders field-level USDM diff for two .json revisions while keeping C24 plain-text diff intact for .md revisions', async () => {
    await act(async () => root.render(<ReferenceReaderView />));
    await settle();

    // Enter compare mode (default first two docs are syn-usdm-v1 & syn-usdm-v2)
    await act(async () => {
      (container.querySelector('[data-testid="reference-compare-mode"]') as HTMLButtonElement).click();
    });
    await settle();

    expect(api.diffReferenceUsdm).toHaveBeenCalledWith(
      'syn-project-c30',
      'syn-usdm-v1',
      'syn-usdm-v2',
      expect.any(AbortSignal)
    );
    expect(container.querySelector('[data-testid="usdm-protocol-diff-view"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="usdm-diff-counts"]')?.textContent).toContain('Added 1');
    expect(container.querySelector('[data-testid="usdm-diff-counts"]')?.textContent).toContain('Modified 1');
    expect(container.querySelector('[data-testid="usdm-diff-field-change"]')?.textContent).toContain('-5d / +5d');
    expect(container.querySelector('[data-testid="usdm-diff-item-added"]')?.textContent).toContain('EXC-03');

    // Toggle "Only changed" hides unchanged items
    expect(container.querySelectorAll('[data-testid="usdm-diff-item-unchanged"]')).toHaveLength(1);
    await act(async () => {
      (container.querySelector('[data-testid="compare-only-changed"]') as HTMLInputElement).click();
    });
    expect(container.querySelectorAll('[data-testid="usdm-diff-item-unchanged"]')).toHaveLength(0);

    // Swap direction calls diffReferenceUsdm with reversed IDs
    await act(async () => {
      (container.querySelector('[data-testid="compare-swap"]') as HTMLButtonElement).click();
    });
    await settle();
    expect(container.querySelector('[data-testid="usdm-diff-counts"]')?.textContent).toContain('Removed 1');

    // Switching both sides to .md activates untouched C24 plain-text clause comparison
    await act(async () => {
      changeSelect(container, 'compare-baseline-selector', 'syn-md-v1');
      changeSelect(container, 'compare-target-selector', 'syn-md-v2');
    });
    await settle();
    expect(container.querySelector('[data-testid="usdm-protocol-diff-view"]')).toBeNull();
    expect(container.querySelector('[data-testid="compare-counts"]')?.textContent).toContain('Modified 1');
  });

  it('drops delayed USDM diff response when project switches before settlement', async () => {
    let resolveDelayed: ((diff: UsdmProtocolDiffResponse) => void) | undefined;
    vi.mocked(api.diffReferenceUsdm).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveDelayed = resolve;
        })
    );

    await act(async () => root.render(<ReferenceReaderView />));
    await settle();
    await act(async () => {
      (container.querySelector('[data-testid="reference-compare-mode"]') as HTMLButtonElement).click();
    });
    expect(container.querySelector('[data-testid="compare-loading"]')).not.toBeNull();

    // Switch project while diff is in-flight
    app.project = 'syn-project-other';
    app.references = [];
    await act(async () => root.render(<ReferenceReaderView />));
    await act(async () => resolveDelayed?.(usdmDiffV1ToV2));
    expect(container.querySelector('[data-testid="usdm-protocol-diff-view"]')).toBeNull();
  });

  it('preserves Clauses & TOC view and scrolls target clause when jumping across JSON documents via BM25 hit (P2-1)', async () => {
    const scrollSpy = vi.fn();
    Element.prototype.scrollIntoView = scrollSpy;

    vi.spyOn(api, 'searchReferences').mockResolvedValueOnce({
      project_id: 'syn-project-c30',
      query: 'QTcF',
      reference_id: null,
      top_k: 5,
      max_total_chars: 4000,
      total_chars_returned: 48,
      hit_count: 1,
      hits: [
        {
          reference_id: 'syn-usdm-v2',
          filename: 'SYN_PROTOCOL_USDM_v2.json',
          file_type: 'json',
          section_id: 'syn-usdm-v2-sec-0',
          section_index: 0,
          section_number: '1',
          heading_title: '1 Study Overview',
          section_path: '1 Study Overview',
          page_start: null,
          page_end: null,
          score: 3.45,
          excerpt: 'SYN overview clause mentioning QTcF criterion.',
          citation: '[SYN_PROTOCOL_USDM_v2.json §1 Study Overview]',
        },
      ],
      degraded_references: [],
      warning: null,
    });

    app.viewReference.mockImplementation((nextId: string) => {
      app.selected = nextId;
    });

    await act(async () => root.render(<ReferenceReaderView />));
    await settle();

    // Initially structured view on syn-usdm-v1
    expect(
      container.querySelector('[data-testid="usdm-view-structured-btn"]')?.getAttribute('aria-pressed')
    ).toBe('true');

    // Run project-wide BM25 search
    const input = container.querySelector('[data-testid="reference-bm25-search-input"]') as HTMLInputElement;
    const nativeInputSetter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
    await act(async () => {
      nativeInputSetter?.call(input, 'QTcF');
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    const form = input.closest('form') as HTMLFormElement;
    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await settle();

    // Click cross-document BM25 hit pointing to syn-usdm-v2
    const hitBtn = container.querySelector('[data-testid="bm25-hit-syn-usdm-v2-sec-0"]') as HTMLButtonElement;
    expect(hitBtn).not.toBeNull();
    await act(async () => {
      hitBtn.click();
    });
    // Re-render to reflect AppContext selectedReferenceId change from viewReference('syn-usdm-v2')
    await act(async () => root.render(<ReferenceReaderView />));
    await settle();

    expect(app.selected).toBe('syn-usdm-v2');
    expect(
      container.querySelector('[data-testid="usdm-view-clauses-btn"]')?.getAttribute('aria-pressed')
    ).toBe('true');
    expect(container.querySelector('[data-testid="reference-toc-outline"]')).not.toBeNull();
    expect(
      container.querySelector('[data-testid="reference-section-card-syn-usdm-v2-sec-0"]')
    ).not.toBeNull();
    expect(scrollSpy).toHaveBeenCalled();

    // Subsequent normal document switch back to syn-usdm-v1 resets cleanly to structured view
    await act(async () => {
      changeSelect(container, 'reference-doc-selector', 'syn-usdm-v1');
    });
    await act(async () => root.render(<ReferenceReaderView />));
    await settle();
    expect(
      container.querySelector('[data-testid="usdm-view-structured-btn"]')?.getAttribute('aria-pressed')
    ).toBe('true');
    expect(container.querySelector('[data-testid="usdm-protocol-view"]')).not.toBeNull();
  });
});
