import { authenticatedFetch } from '../utils/clientAuth';

const base = ((import.meta.env.VITE_API_BASE_URL as string | undefined) ?? '').replace(/\/$/, '');
const path = (projectId: string) => `${base}/api/projects/${encodeURIComponent(projectId)}/governance-audit`;

export interface GovernanceAuditEvent {
  id: string; project_id: string; sequence: number; event_type: string;
  asset_id: string | null; asset_sha256: string | null; occurred_at: string;
  prev_hash: string; event_hash: string;
}
export interface GovernanceAuditPage {
  events: GovernanceAuditEvent[]; total: number; offset: number; limit: number; disclaimer: string;
}
export interface ChainVerification {
  chain_valid: boolean; checked_events: number; first_broken_event_id: string | null;
}
export interface DisclosureScan {
  enabled: boolean; k: number; small_cell_warning_count: number;
  positions: number[][]; examined_count_cells: number;
}

async function checked(response: Response) {
  if (!response.ok) throw new Error(`审计请求失败 (${response.status})`);
  return response;
}

export const governanceAuditApi = {
  list: async (projectId: string, filter: { eventType?: string; assetId?: string; offset?: number }, signal?: AbortSignal): Promise<GovernanceAuditPage> => {
    const params = new URLSearchParams({ offset: String(filter.offset ?? 0), limit: '50' });
    if (filter.eventType) params.set('event_type', filter.eventType);
    if (filter.assetId) params.set('asset_id', filter.assetId);
    return (await checked(await authenticatedFetch(`${path(projectId)}?${params}`, { signal, cache: 'no-store' }))).json();
  },
  verify: async (projectId: string, signal?: AbortSignal): Promise<ChainVerification> =>
    (await checked(await authenticatedFetch(`${path(projectId)}/verify`, { signal, cache: 'no-store' }))).json(),
  export: async (projectId: string, signal?: AbortSignal): Promise<Blob> =>
    (await checked(await authenticatedFetch(`${path(projectId)}/export`, { signal, cache: 'no-store' }))).blob(),
  scan: async (projectId: string, enabled: boolean, k: number, cells: number[][], signal?: AbortSignal): Promise<DisclosureScan> =>
    (await checked(await authenticatedFetch(`${path(projectId)}/disclosure-scan`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled, k, cells }), signal,
    }))).json(),
};
