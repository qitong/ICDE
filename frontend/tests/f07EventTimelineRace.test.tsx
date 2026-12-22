import { describe, expect, it, vi } from 'vitest';
import { createRoot, type Root } from 'react-dom/client';
import { act } from 'react';
import React from 'react';

const scenario = vi.hoisted(() => ({
  projectId: 'SYN-PROJECT',
  pending: [] as Array<{ resolve: (value: unknown) => void; reject: (reason: unknown) => void }>,
  pendingRecall: [] as Array<{ resolve: (value: unknown) => void; reject: (reason: unknown) => void }>,
}));

vi.mock('../src/contexts/AppContext', () => ({
  useApp: () => ({ state: { currentProjectId: scenario.projectId } }),
}));

vi.mock('../src/services/api', () => ({
  api: {
    listDatasets: async () => [
      { id: 'SYN-BASE', name: 'SYN-BASE' },
      { id: 'SYN-EVENT', name: 'SYN-EVENT' },
    ],
    getDatasetVariables: async (id: string, _projectId: string, options?: { fileId?: string }) => ({
      dataset_id: id,
      file_id: options?.fileId || `${id}-FILE1`,
      patient_id_column: 'SUBJID',
      available_files: [
        { id: `${id}-FILE1`, original_name: 'SYN_FILE1.csv', file_name: 'SYN_FILE1.csv', file_type: 'csv', row_count: 2, column_count: 4 },
        { id: `${id}-FILE2`, original_name: 'SYN_FILE2.csv', file_name: 'SYN_FILE2.csv', file_type: 'csv', row_count: 2, column_count: 4 },
      ],
      variables: [
        { column_name: 'SUBJID', effective_data_type: 'identifier', clinical_role: 'primary_key' },
        { column_name: 'DATE1', effective_data_type: 'date' },
        { column_name: 'DATE2', effective_data_type: 'date' },
        { column_name: 'LABEL', effective_data_type: 'categorical' },
        { column_name: 'ALTKEY', effective_data_type: 'identifier' },
        { column_name: 'AETERM', effective_data_type: 'text' },
      ],
    }),
  },
}));

vi.mock('../src/services/eventTimelineApi', () => ({
  EventTimelineApiError: class EventTimelineApiError extends Error {},
  previewEventTimeline: () =>
    new Promise((resolve, reject) => {
      scenario.pending.push({ resolve, reject });
    }),
  recallTimelineText: () =>
    new Promise((resolve, reject) => {
      scenario.pendingRecall.push({ resolve, reject });
    }),
}));

import { EventTimelineView } from '../src/components/timeline/EventTimelineView';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

function preview(marker: string) {
  return {
    project_id: scenario.projectId,
    relation: 'strictly_after',
    read_only: true,
    governance_notice: '',
    baseline_file_name: 'SYN_FILE1.csv',
    event_file_name: 'SYN_FILE1.csv',
    hit_count: 1,
    miss_count: 0,
    manual_count: 0,
    missing_date_count: 0,
    invalid_date_count: 0,
    unlinked_count: 0,
    empty_join_key_count: 0,
    hit_pairs: [
      {
        subject_id: 'SYN-001',
        disposition: 'hit',
        event_label_raw: marker,
        event_label_column: 'LABEL',
        event_date_raw: '2025-03-15',
        event_date_category: 'VALID_DATE',
        event_date_column: 'DATE1',
        event_row_number: 1,
        event_file_name: 'SYN_FILE1.csv',
        event_dataset_id: 'SYN-EVENT',
        baseline_date_raw: '2025-03-10',
        baseline_date_category: 'VALID_DATE',
        baseline_date_column: 'DATE1',
        baseline_row_number: 1,
        baseline_file_name: 'SYN_FILE1.csv',
        baseline_dataset_id: 'SYN-BASE',
      },
    ],
    subjects: [],
    manual_pairs: [],
    miss_pairs: [],
    missing_date_pairs: [],
    invalid_date_pairs: [],
    unlinked_events: [],
    empty_join_key_events: [],
  };
}

