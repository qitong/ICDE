import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, expect, it, vi } from 'vitest';
import { MainWorkspace } from '../src/components/layout/MainWorkspace';
import { ArsSpecPanel } from '../src/components/workspace/ArsSpecPanel';
import { arsApi, ARS_SHELL_MAX_BYTES, type ArsSource } from '../src/services/arsApi';
import { getTable1Result } from '../src/services/table1Api';
import type { Table1Request } from '../src/types/table1Result';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;
const fetchApi = vi.hoisted(() => vi.fn());
vi.mock('../src/utils/clientAuth', () => ({ authenticatedFetch: fetchApi }));
vi.mock('../src/components/workspace/Canvas', () => ({ Canvas: () => null }));
vi.mock('../src/components/workspace/TabBar', () => ({ TabBar: () => null }));
vi.mock('../src/components/workspace/ExportBar', () => ({ ExportBar: () => null }));

const source: ArsSource = { source_kind: 'verified_report', report_id: 'SYN-R', revision: 2 };
const project = 'SYN A';
const packet = { reporting_event: { id: 'RE_SYN_TABLE1' }, sidecar: { schema_version: 'icde.ars_sidecar.v1' } };
let root: Root | null = null;

afterEach(async () => {
  if (root) await act(async () => root?.unmount());
  root = null;
  document.body.replaceChildren();
  fetchApi.mockReset();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

async function mount(view: React.ReactNode) {
  const host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
  await act(async () => root?.render(view));
  return host;
}

async function click(host: HTMLElement, label: string) {
  await act(async () => [...host.querySelectorAll('button')].find(button => button.textContent === label)!.click());
}

async function selectShell(host: HTMLElement, file: Pick<File, 'size' | 'arrayBuffer'>) {
  const input = host.querySelector<HTMLInputElement>('input[type="file"]')!;
  Object.defineProperty(input, 'files', { configurable: true, value: [file] });
  await act(async () => input.dispatchEvent(new Event('change', { bubbles: true })));
}

it('previews and downloads independent ARS files, then posts the selected shell under the same scope', async () => {
  vi.useFakeTimers();
  const createObjectURL = vi.fn(() => 'blob:SYN');
  const revokeObjectURL = vi.fn();
  vi.stubGlobal('URL', Object.assign(class extends URL {}, { createObjectURL, revokeObjectURL }));
  const filenames: string[] = [];
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    filenames.push(this.download);
  });
  fetchApi.mockImplementation(async () => Response.json(packet));
  const host = await mount(<ArsSpecPanel projectId={project} source={source} />);
  await click(host, '预览 CDISC ARS v1.0 规范包');
  expect([...host.querySelectorAll('summary')].map(item => item.textContent)).toEqual(
    expect.arrayContaining(['ReportingEvent', 'ICDE Sidecar']),
  );
  await click(host, '下载 ARS JSON');
  await click(host, '下载 Sidecar JSON');
  expect(filenames).toEqual(['ars_reporting_event.json', 'icde_ars_sidecar.json']);
  expect(createObjectURL).toHaveBeenCalledTimes(2);
  expect(fetchApi).toHaveBeenCalledTimes(3);
  expect(fetchApi).toHaveBeenLastCalledWith('/api/projects/SYN%20A/ars/export',
    expect.objectContaining({ body: JSON.stringify(source) }));
  vi.runOnlyPendingTimers();
  expect(revokeObjectURL).toHaveBeenCalledTimes(2);

  const shell = '{"id":"SYN-SHELL"}';
  const bytes = new TextEncoder().encode(shell);
  await selectShell(host, { size: bytes.length, arrayBuffer: async () => bytes.buffer });
  fetchApi.mockResolvedValueOnce(Response.json({
    counts: { matched: 0, method_mismatch: 1, missing_analysis: 1 },
    rows: [{ shell_position: 1, variable: 'AGE', expected_method: 'mann_whitney_u',
      actual_method: 'welch_t', status: 'method_mismatch' }],
  }));
  await click(host, '对照 SAP 壳');
  expect(fetchApi).toHaveBeenLastCalledWith('/api/projects/SYN%20A/ars/compare-shell',
    expect.objectContaining({ body: JSON.stringify({ source, shell_json: shell }) }));
  expect(host.textContent).toContain('AGE · 方法不一致');
  expect(host.textContent).toContain('当前方法 welch_t');
});

it('rejects oversized or non-UTF-8 shells locally and aborts pending work on unmount', async () => {
  const host = await mount(<ArsSpecPanel projectId={project} source={source} />);
  const read = vi.fn();
  await selectShell(host, { size: ARS_SHELL_MAX_BYTES + 1, arrayBuffer: read });
  await click(host, '对照 SAP 壳');
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('超过 5 MiB');
  expect(read).not.toHaveBeenCalled();
  await selectShell(host, { size: 1, arrayBuffer: async () => Uint8Array.of(255).buffer });
  await click(host, '对照 SAP 壳');
  expect(host.querySelector('[role="alert"]')?.textContent).toBeTruthy();
  expect(fetchApi).not.toHaveBeenCalled();

  let complete!: (response: Response) => void;
  fetchApi.mockImplementationOnce(() => new Promise<Response>(resolve => { complete = resolve; }));
  await click(host, '预览 CDISC ARS v1.0 规范包');
  const signal = fetchApi.mock.calls[0][1].signal as AbortSignal;
  expect(signal.aborted).toBe(false);
  await act(async () => root?.unmount());
  root = null;
  expect(signal.aborted).toBe(true);
  await act(async () => complete(Response.json(packet)));
  expect(host.childElementCount).toBe(0);
});

it.each([[404, '当前课题'], [409, '尚未确认'], [422, '不符合 CDISC ARS']])(
  'maps ARS HTTP %i to the scoped client error', async (status, message) => {
    fetchApi.mockResolvedValueOnce(new Response(null, { status }));
    await expect(arsApi.export(project, source, new AbortController().signal)).rejects.toThrow(message);
  },
);

it('opts into the F08 source headers when requested and leaves ordinary Table 1 requests unchanged', async () => {
  const table: Table1Request = { project_id: project, dataset_id: 'SYN D', file_id: 'SYN-F',
    study_design: 'RCT', group_column: 'ARM', variables: [] };
  const callback = vi.fn();
  fetchApi.mockResolvedValueOnce(Response.json({ result_id: 'SYN-F08' }, { headers: {
    'X-ARS-Cohort-Draft': 'SYN-DRAFT', 'X-ARS-Cohort-Snapshot': 'sha256:SYN-SNAPSHOT',
  } }));
  await getTable1Result(table, undefined, callback);
  expect(fetchApi.mock.calls[0][0]).toBe('/api/datasets/SYN%20D/table1-results?ars_context=true');
  expect(callback).toHaveBeenCalledWith({ draftId: 'SYN-DRAFT', snapshotId: 'sha256:SYN-SNAPSHOT' });
  fetchApi.mockResolvedValueOnce(Response.json({ result_id: 'SYN-F08' }));
  await getTable1Result(table);
  expect(fetchApi.mock.calls[1][0]).toBe('/api/datasets/SYN%20D/table1-results');
});

it('lets the main flex item shrink so wide previews scroll within their viewport', async () => {
  const host = await mount(<MainWorkspace />);
  expect(host.querySelector('main')?.classList.contains('min-w-0')).toBe(true);
});
