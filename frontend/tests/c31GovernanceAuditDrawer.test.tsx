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
    expect(api.scan).toHaveBeenCalledWith('SYN-P', true, 5, [[3, 8], [0, 12]], expect.any(AbortSignal));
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
    expect(api.export).toHaveBeenCalledWith('SYN-P', expect.any(AbortSignal));
    expect(createObjectURL).toHaveBeenCalledOnce();
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:SYN-AUDIT');
    click.mockRestore(); vi.unstubAllGlobals();
    await act(async () => root.unmount());
  });

  it('aborts late verify, scan and export on project switch and resets scan inputs', async () => {
    const emptyPage = { total: 0, offset: 0, limit: 50, disclaimer: 'SYN', events: [] };
    api.list.mockResolvedValue(emptyPage);
    let resolveVerify!: (value: unknown) => void;
    let resolveScan!: (value: unknown) => void;
    let resolveExport!: (value: Blob) => void;
    api.verify.mockImplementationOnce(() => new Promise(resolve => { resolveVerify = resolve; }));
    api.scan.mockImplementationOnce(() => new Promise(resolve => { resolveScan = resolve; }));
    api.export.mockImplementationOnce(() => new Promise(resolve => { resolveExport = resolve; }));
    const createObjectURL = vi.fn(() => 'blob:SYN-OLD');
    vi.stubGlobal('URL', { ...URL, createObjectURL, revokeObjectURL: vi.fn() });
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    const render = async (projectId: string) => act(async () => root.render(
      <GovernanceAuditDrawer isOpen onClose={() => {}} projectId={projectId} />));
    const button = (label: string) => [...host.querySelectorAll('button')]
      .find(item => item.textContent === label)!;

    await render('SYN-A');
    await act(async () => button('验算哈希链').click());
    const verifySignal = api.verify.mock.calls.at(-1)![1] as AbortSignal;
    await render('SYN-B');
    expect(verifySignal.aborted).toBe(true);
    await act(async () => resolveVerify({ chain_valid: false, checked_events: 99,
      first_broken_event_id: 'SYN-BROKEN-FROM-A' }));
    expect(host.textContent).not.toContain('SYN-BROKEN-FROM-A');

    await render('SYN-A');
    await act(async () => (host.querySelector('input[type="checkbox"]') as HTMLInputElement).click());
    const number = host.querySelector('input[type="number"]') as HTMLInputElement;
    const textarea = host.querySelector('textarea') as HTMLTextAreaElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(number, '7');
      number.dispatchEvent(new Event('input', { bubbles: true }));
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(textarea, '[[1,2],[3,4]]');
      textarea.dispatchEvent(new Event('input', { bubbles: true }));
    });
    expect(number.value).toBe('7');
    expect(textarea.value).toBe('[[1,2],[3,4]]');
    await act(async () => button('只读扫描').click());
    expect(api.scan).toHaveBeenCalledWith('SYN-A', true, 7, [[1, 2], [3, 4]], expect.any(AbortSignal));
    const scanSignal = api.scan.mock.calls.at(-1)![4] as AbortSignal;
    await render('SYN-B');
    expect(scanSignal.aborted).toBe(true);
    expect((host.querySelector('input[type="number"]') as HTMLInputElement).value).toBe('5');
    expect((host.querySelector('textarea') as HTMLTextAreaElement).value).toBe('[[3,8],[0,12]]');
    expect((host.querySelector('input[type="checkbox"]') as HTMLInputElement).checked).toBe(false);
    await act(async () => resolveScan({ enabled: true, k: 7,
      small_cell_warning_count: 7, positions: [[0]], examined_count_cells: 1 }));
    expect(host.textContent).not.toContain('告警 7 格');

    await render('SYN-A');
    await act(async () => button('导出零自由文本摘要').click());
    const exportSignal = api.export.mock.calls.at(-1)![1] as AbortSignal;
    await render('SYN-B');
    expect(exportSignal.aborted).toBe(true);
    await act(async () => resolveExport(new Blob(['SYN-OLD-EXPORT'])));
    expect(createObjectURL).not.toHaveBeenCalled();
    expect(click).not.toHaveBeenCalled();
    expect(host.textContent).not.toContain('SYN-OLD-EXPORT');
    click.mockRestore(); vi.unstubAllGlobals();
    await act(async () => root.unmount());
  });

  it('starts the new project list without old asset filters and clears stale list errors', async () => {
    const emptyPage = { total: 0, offset: 0, limit: 50, disclaimer: 'SYN', events: [] };
    api.list.mockImplementation((projectId: string, filter: { assetId: string }) =>
      projectId === 'SYN-A' && !filter.assetId
        ? Promise.reject(new Error('SYN-LIST-FAIL')) : Promise.resolve(emptyPage));
    const host = document.createElement('div'); document.body.append(host);
    const root = createRoot(host);
    await act(async () => root.render(<GovernanceAuditDrawer isOpen onClose={() => {}} projectId="SYN-A" />));
    expect(host.querySelector('[role="alert"]')?.textContent).toContain('SYN-LIST-FAIL');
    const assetInput = host.querySelector('input[aria-label="资产 UUID"]') as HTMLInputElement;
    const oldAsset = '11111111-1111-4111-8111-111111111111';
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(assetInput, oldAsset);
      assetInput.dispatchEvent(new Event('input', { bubbles: true }));
    });
    expect(api.list).toHaveBeenLastCalledWith('SYN-A',
      { eventType: '', assetId: oldAsset, offset: 0 }, expect.any(AbortSignal));
    expect(host.querySelector('[role="alert"]')).toBeNull();
    await act(async () => root.render(<GovernanceAuditDrawer isOpen onClose={() => {}} projectId="SYN-B" />));
    const newCalls = api.list.mock.calls.filter(call => call[0] === 'SYN-B');
    expect(newCalls).toHaveLength(1);
    expect(newCalls[0][1]).toEqual({ eventType: '', assetId: '', offset: 0 });
    expect((host.querySelector('input[aria-label="资产 UUID"]') as HTMLInputElement).value).toBe('');
    expect(host.querySelector('[role="alert"]')).toBeNull();
    await act(async () => root.unmount());
  });
});
