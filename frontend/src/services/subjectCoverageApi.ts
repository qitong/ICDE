import { authenticatedFetch } from '../utils/clientAuth';

export interface CoverageSelection {
  dataset_id: string;
  file_id: string;
  key_column: string;
}

export interface SubjectCoverageRequest {
  project_id: string;
  study_name: string;
  version_name: string;
  anchor: CoverageSelection;
  tables: CoverageSelection[];
}

export interface CoverageTableCounts extends CoverageSelection {
  dataset_name: string;
  file_name: string;
  is_stale: boolean;
  row_count: number;
  unique_key_count: number;
  matched_count: number;
  anchor_missing_count: number;
  table_only_count: number;
  empty_key_row_count: number;
  duplicate_extra_row_count: number;
  coverage_numerator: number;
  coverage_denominator: number;
}

export interface SubjectCoverageResponse {
  project_id: string;
  study_name: string;
  version_name: string;
  read_only: true;
  anchor: CoverageTableCounts;
  tables: CoverageTableCounts[];
  common_coverage_count: number;
  common_coverage_denominator: number;
}

export async function previewSubjectCoverage(
  payload: SubjectCoverageRequest,
  signal?: AbortSignal
): Promise<SubjectCoverageResponse> {
  const base = ((import.meta.env.VITE_API_BASE_URL as string | undefined) ?? '').replace(/\/$/, '');
  const response = await authenticatedFetch(
    `${base}/api/datasets/subject-coverage/preview?project_id=${encodeURIComponent(payload.project_id)}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal,
    }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => ({})) as Record<string, unknown>;
    const detail = body.detail;
    const message = typeof body.message === 'string' ? body.message
      : typeof detail === 'string' ? detail
      : `HTTP ${response.status}`;
    throw new Error(message);
  }
  return response.json() as Promise<SubjectCoverageResponse>;
}

/** A canceled or superseded request can never publish a result. */
export class SubjectCoverageRequestGuard {
  private generation = 0;
  private controller: AbortController | null = null;

  invalidate(): void {
    this.generation += 1;
    this.controller?.abort();
    this.controller = null;
  }

  begin(): { signal: AbortSignal; isCurrent: () => boolean } {
    this.invalidate();
    const generation = this.generation;
    const controller = new AbortController();
    this.controller = controller;
    return {
      signal: controller.signal,
      isCurrent: () => generation === this.generation && !controller.signal.aborted,
    };
  }
}
