import { describe, expect, it } from 'vitest';
import { createRoot, type Root } from 'react-dom/client';
import React, { act } from 'react';

import { EventTimelineResults } from '../src/components/timeline/EventTimelineResults';
import type { EventTimelinePreview, TimelineEventMark } from '../src/utils/eventTimeline';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

function mark(partial: Partial<TimelineEventMark> & Pick<TimelineEventMark, 'subject_id' | 'disposition' | 'event_label_raw'>): TimelineEventMark {
  return {
    event_label_column: 'AEDECOD',
    event_date_raw: '2025-03-15',
    event_date_category: 'VALID_DATE',
    event_date_column: 'AESTDT',
    event_row_number: 1,
    event_file_name: 'SYN_TIME_EVENTS.csv',
    event_dataset_id: 'syn-events',
    baseline_date_raw: '2025-03-10',
    baseline_date_category: 'VALID_DATE',
    baseline_date_column: 'STARTDT',
    baseline_row_number: 1,
    baseline_file_name: 'SYN_TIME_BASELINE.csv',
    baseline_dataset_id: 'syn-base',
    ...partial,
  };
}

function fixture(): EventTimelinePreview {
  const alt = mark({ subject_id: 'SYN-001', disposition: 'hit', event_label_raw: 'ALT', event_date_raw: '2025-03-15' });
  const early = mark({
    subject_id: 'SYN-001',
    disposition: 'miss',
    event_label_raw: 'EARLY',
    event_date_raw: '2025-03-01',
    event_row_number: 2,
  });
  const manual = mark({
    subject_id: 'SYN-003',
    disposition: 'manual',
    event_label_raw: 'MID',
    event_date_raw: '2025-03-15',
    baseline_date_raw: '2025-03',
    baseline_date_category: 'PARTIAL_DATE',
    event_row_number: 6,
    baseline_row_number: 3,
  });
  return {
    project_id: 'syn-project',
    relation: 'strictly_after',
    read_only: true,
    governance_notice: '只读',
    baseline_file_name: 'SYN_TIME_BASELINE.csv',
    event_file_name: 'SYN_TIME_EVENTS.csv',
    hit_pairs: [alt],
    subjects: [
      {
        subject_id: 'SYN-001',
        baseline_date_raw: '2025-03-10',
        baseline_date_category: 'VALID_DATE',
        baseline_row_number: 1,
        baseline_file_name: 'SYN_TIME_BASELINE.csv',
        baseline_dataset_id: 'syn-base',
        events: [alt, early],
      },
    ],
    manual_pairs: [manual],
    miss_pairs: [early],
    missing_date_pairs: [],
    invalid_date_pairs: [],
    unlinked_events: [
      {
        raw_key: 'SYN-010',
        event_label_raw: 'ORPHAN',
        event_date_raw: '2025-05-01',
        row_number: 9,
        file_name: 'SYN_TIME_EVENTS.csv',
        dataset_id: 'syn-events',
      },
    ],
    empty_join_key_events: [
      {
        row_number: 10,
        event_label_raw: 'EMPTYKEY',
        event_date_raw: '2025-05-02',
        file_name: 'SYN_TIME_EVENTS.csv',
        dataset_id: 'syn-events',
      },
    ],
    hit_count: 1,
    miss_count: 1,
    manual_count: 1,
    missing_date_count: 0,
    invalid_date_count: 0,
    unlinked_count: 1,
    empty_join_key_count: 1,
  };
}

describe('event timeline results', () => {
  let container: HTMLDivElement;
  let root: Root;

  it('shows traced hit pairs and keeps earlier events out of the hit list', async () => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    await act(async () => {
      root.render(<EventTimelineResults result={fixture()} />);
    });

    const hits = container.querySelector('[data-testid="timeline-hit-pairs"]');
    expect(hits?.textContent).toContain('SYN-001');
    expect(hits?.textContent).toContain('ALT');
    expect(hits?.textContent).toContain('SYN_TIME_BASELINE.csv');
    expect(hits?.textContent).toContain('SYN_TIME_EVENTS.csv');
    expect(hits?.textContent).not.toContain('EARLY');

    const subjects = container.querySelector('[data-testid="timeline-subjects"]');
    expect(subjects?.textContent).toContain('未命中');
    expect(subjects?.textContent).toContain('EARLY');
    expect(container.querySelector('[data-testid="timeline-manual-pairs"]')?.textContent).toContain('2025-03');
    expect(container.querySelector('[data-testid="timeline-unlinked"]')?.textContent).toContain('SYN-010');
    expect(container.querySelector('[data-testid="timeline-empty-keys"]')?.textContent).toContain('第 10 行');

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });
});
