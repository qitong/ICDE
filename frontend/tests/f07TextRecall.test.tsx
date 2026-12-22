import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { describe, expect, it } from 'vitest';

import { TextRecallResults } from '../src/components/timeline/TextRecallResults';
import type { TimelineTextCandidate, TimelineTextRecall } from '../src/utils/eventTimeline';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

function candidate(row: number, blocked_reason: 'negation' | null = null): TimelineTextCandidate {
  return {
    candidate_id: `candidate-${row}`,
    subject_id: 'SYN-001',
    search_term: '发热',
    text_raw: blocked_reason ? '否认发热' : '发热持续两日',
    text_column: 'AETERM',
    event_date_raw: '2025-03-15',
    event_date_category: 'VALID_DATE',
    event_date_column: 'AESTDT',
    date_disposition: 'hit',
    event_row_number: row,
    event_file_id: 'event-file',
    event_file_name: 'SYN_EVENT.csv',
    event_dataset_id: 'event-dataset',
    baseline_date_raw: '2025-03-10',
    baseline_date_category: 'VALID_DATE',
    baseline_date_column: 'STARTDT',
    baseline_row_number: 1,
    baseline_file_id: 'baseline-file',
    baseline_file_name: 'SYN_BASE.csv',
    baseline_dataset_id: 'baseline-dataset',
    blocked_reason,
  };
}

describe('SYN-EVENT-TEXT-01/02 confirmation boundary', () => {
  it('keeps unconfirmed and negated text off the timeline, then shows only the confirmed source', async () => {
    const container = document.createElement('div');
    document.body.appendChild(container);
    const root: Root = createRoot(container);
    const recall: TimelineTextRecall = {
      project_id: 'syn-project', read_only: true, synthetic_only: true,
      governance_notice: '只读', candidates: [candidate(1), candidate(2, 'negation')], truncated: false,
    };
    const requested: string[] = [];
    await act(async () => {
      root.render(<TextRecallResults recall={recall} confirmedIds={new Set()} onConfirm={(id) => requested.push(id)} />);
    });
    const timeline = container.querySelector('[data-testid="timeline-confirmed-text"]');
    expect(timeline?.textContent).not.toContain('发热持续两日');
    expect(timeline?.textContent).not.toContain('否认发热');
    expect(container.querySelector('[data-testid="timeline-confirm-2"]')).toBeNull();
    await act(async () => {
      (container.querySelector('[data-testid="timeline-confirm-1"]') as HTMLButtonElement).click();
    });
    expect(requested).toEqual(['candidate-1']);
    await act(async () => {
      root.render(<TextRecallResults recall={recall} confirmedIds={new Set(['candidate-1', 'candidate-2'])} onConfirm={() => {}} />);
    });
    expect(timeline?.textContent).toContain('发热持续两日');
    expect(timeline?.textContent).toContain('SYN_BASE.csv · 第 1 行 · STARTDT');
    expect(timeline?.textContent).toContain('SYN_EVENT.csv · 第 1 行 · AETERM');
    expect(timeline?.textContent).toContain('日期列 AESTDT');
    expect(timeline?.textContent).not.toContain('否认发热');
    await act(async () => root.unmount());
    container.remove();
  });
});
