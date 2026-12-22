import { authenticatedFetch } from '../utils/clientAuth';
import type { EventTimelinePreview, TimelineTextRecall } from '../utils/eventTimeline';

const API_BASE_URL = ((import.meta.env.VITE_API_BASE_URL as string | undefined) ?? '').replace(
  /\/$/,
  '',
);

export interface EventTimelinePreviewRequest {
  project_id: string;
  baseline_dataset_id: string;
  event_dataset_id: string;
  baseline_file_id?: string;
  event_file_id?: string;
  baseline_key_column: string;
  event_key_column: string;
  baseline_date_column: string;
  event_date_column: string;
  event_label_column: string;
  relation: 'strictly_after';
}

export interface TimelineTextRecallRequest extends Omit<EventTimelinePreviewRequest, 'event_label_column'> {
  text_column: string;
  search_term: string;
}

export class EventTimelineApiError extends Error {
  status: number;
  code?: string;

  constructor(status: number, message: string, code?: string) {
    super(message);
    this.name = 'EventTimelineApiError';
    this.status = status;
    this.code = code;
  }
}

function readErrorMessage(status: number, payload: Record<string, unknown>): string {
  const detail = payload.detail;
  if (typeof detail === 'string' && detail.trim()) {
    return detail;
  }
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const message = (detail as Record<string, unknown>).message;
    if (typeof message === 'string' && message.trim()) {
      return message;
    }
  }
  if (typeof payload.message === 'string' && payload.message.trim()) {
    return payload.message;
  }
  return `事件时序匹配失败（HTTP ${status}）`;
}

export async function previewEventTimeline(
  request: EventTimelinePreviewRequest,
  signal?: AbortSignal,
): Promise<EventTimelinePreview> {
  const params = new URLSearchParams({ project_id: request.project_id });
  const response = await authenticatedFetch(
    `${API_BASE_URL}/api/event-timelines/preview?${params.toString()}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(request),
      signal,
    },
  );
  const payload = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  if (!response.ok) {
    const detail = payload.detail;
    const detailCode =
      detail && typeof detail === 'object' && !Array.isArray(detail)
        ? (detail as Record<string, unknown>).code
        : undefined;
    const code =
      typeof payload.code === 'string'
        ? payload.code
        : typeof detailCode === 'string'
          ? detailCode
          : undefined;
    throw new EventTimelineApiError(response.status, readErrorMessage(response.status, payload), code);
  }
  return payload as unknown as EventTimelinePreview;
}


export async function recallTimelineText(
  request: TimelineTextRecallRequest,
  signal?: AbortSignal,
): Promise<TimelineTextRecall> {
  const params = new URLSearchParams({ project_id: request.project_id });
  const response = await authenticatedFetch(
    `${API_BASE_URL}/api/event-timelines/text-candidates?${params.toString()}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(request),
      signal,
    },
  );
  const payload = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  if (!response.ok) {
    const code = typeof payload.code === 'string' ? payload.code : undefined;
    throw new EventTimelineApiError(response.status, readErrorMessage(response.status, payload), code);
  }
  return payload as unknown as TimelineTextRecall;
}
