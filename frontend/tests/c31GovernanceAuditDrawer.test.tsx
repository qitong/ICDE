import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { GovernanceAuditDrawer } from '../src/components/workspace/GovernanceAuditDrawer';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const api = vi.hoisted(() => ({ list: vi.fn(), verify: vi.fn(), export: vi.fn(), scan: vi.fn() }));
vi.mock('../src/services/governanceAuditApi', () => ({ governanceAuditApi: api }));

afterEach(() => { document.body.innerHTML = ''; vi.clearAllMocks(); });

describe('C31 governance audit drawer', () => {
  it('shows read-only timeline, verifies chain and keeps scanning off until enabled', async () => {
    api.list.mockResolvedValue({ total: 1, offset: 0, limit: 50, disclaimer: 'SYN', events: [{
      id: 'SYN-EVENT', project_id: 'SYN-P', sequence: 1, event_type: 'raw_upload_locked',
      asset_id: 'SYN-ASSET', asset_sha256: 'a'.repeat(64), occurred_at: '2026-12-26T00:00:00Z',
      prev_hash: '0'.repeat(64), event_hash: 'b'.repeat(64),
    }] });
    api.verify.mockResolvedValue({ chain_valid: true, checked_events: 1, first_broken_event_id: null });
    api.scan.mockResolvedValue({ enabled: true, k: 5, small_cell_warning_count: 1,
      positions: [[0, 0]], examined_count_cells: 4 });
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<GovernanceAuditDrawer isOpen onClose={() => {}} projectId="SYN-P" />));
    expect(host.textContent).toContain('raw_upload_locked');
    expect(host.textContent).toContain('21 CFR Part 11');
    const buttons = [...host.querySelectorAll('button')];
    const scanButton = buttons.find(button => button.textContent === '只读扫描')!;
    expect(scanButton.disabled).toBe(true);
    expect(api.scan).not.toHaveBeenCalled();
    await act(async () => buttons.find(button => button.textContent === '验算哈希链')!.click());
    expect(host.textContent).toContain('链完整');
    await act(async () => { (host.querySelector('input[type="checkbox"]') as HTMLInputElement).click(); });
    await act(async () => scanButton.click());
    expect(api.scan).toHaveBeenCalledWith('SYN-P', true, 5, [[3, 8], [0, 12]]);
    expect(host.textContent).toContain('告警 1 格');
    await act(async () => root.unmount());
  });

  it('does not load audit data while closed and clears state on project change', async () => {
    api.list.mockResolvedValue({ total: 0, offset: 0, limit: 50, disclaimer: 'SYN', events: [] });
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<GovernanceAuditDrawer isOpen={false} onClose={() => {}} projectId="SYN-A" />));
    expect(api.list).not.toHaveBeenCalled();
    await act(async () => root.render(<GovernanceAuditDrawer isOpen onClose={() => {}} projectId="SYN-B" />));
    expect(api.list).toHaveBeenCalledWith('SYN-B', expect.anything(), expect.any(AbortSignal));
    expect((host.querySelector('input[type="checkbox"]') as HTMLInputElement).checked).toBe(false);
    await act(async () => root.unmount());
  });

  it('filters by closed event type and downloads the server scrubbed export', async () => {
    api.list.mockResolvedValue({ total: 0, offset: 0, limit: 50, disclaimer: 'SYN', events: [] });
    api.export.mockResolvedValue(new Blob(['{"events":[]}'], { type: 'application/json' }));
    const createObjectURL = vi.fn(() => 'blob:SYN-AUDIT');
    const revokeObjectURL = vi.fn();
    vi.stubGlobal('URL', { ...URL, createObjectURL, revokeObjectURL });
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<GovernanceAuditDrawer isOpen onClose={() => {}} projectId="SYN-P" />));
    await act(async () => {
      const select = host.querySelector('select')!;
      select.value = 'table1_confirmed';
      select.dispatchEvent(new Event('change', { bubbles: true }));
    });
    expect(api.list).toHaveBeenLastCalledWith('SYN-P', {
      eventType: 'table1_confirmed', assetId: '', offset: 0,
    }, expect.any(AbortSignal));
    await act(async () => [...host.querySelectorAll('button')]
      .find(button => button.textContent === '导出零自由文本摘要')!.click());
    expect(api.export).toHaveBeenCalledWith('SYN-P');
    expect(createObjectURL).toHaveBeenCalledOnce();
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:SYN-AUDIT');
    click.mockRestore(); vi.unstubAllGlobals();
    await act(async () => root.unmount());
  });
});
