import { useEffect, useRef, useState } from 'react';
import { governanceAuditApi, type ChainVerification, type DisclosureScan, type GovernanceAuditPage } from '../../services/governanceAuditApi';

const eventTypes = [
  'raw_upload_locked', 'codebook_updated', 'cohort_adjudication_updated',
  'cohort_confirmed', 'dataset_rederived', 'table1_confirmed',
  'report_verified_or_exported',
];

const disclaimer = '应用层哈希链不等同于监管认证 21 CFR Part 11 电子签名或真实患者匿名化保证。';

export function GovernanceAuditDrawer({ isOpen, onClose, projectId }: {
  isOpen: boolean; onClose: () => void; projectId: string | null;
}) {
  if (!isOpen || !projectId) return null;
  return <GovernanceAuditDrawerBody key={projectId} projectId={projectId} onClose={onClose} />;
}

function GovernanceAuditDrawerBody({ projectId, onClose }: {
  projectId: string; onClose: () => void;
}) {
  const [page, setPage] = useState<GovernanceAuditPage | null>(null);
  const [eventType, setEventType] = useState('');
  const [assetId, setAssetId] = useState('');
  const [offset, setOffset] = useState(0);
  const [verification, setVerification] = useState<ChainVerification | null>(null);
  const [scanEnabled, setScanEnabled] = useState(false);
  const [k, setK] = useState(5);
  const [cellsJson, setCellsJson] = useState('[[3,8],[0,12]]');
  const [scan, setScan] = useState<DisclosureScan | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const mountedRef = useRef(false);
  const actionControllerRef = useRef<AbortController | null>(null);
  const actionEpochRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      actionEpochRef.current += 1;
      actionControllerRef.current?.abort();
      actionControllerRef.current = null;
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setError('');
    governanceAuditApi.list(projectId, { eventType, assetId, offset }, controller.signal)
      .then(result => {
        if (mountedRef.current && !controller.signal.aborted) {
          setPage(result);
          setError('');
        }
      }).catch(err => {
        if (mountedRef.current && !controller.signal.aborted) setError(String(err));
      });
    return () => controller.abort();
  }, [projectId, eventType, assetId, offset]);

  const beginAction = () => {
    actionControllerRef.current?.abort();
    const controller = new AbortController();
    actionControllerRef.current = controller;
    const epoch = ++actionEpochRef.current;
    setBusy(true);
    setError('');
    const isCurrent = () => mountedRef.current && !controller.signal.aborted && actionEpochRef.current === epoch;
    const finish = () => {
      if (isCurrent()) {
        actionControllerRef.current = null;
        setBusy(false);
      }
    };
    return { signal: controller.signal, isCurrent, finish };
  };

  const doVerify = async () => {
    const action = beginAction();
    try {
      const result = await governanceAuditApi.verify(projectId, action.signal);
      if (action.isCurrent()) setVerification(result);
    } catch (err) {
      if (action.isCurrent()) setError(String(err));
    } finally { action.finish(); }
  };
  const doExport = async () => {
    const action = beginAction();
    try {
      const blob = await governanceAuditApi.export(projectId, action.signal);
      if (!action.isCurrent()) return;
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url; anchor.download = `governance-audit-${projectId}.json`;
      anchor.click(); URL.revokeObjectURL(url);
    } catch (err) {
      if (action.isCurrent()) setError(String(err));
    } finally { action.finish(); }
  };
  const doScan = async () => {
    const action = beginAction();
    try {
      const parsed: unknown = JSON.parse(cellsJson);
      if (!Array.isArray(parsed) || !parsed.every(row => Array.isArray(row) && row.every(value => Number.isInteger(value) && value >= 0))) {
        throw new Error('仅接受非负整数计数矩阵。');
      }
      const result = await governanceAuditApi.scan(projectId, scanEnabled, k, parsed as number[][], action.signal);
      if (action.isCurrent()) setScan(result);
    } catch (err) {
      if (action.isCurrent()) setError(String(err));
    } finally { action.finish(); }
  };

  return <section aria-label="课题级数据治理审计轨迹" className="absolute inset-0 z-30 bg-background border-l border-border flex flex-col">
    <header className="p-4 border-b border-border flex items-center justify-between">
      <h2 className="font-semibold">数据治理审计轨迹</h2>
      <button type="button" onClick={onClose} aria-label="关闭数据治理审计">关闭</button>
    </header>
    <div className="p-4 overflow-y-auto space-y-4 text-sm">
      <p className="text-muted" role="note">{disclaimer}</p>
      <div className="flex gap-2">
        <button type="button" disabled={busy} onClick={doVerify}>验算哈希链</button>
        <button type="button" disabled={busy} onClick={doExport}>导出零自由文本摘要</button>
      </div>
      {verification && <p role="status">{verification.chain_valid ? '链完整' : `链断裂：${verification.first_broken_event_id}`} · 已检查 {verification.checked_events} 条</p>}
      <div className="space-y-2">
        <label>事件类型 <select aria-label="事件类型" value={eventType} onChange={event => { setEventType(event.target.value); setOffset(0); }}>
          <option value="">全部</option>{eventTypes.map(type => <option key={type} value={type}>{type}</option>)}
        </select></label>
        <label>资产 UUID <input aria-label="资产 UUID" value={assetId} onChange={event => { setAssetId(event.target.value); setOffset(0); }} /></label>
      </div>
      <ol aria-label="审计时间线" className="space-y-2">
        {page?.events.map(event => <li key={event.id} className="border border-border rounded p-2 break-all">
          <strong>#{event.sequence} {event.event_type}</strong><br />
          <time>{event.occurred_at}</time><br />
          资产：{event.asset_id ?? '—'}<br />SHA-256：{event.asset_sha256 ?? '—'}
        </li>)}
      </ol>
      <div className="flex gap-2 items-center">
        <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 50))}>上一页</button>
        <span>{page?.total ?? 0} 条</span>
        <button type="button" disabled={!page || offset + 50 >= page.total} onClick={() => setOffset(offset + 50)}>下一页</button>
      </div>
      <section className="border-t border-border pt-3 space-y-2" aria-label="小频数外发告警扫描">
        <h3 className="font-semibold">小频数外发告警扫描</h3>
        <label><input type="checkbox" checked={scanEnabled} onChange={event => { setScanEnabled(event.target.checked); setScan(null); }} /> 按需开启（默认关闭）</label>
        <label className="block">k 阈值 <input type="number" min={2} max={100} value={k} onChange={event => setK(Number(event.target.value))} disabled={!scanEnabled} /></label>
        <label className="block">汇总计数矩阵 <textarea value={cellsJson} onChange={event => setCellsJson(event.target.value)} disabled={!scanEnabled} /></label>
        <button type="button" disabled={!scanEnabled || busy} onClick={doScan}>只读扫描</button>
        {scan && <p role="status">告警 {scan.small_cell_warning_count} 格；位置：{JSON.stringify(scan.positions)}。不阻断分析流程。</p>}
      </section>
      {error && <p role="alert">{error}</p>}
    </div>
  </section>;
}
