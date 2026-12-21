import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReferenceDocumentDetail, ReferenceDocumentSummary } from '../src/types';
import { api } from '../src/services/api';
import { ReferenceReaderView } from '../src/components/workspace/ReferenceReaderView';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;
const app = vi.hoisted(() => ({
  project: 'syn-project-a',
  references: [] as ReferenceDocumentSummary[],
  selected: 'syn-v1' as string | null,
  viewReference: vi.fn(),
}));
vi.mock('../src/contexts/AppContext', () => ({
  useApp: () => ({
    state: { currentProjectId: app.project, references: app.references, selectedReferenceId: app.selected },
    viewReference: app.viewReference,
  }),
}));

function synDoc(id: string, filename: string, clauses: Array<[string, string]>, project = 'syn-project-a'): ReferenceDocumentDetail {
  const sections = clauses.map(([heading, content], index) => ({
    id: `${id}-sec-${index}`, reference_id: id, project_id: project,
    section_index: index, heading_level: 2, section_number: null,
    heading_title: heading, section_path: heading,
    page_start: null, page_end: null, content, char_count: content.length,
  }));
  return {
    id, project_id: project, filename, title: filename, file_type: 'md', file_size: 256,
    sha256: 'a'.repeat(64), page_count: null, section_count: sections.length,
    char_count: sections.reduce((n, section) => n + section.char_count, 0),
    has_text_layer: true, parse_status: 'parsed', parse_warning: null,
    created_at: '2026-12-20T00:00:00Z', updated_at: '2026-12-20T00:00:00Z',
    toc: [], sections,
  };
}
const v1 = synDoc('syn-v1', 'SYN_SAP_v1.md', [
  ['1. Objectives', 'SYN objective unchanged.'],
  ['3.2 Endpoint Window', 'SYN window 28 days.'],
  ['4.1 Exploratory', 'SYN exploratory clause.'],
]);
const v2 = synDoc('syn-v2', 'SYN_SAP_v2.md', [
  ['1. Objectives', 'SYN objective unchanged.'],
  ['3.2 Endpoint Window', 'SYN window 30 days.'],
  ['5. Sensitivity', 'SYN sensitivity clause.'],
]);
const v3 = synDoc('syn-v3', 'SYN_SAP_v3.md', [['1. Objectives', 'SYN objective unchanged.']]);
const scan = { ...synDoc('syn-scan', 'SYN_SCAN.pdf', []), file_type: 'pdf' as const,
  has_text_layer: false, parse_status: 'no_text_layer' as const };
const docs = [v1, v2, v3, scan];

async function settle() {
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
}
function changeSelect(container: HTMLElement, testid: string, value: string) {
  const select = container.querySelector(`[data-testid="${testid}"]`) as HTMLSelectElement;
  select.value = value;
  select.dispatchEvent(new Event('change', { bubbles: true }));
}
function changeInput(container: HTMLElement, testid: string, value: string) {
  const input = container.querySelector(`[data-testid="${testid}"]`) as HTMLInputElement;
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
  setter?.call(input, value);
  input.dispatchEvent(new Event('input', { bubbles: true }));
  input.dispatchEvent(new Event('change', { bubbles: true }));
}