function recallResult(marker: string) {
  return {
    project_id: scenario.projectId,
    read_only: true,
    synthetic_only: true,
    governance_notice: '只读',
    truncated: false,
    candidates: [{
      candidate_id: marker,
      subject_id: 'SYN-001',
      search_term: marker,
      text_raw: marker,
      text_column: 'AETERM',
      event_date_raw: '2025-03-15',
      event_date_category: 'VALID_DATE',
      event_date_column: 'DATE1',
      date_disposition: 'hit',
      event_row_number: 1,
      event_file_id: 'SYN-EVENT-FILE1',
      event_file_name: 'SYN_EVENT.csv',
      event_dataset_id: 'SYN-EVENT',
      baseline_date_raw: '2025-03-10',
      baseline_date_category: 'VALID_DATE',
      baseline_date_column: 'DATE1',
      baseline_row_number: 1,
      baseline_file_id: 'SYN-BASE-FILE1',
      baseline_file_name: 'SYN_BASE.csv',
      baseline_dataset_id: 'SYN-BASE',
      blocked_reason: null,
    }],
  };
}

async function mount() {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => {
    root.render(<EventTimelineView />);
  });
  return { container, root };
}

function select(container: HTMLElement, testId: string) {
  const node = container.querySelector<HTMLSelectElement>(`[data-testid="${testId}"]`);
  if (!node) {
    throw new Error(`missing select ${testId}`);
  }
  return node;
}

async function choose(container: HTMLElement, testId: string, value: string) {
  const node = select(container, testId);
  await act(async () => {
    node.value = value;
    node.dispatchEvent(new Event('change', { bubbles: true }));
  });
  expect(node.value).toBe(value);
}

async function clickMatch(container: HTMLElement) {
  const button = container.querySelector<HTMLButtonElement>('[data-testid="timeline-match-button"]');
  if (!button) {
    throw new Error('missing match button');
  }
  expect(button.disabled).toBe(false);
  await act(async () => {
    button.click();
  });
  return button;
}

async function enterSearchTerm(container: HTMLElement, value: string) {
  const input = container.querySelector<HTMLInputElement>('[data-testid="timeline-search-term"]');
  if (!input) throw new Error('missing search term input');
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
    setter?.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
  expect(input.value).toBe(value);
}

async function clickRecall(container: HTMLElement) {
  const button = container.querySelector<HTMLButtonElement>('[data-testid="timeline-recall-button"]');
  if (!button) throw new Error('missing recall button');
  expect(button.disabled).toBe(false);
  await act(async () => button.click());
}

