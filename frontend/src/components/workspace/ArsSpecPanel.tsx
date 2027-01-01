import { useEffect, useRef, useState } from 'react';
import { arsApi, ARS_SHELL_MAX_BYTES } from '../../services/arsApi';
import type { ArsComparison, ArsPackage, ArsSource } from '../../services/arsApi';

const statusLabel = { matched: '匹配', method_mismatch: '方法不一致', missing_analysis: '缺少分析' };

function JsonBranch({ name, value }: { name: string; value: unknown }) {
  const [open, setOpen] = useState(false);
  if (value === null || typeof value !== 'object') {
    return <div className="break-all"><span className="font-medium">{name}</span> · {String(value)}</div>;
  }
  return <details onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer">{name}</summary>
    {open && <div className="ml-3 border-l pl-3">
      {Object.entries(value).map(([key, child]) => <JsonBranch key={key} name={key} value={child} />)}
    </div>}
  </details>;
}

const files = { reporting_event: 'ars_reporting_event.json', sidecar: 'icde_ars_sidecar.json' };
type PackagePart = keyof typeof files;

function saveJson(name: string, value: unknown) {
  const blob = new Blob([JSON.stringify(value, null, 2) + '\n'], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = name;
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function ArsSpecPanel({ projectId, source }: { projectId: string; source: ArsSource }) {
  const [data, setData] = useState<ArsPackage | null>(null);
  const [comparison, setComparison] = useState<ArsComparison | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const operation = useRef<AbortController | null>(null);
  useEffect(() => () => operation.current?.abort(), []);

  async function run(action: (signal: AbortSignal) => Promise<void>) {
    operation.current?.abort();
    const controller = new AbortController();
    operation.current = controller;
    setBusy(true);
    setError('');
    try {
      await action(controller.signal);
    } catch (cause) {
      if (!controller.signal.aborted) {
        setData(null);
        setComparison(null);
        setError(cause instanceof Error ? cause.message : 'ARS 请求失败');
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  function loadPackage(download?: PackagePart) {
    return run(async signal => {
      const result = await arsApi.export(projectId, source, signal);
      if (signal.aborted) return;
      setData(result);
      if (download) saveJson(files[download], result[download]);
    });
  }

  function compare() {
    if (!file) return;
    setComparison(null);
    return run(async signal => {
      if (file.size > ARS_SHELL_MAX_BYTES) throw new Error('SAP 壳超过 5 MiB。');
      const shell = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer());
      if (signal.aborted) return;
      const result = await arsApi.compare(projectId, source, shell, signal);
      if (!signal.aborted) setComparison(result);
    });
  }

  return <section aria-label="CDISC ARS v1.0" className="rounded border p-3 space-y-3 text-sm">
    <div className="flex flex-wrap gap-2">
      <button type="button" className="border rounded px-2 py-1" disabled={busy}
        onClick={() => void loadPackage()}>预览 CDISC ARS v1.0 规范包</button>
      <button type="button" className="border rounded px-2 py-1" disabled={busy}
        onClick={() => void loadPackage('reporting_event')}>下载 ARS JSON</button>
      <button type="button" className="border rounded px-2 py-1" disabled={busy}
        onClick={() => void loadPackage('sidecar')}>下载 Sidecar JSON</button>
    </div>
    {data && <div className="grid gap-3 md:grid-cols-2">
      <JsonBranch name="ReportingEvent" value={data.reporting_event} />
      <JsonBranch name="ICDE Sidecar" value={data.sidecar} />
    </div>}
    <details>
      <summary className="cursor-pointer font-medium">SAP TLF 壳只读对照核验</summary>
      <div className="mt-2 space-y-2">
        <label className="block">SAP 壳 JSON
          <input type="file" accept=".json,application/json" className="ml-2" disabled={busy}
            onChange={event => { setFile(event.target.files?.[0] ?? null); setComparison(null); }} />
        </label>
        <button type="button" className="border rounded px-2 py-1" disabled={!file || busy}
          onClick={() => void compare()}>对照 SAP 壳</button>
        {comparison && <>
          <p role="status">{Object.entries(comparison.counts).map(([status, count]) =>
            `${statusLabel[status as keyof typeof statusLabel]} ${count}`).join(' · ')}</p>
          <ul className="list-disc pl-5">
            {comparison.rows.map(row => <li key={row.shell_position}>
              {row.variable || `壳分析 ${row.shell_position}`} · {statusLabel[row.status]}
              {row.status === 'method_mismatch' &&
                ` · 壳方法 ${row.expected_method || '外部方法'} · 当前方法 ${row.actual_method}`}
            </li>)}
          </ul>
        </>}
      </div>
    </details>
    {busy && <p role="status">正在核对来源…</p>}
    {error && <p role="alert" className="text-red-700">{error}</p>}
  </section>;
}