describe('PIS-C24 SYN-REF-DIFF-01/02 reader black-box acceptance', () => {
  let container: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    localStorage.clear();
    app.project = 'syn-project-a';
    app.references = docs;
    app.selected = 'syn-v1';
    app.viewReference.mockReset();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    vi.spyOn(api, 'getReference').mockImplementation(async (id, projectId) => {
      const doc = docs.find((candidate) => candidate.id === id && candidate.project_id === projectId);
      if (!doc) throw new Error('404');
      return doc;
    });
  });
  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    vi.restoreAllMocks();
  });
  async function showComparison() {
    await act(async () => root.render(<ReferenceReaderView />));
    await settle();
    await act(async () => (container.querySelector('[data-testid="reference-compare-mode"]') as HTMLButtonElement).click());
    await settle();
  }

  it('shows four classifications and paragraph highlights, filter, swap, cite, and read jump', async () => {
    const copy = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: copy } });
    await showComparison();
    expect(container.querySelector('[data-testid="compare-counts"]')?.textContent).toContain('Added 1');
    expect(container.querySelector('[data-testid="compare-counts"]')?.textContent).toContain('Removed 1');
    expect(container.querySelector('[data-testid="compare-counts"]')?.textContent).toContain('Modified 1');
    expect(container.querySelector('[data-testid="compare-counts"]')?.textContent).toContain('Same 1');
    expect(container.querySelector('[data-testid="compare-paragraph-added"]')?.textContent).toContain('30 days');
    expect(container.querySelector('[data-testid="compare-paragraph-removed"]')?.textContent).toContain('28 days');
    await act(async () => (container.querySelector('[data-testid="compare-copy-target"]') as HTMLButtonElement).click());
    expect(copy).toHaveBeenCalledWith('@references/SYN_SAP_v2.md');

    await act(async () => changeInput(container, 'compare-chapter-filter', 'Endpoint'));
    expect(container.querySelectorAll('[data-testid^="compare-clause-"]')).toHaveLength(1);
    await act(async () => changeInput(container, 'compare-chapter-filter', ''));
    await act(async () => (container.querySelector('[data-testid="compare-only-changed"]') as HTMLInputElement).click());
    expect(container.querySelectorAll('[data-testid^="compare-clause-"]')).toHaveLength(3);
    await act(async () => (container.querySelector('[data-testid="compare-only-changed"]') as HTMLInputElement).click());
    await act(async () => (container.querySelector('[data-testid="compare-swap"]') as HTMLButtonElement).click());
    await settle();
    expect((container.querySelector('[data-testid="compare-baseline-selector"]') as HTMLSelectElement).value).toBe('syn-v2');
    expect(container.querySelector('[data-testid="compare-clause-added"]')?.textContent).toContain('4.1 Exploratory');
    expect(container.querySelector('[data-testid="compare-clause-removed"]')?.textContent).toContain('5. Sensitivity');
    await act(async () => (container.querySelector('[data-testid="compare-read-target"]') as HTMLButtonElement).click());
    expect(app.viewReference).toHaveBeenCalledWith('syn-v1');
    expect(container.querySelector('[data-testid="reference-comparison"]')).toBeNull();
    expect(api.getReference).toHaveBeenCalledWith('syn-v2', 'syn-project-a', expect.any(AbortSignal));
    expect(vi.mocked(api.getReference).mock.calls.every((call) => call[1] === 'syn-project-a')).toBe(true);
  });

  it('blocks same document and scanned PDF before comparison and sends no writes', async () => {
    await showComparison();
    const callsBefore = vi.mocked(api.getReference).mock.calls.length;
    await act(async () => changeSelect(container, 'compare-target-selector', 'syn-v1'));
    expect(container.querySelector('[data-testid="compare-same-document"]')?.textContent).toContain('different references');
    expect(vi.mocked(api.getReference).mock.calls.length).toBe(callsBefore);
    await act(async () => changeSelect(container, 'compare-target-selector', 'syn-scan'));
    expect(container.querySelector('[data-testid="compare-error"]')?.textContent).toContain('无可用文本层');
    expect(vi.mocked(api.getReference).mock.calls.length).toBe(callsBefore);
    expect(container.querySelectorAll('button[title*="Export"], button[title*="Save"]')).toHaveLength(0);
  });

  it('drops delayed old target after switching target, closing, reopening, and changing project', async () => {
    let resolveOld: ((doc: ReferenceDocumentDetail) => void) | undefined;
    vi.mocked(api.getReference).mockImplementation((id) => {
      if (id === 'syn-v2') return new Promise((resolve) => { resolveOld = resolve; });
      return Promise.resolve(docs.find((doc) => doc.id === id)!);
    });
    await act(async () => root.render(<ReferenceReaderView />));
    await settle();
    await act(async () => (container.querySelector('[data-testid="reference-compare-mode"]') as HTMLButtonElement).click());
    expect(container.querySelector('[data-testid="compare-loading"]')).not.toBeNull();
    await act(async () => changeSelect(container, 'compare-target-selector', 'syn-v3'));
    await settle();
    expect(container.querySelector('[data-testid="compare-counts"]')?.textContent).toContain('Removed 2');
    await act(async () => resolveOld?.(v2));
    expect(container.querySelector('[data-testid="compare-counts"]')?.textContent).toContain('Removed 2');
    await act(async () => (container.querySelector('[data-testid="reference-read-mode"]') as HTMLButtonElement).click());
    await act(async () => (container.querySelector('[data-testid="reference-compare-mode"]') as HTMLButtonElement).click());
    await settle();
    expect(container.querySelector('[data-testid="compare-counts"]')?.textContent).toContain('Removed 2');
    app.project = 'syn-project-b';
    app.references = [];
    await act(async () => root.render(<ReferenceReaderView />));
    expect(container.querySelector('[data-testid="compare-counts"]')).toBeNull();
  });
});
