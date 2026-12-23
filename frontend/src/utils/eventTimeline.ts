/** Column defaults and disposition labels. Date order stays on the server. */

export interface TimelineColumn {
  column_name: string;
  effective_data_type: string;
  label?: string | null;
  clinical_role?: string | null;
}

export interface TimelineEventMark {
  subject_id: string;
  disposition: 'hit' | 'miss' | 'manual' | 'missing_date' | 'invalid_date';
  event_label_raw: string;
  event_label_column: string;
  event_date_raw: string;
  event_date_category: string;
  event_date_column: string;
  event_row_number: number;
  event_file_name: string;
  event_dataset_id: string;
  baseline_date_raw: string;
  baseline_date_category: string;
  baseline_date_column: string;
  baseline_row_number: number;
  baseline_file_name: string;
  baseline_dataset_id: string;
}

export interface TimelineSubject {
  subject_id: string;
  baseline_date_raw: string;
  baseline_date_category: string;
  baseline_row_number: number;
  baseline_file_name: string;
  baseline_dataset_id: string;
  events: TimelineEventMark[];
}

export interface TimelineUnlinkedEvent {
  raw_key: string;
  event_label_raw: string;
  event_date_raw: string;
  row_number: number;
  file_name: string;
  dataset_id: string;
}

export interface TimelineEmptyKeyEvent {
  row_number: number;
  event_label_raw: string;
  event_date_raw: string;
  file_name: string;
  dataset_id: string;
}

export interface EventTimelinePreview {
  project_id: string;
  relation: 'strictly_after';
  read_only: boolean;
  governance_notice: string;
  baseline_file_name: string;
  event_file_name: string;
  hit_pairs: TimelineEventMark[];
  subjects: TimelineSubject[];
  manual_pairs: TimelineEventMark[];
  miss_pairs: TimelineEventMark[];
  missing_date_pairs: TimelineEventMark[];
  invalid_date_pairs: TimelineEventMark[];
  unlinked_events: TimelineUnlinkedEvent[];
  empty_join_key_events: TimelineEmptyKeyEvent[];
  hit_count: number;
  miss_count: number;
  manual_count: number;
  missing_date_count: number;
  invalid_date_count: number;
  unlinked_count: number;
  empty_join_key_count: number;
}

export interface TimelineTextCandidate {
  candidate_id: string;
  subject_id: string;
  search_term: string;
  text_raw: string;
  text_column: string;
  event_date_raw: string;
  event_date_category: string;
  event_date_column: string;
  date_disposition: TimelineEventMark['disposition'];
  event_row_number: number;
  event_file_id: string;
  event_file_name: string;
  event_dataset_id: string;
  baseline_date_raw: string;
  baseline_date_category: string;
  baseline_date_column: string;
  baseline_row_number: number;
  baseline_file_id: string;
  baseline_file_name: string;
  baseline_dataset_id: string;
  blocked_reason: 'negation' | null;
}

export interface TimelineTextRecall {
  project_id: string;
  read_only: true;
  synthetic_only: true;
  governance_notice: string;
  candidates: TimelineTextCandidate[];
  truncated: boolean;
}

export const DISPOSITION_LABEL: Record<TimelineEventMark['disposition'], string> = {
  hit: '命中',
  miss: '未命中',
  manual: '待人工评估',
  missing_date: '日期缺失',
  invalid_date: '非法日期',
};

export function isFreeTextType(effectiveType: string): boolean {
  const normalized = effectiveType.trim().toLowerCase();
  return normalized === 'text' || normalized === 'free_text';
}

export function preferredJoinColumn(
  columns: TimelineColumn[],
  patientIdColumn: string | null | undefined,
): string {
  const structured = columns.filter((column) => !isFreeTextType(column.effective_data_type));
  const preferred = (patientIdColumn || '').trim();
  if (preferred && structured.some((column) => column.column_name === preferred)) {
    return preferred;
  }
  const subject = structured.find((column) => column.column_name.toUpperCase() === 'SUBJID');
  if (subject) {
    return subject.column_name;
  }
  const identifier = structured.find(
    (column) =>
      column.effective_data_type === 'identifier' || column.clinical_role === 'primary_key',
  );
  return identifier?.column_name ?? structured[0]?.column_name ?? '';
}

export function preferredDateColumn(columns: TimelineColumn[]): string {
  return columns.find((column) => column.effective_data_type === 'date')?.column_name ?? '';
}

export function preferredEventLabelColumn(columns: TimelineColumn[], keyColumn: string): string {
  const candidate = columns.find(
    (column) =>
      !isFreeTextType(column.effective_data_type) &&
      column.effective_data_type !== 'date' &&
      column.column_name !== keyColumn,
  );
  return candidate?.column_name ?? '';
}