describe('synthetic timeline preview races', () => {
  let container: HTMLDivElement;
  let root: Root;

  async function setup() {
    scenario.projectId = 'SYN-PROJECT';
    scenario.pending = [];
    scenario.pendingRecall = [];
    const mounted = await mount();
    container = mounted.container;
    root = mounted.root;
    expect(select(container, 'timeline-baseline-date').value).toBe('DATE1');
    expect(container.textContent).toContain('结构化事件时序');
    expect(container.textContent).toContain('SYN 本地文本候选');
  }

  async function cleanup() {
    await act(async () => {
      root.unmount();
    });
    container.remove();
  }

  it('drops a hanging DATE1 preview after the baseline date changes to DATE2', async () => {
    await setup();
    await clickMatch(container);
    await choose(container, 'timeline-baseline-date', 'DATE2');
    expect(container.querySelector('[data-testid="event-timeline-results"]')).toBeNull();
    expect(container.querySelector('[data-testid="timeline-error"]')).toBeNull();
    await act(async () => {
      scenario.pending[0].resolve(preview('STALE-DATE1'));
    });
    expect(container.textContent).not.toContain('STALE-DATE1');
    expect(container.querySelector('[data-testid="event-timeline-results"]')).toBeNull();
    expect(container.querySelector('[data-testid="timeline-match-button"]')?.textContent).toContain('查看命中');
    await cleanup();
  });

  it('clears results and errors when the table, file, key, label, or project changes', async () => {
    await setup();
    await clickMatch(container);
    await act(async () => {
      scenario.pending[0].reject(new Error('DATE1 failed'));
    });
    expect(container.querySelector('[data-testid="timeline-error"]')?.textContent).toContain('DATE1 failed');

    await choose(container, 'timeline-baseline-key', 'ALTKEY');
    expect(container.querySelector('[data-testid="timeline-error"]')).toBeNull();

    await clickMatch(container);
    await act(async () => {
      scenario.pending[1].resolve(preview('SHOWN'));
    });
    expect(container.textContent).toContain('SHOWN');

    await choose(container, 'timeline-event-label', 'ALTKEY');
    expect(container.querySelector('[data-testid="event-timeline-results"]')).toBeNull();

    await clickMatch(container);
    await choose(container, 'timeline-baseline-dataset', 'SYN-EVENT');
    expect(container.querySelector('[data-testid="event-timeline-results"]')).toBeNull();
    await act(async () => {
      scenario.pending[2].resolve(preview('STALE-TABLE'));
    });
    expect(container.textContent).not.toContain('STALE-TABLE');

    await clickMatch(container);
    await choose(container, 'timeline-event-file', 'SYN-EVENT-FILE2');
    expect(container.querySelector('[data-testid="event-timeline-results"]')).toBeNull();
    await act(async () => {
      scenario.pending[3].resolve(preview('STALE-FILE'));
    });
    expect(container.textContent).not.toContain('STALE-FILE');

    await clickMatch(container);
    scenario.projectId = 'SYN-PROJECT-B';
    await act(async () => {
      root.render(<EventTimelineView />);
    });
    expect(container.querySelector('[data-testid="event-timeline-results"]')).toBeNull();
    await act(async () => {
      scenario.pending[4].resolve(preview('STALE-SCOPE'));
    });
    expect(container.textContent).not.toContain('STALE-SCOPE');
    await cleanup();
  });

  it('keeps a newer preview loading when an older request settles, then shows the new result', async () => {
    await setup();
    await clickMatch(container);
    await choose(container, 'timeline-baseline-date', 'DATE2');
    await clickMatch(container);
    expect(container.querySelector('[data-testid="timeline-match-button"]')?.textContent).toContain('匹配中');
    await act(async () => {
      scenario.pending[0].resolve(preview('STALE-DATE1'));
      scenario.pending[0].reject(new Error('STALE-DATE1-ERROR'));
    });
    expect(container.textContent).not.toContain('STALE-DATE1');
    expect(container.querySelector('[data-testid="timeline-error"]')).toBeNull();
    expect(container.querySelector('[data-testid="timeline-match-button"]')?.textContent).toContain('匹配中');
    await act(async () => {
      scenario.pending[1].resolve(preview('SYN-NEW'));
    });
    expect(container.textContent).toContain('SYN-NEW');
    expect(container.querySelector('[data-testid="timeline-match-button"]')?.textContent).toContain('查看命中');
    await cleanup();
  });

  it('drops recalled candidates and confirmations after a source column changes', async () => {
    await setup();
    await choose(container, 'timeline-text-column', 'AETERM');
    await enterSearchTerm(container, '发热');
    await clickRecall(container);
    expect(scenario.pendingRecall).toHaveLength(1);
    await choose(container, 'timeline-event-date', 'DATE2');
    await act(async () => scenario.pendingRecall[0].resolve({
      project_id: 'SYN-PROJECT', read_only: true, synthetic_only: true,
      governance_notice: '只读', candidates: [], truncated: false,
    }));
    expect(container.querySelector('[data-testid="timeline-text-recall"]')).toBeNull();
    await cleanup();
  });

  it('clears a confirmed text event when the query changes or the project switches', async () => {
    await setup();
    await choose(container, 'timeline-text-column', 'AETERM');
    await enterSearchTerm(container, '发热');
    await clickRecall(container);
    await act(async () => scenario.pendingRecall[0].resolve(recallResult('SYN-FEVER')));
    expect(container.querySelector('[data-testid="timeline-confirmed-text"]')?.textContent).not.toContain('SYN-FEVER');
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="timeline-confirm-1"]')?.click();
    });
    expect(container.querySelector('[data-testid="timeline-confirmed-text"]')?.textContent).toContain('SYN-FEVER');

    await enterSearchTerm(container, '咳嗽');
    expect(container.querySelector('[data-testid="timeline-text-recall"]')).toBeNull();
    await clickRecall(container);
    await act(async () => scenario.pendingRecall[1].resolve(recallResult('SYN-COUGH')));
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="timeline-confirm-1"]')?.click();
    });
    expect(container.querySelector('[data-testid="timeline-confirmed-text"]')?.textContent).toContain('SYN-COUGH');

    scenario.projectId = 'SYN-PROJECT-B';
    await act(async () => root.render(<EventTimelineView />));
    expect(container.querySelector('[data-testid="timeline-text-recall"]')).toBeNull();
    expect(container.textContent).not.toContain('SYN-COUGH');
    await cleanup();
  });
});
