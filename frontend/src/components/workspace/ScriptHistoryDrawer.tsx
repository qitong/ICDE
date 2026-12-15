import {
  AlertCircle,
  ArrowLeftRight,
  CheckCircle2,
  GitCommit,
  History,
  Loader2,
  Lock,
  RotateCcw,
  X,
} from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../../services/api';
import type {
  Script,
  ScriptRevisionDiffResponse,
  ScriptRevisionSummary,
} from '../../types';
import {
  formatDiffStatsSummary,
  formatRevisionChangeKindLabel,
  formatScriptRevisionBadge,
  formatShortSha256,
  ScriptScopedRequestGuard,
  selectDefaultDiffPair,
  sortRevisionsDesc,
} from '../../utils/scriptRevisions';
import type { ProjectEpochCoordinator } from '../../utils/workspaceState';
import { isAbortError } from '../../utils/workspaceState';

export interface ScriptHistoryDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  script: Script;
  projectId: string | null;
  coordinator: ProjectEpochCoordinator;
  refreshToken?: number;
  onRollbackSuccess: (updatedScript: Script) => void;
}

export function ScriptHistoryDrawer({
  isOpen,
  onClose,
  script,
  projectId,
  coordinator,
  refreshToken = 0,
  onRollbackSuccess,
}: ScriptHistoryDrawerProps) {
  const guardRef = useRef<ScriptScopedRequestGuard | null>(null);
  if (guardRef.current === null) {
    guardRef.current = new ScriptScopedRequestGuard(coordinator, projectId, script.id);
  }

  const [revisions, setRevisions] = useState<ScriptRevisionSummary[]>([]);
  const [listLoading, setListLoading] = useState(false);
  const [diffLoading, setDiffLoading] = useState(false);
  const [rollingBackRevision, setRollingBackRevision] = useState<number | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [rollbackNotice, setRollbackNotice] = useState<string | null>(null);
  const [fromRevision, setFromRevision] = useState<number | null>(null);
  const [toRevision, setToRevision] = useState<number | null>(null);
  const [diffData, setDiffData] = useState<ScriptRevisionDiffResponse | null>(null);

  // Reset all in-flight state whenever project or script switches
  useEffect(() => {
    const changed = guardRef.current?.setScope(projectId, script.id);
    if (changed) {
      setRevisions([]);
      setDiffData(null);
      setFromRevision(null);
      setToRevision(null);
      setListLoading(false);
      setDiffLoading(false);
      setRollingBackRevision(null);
      setErrorMessage(null);
      setRollbackNotice(null);
    }
  }, [projectId, script.id]);

  // Abort pending requests on unmount
  useEffect(() => {
    const guard = guardRef.current;
    return () => {
      guard?.abortAllSlots();
    };
  }, []);

  const loadDiff = useCallback(
    async (
      targetProjectId: string,
      targetScriptId: string,
      fromRev: number,
      toRev: number
    ) => {
      const guard = guardRef.current;
      if (!guard) return;
      const ticket = guard.begin('diff', targetProjectId, targetScriptId);
      setDiffLoading(true);
      try {
        const diff = await api.diffScriptRevisions(
          targetScriptId,
          fromRev,
          toRev,
          targetProjectId,
          ticket.signal
        );
        if (!ticket.isCurrent()) return;
        setDiffData(diff);
      } catch (err) {
        if (!ticket.isCurrent() || isAbortError(err)) return;
        setErrorMessage(
          err instanceof Error ? err.message : 'Failed to load line-level revision diff'
        );
      } finally {
        if (ticket.isCurrent()) {
          setDiffLoading(false);
        }
        ticket.release();
      }
    },
    []
  );

  const loadRevisions = useCallback(
    async (forceSelectLatestPair = false) => {
      if (!isOpen || !projectId || !script.id) return;
      const guard = guardRef.current;
      if (!guard) return;

      const ticket = guard.begin('list', projectId, script.id);
      setListLoading(true);
      setErrorMessage(null);
      try {
        const items = await api.listScriptRevisions(script.id, projectId, ticket.signal);
        if (!ticket.isCurrent()) return;

        const sorted = sortRevisionsDesc(items);
        setRevisions(sorted);

        const availableNums = new Set(sorted.map((r) => r.revision_number));
        const defaultPair = selectDefaultDiffPair(sorted);
        let nextFrom = fromRevision;
        let nextTo = toRevision;

        if (
          forceSelectLatestPair ||
          nextFrom === null ||
          nextTo === null ||
          !availableNums.has(nextFrom) ||
          !availableNums.has(nextTo)
        ) {
          nextFrom = defaultPair?.fromRevision ?? null;
          nextTo = defaultPair?.toRevision ?? null;
          setFromRevision(nextFrom);
          setToRevision(nextTo);
        }

        if (nextFrom !== null && nextTo !== null) {
          await loadDiff(projectId, script.id, nextFrom, nextTo);
        } else {
          setDiffData(null);
        }
      } catch (err) {
        if (!ticket.isCurrent() || isAbortError(err)) return;
        setErrorMessage(
          err instanceof Error ? err.message : 'Failed to load script revision history'
        );
      } finally {
        if (ticket.isCurrent()) {
          setListLoading(false);
        }
        ticket.release();
      }
    },
    [fromRevision, isOpen, loadDiff, projectId, script.id, toRevision]
  );

  useEffect(() => {
    if (isOpen && projectId && script.id) {
      void loadRevisions(true);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen, projectId, script.id, refreshToken]);

  const handlePairChange = (nextFrom: number, nextTo: number) => {
    setFromRevision(nextFrom);
    setToRevision(nextTo);
    if (projectId && script.id) {
      void loadDiff(projectId, script.id, nextFrom, nextTo);
    }
  };

  const handleRollback = async (targetRevNumber: number) => {
    if (!projectId || !script.id || rollingBackRevision !== null) return;
    const guard = guardRef.current;
    if (!guard) return;

    const ticket = guard.begin('rollback', projectId, script.id);
    setRollingBackRevision(targetRevNumber);
    setErrorMessage(null);
    setRollbackNotice(null);

    try {
      const response = await api.rollbackScriptRevision(
        script.id,
        targetRevNumber,
        projectId,
        ticket.signal
      );
      if (!ticket.isCurrent()) return;

      onRollbackSuccess(response.script);
      setRollbackNotice(
        `Appended v${response.revision_number} (rollback from v${response.source_revision_number})`
      );
      await loadRevisions(true);
    } catch (err) {
      if (!ticket.isCurrent() || isAbortError(err)) return;
      setErrorMessage(
        err instanceof Error ? err.message : `Failed to roll back to v${targetRevNumber}`
      );
    } finally {
      if (ticket.isCurrent()) {
        setRollingBackRevision(null);
      }
      ticket.release();
    }
  };

  const sortedAscendingForSelect = useMemo(
    () => [...revisions].sort((a, b) => a.revision_number - b.revision_number),
    [revisions]
  );

  if (!isOpen) {
    return null;
  }

  const formatTimestamp = (iso: string) => {
    const parsed = new Date(iso);
    if (Number.isNaN(parsed.getTime())) return iso;
    return parsed.toLocaleString('en-US', {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  };

  return (
    <aside
      data-testid="script-history-drawer"
      aria-label="Script Version History"
      className="w-[460px] max-w-full h-full border-l border-border bg-white flex flex-col flex-shrink-0 overflow-hidden shadow-sm"
    >
      {/* Drawer Header */}
      <div className="px-4 py-3 border-b border-border bg-surface flex items-center justify-between gap-2">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <History size={15} className="text-primary flex-shrink-0" />
            <h3 className="text-sm font-semibold text-foreground truncate">
              Version History · {script.name}.py
            </h3>
          </div>
          <p className="text-[11px] text-muted font-mono mt-0.5">
            Current:{' '}
            {formatScriptRevisionBadge(
              script.current_revision_number ?? script.version,
              script.code_sha256
            )}
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close Version History"
          className="p-1 text-muted hover:text-foreground hover:bg-gray-100 rounded"
        >
          <X size={16} />
        </button>
      </div>

      {/* Feedback banners */}
      {errorMessage && (
        <div
          role="alert"
          data-testid="script-history-error"
          className="mx-4 mt-3 px-3 py-2 rounded bg-red-50 border border-red-200 text-xs text-red-700 flex items-start gap-2"
        >
          <AlertCircle size={14} className="mt-0.5 flex-shrink-0" />
          <span className="flex-1">{errorMessage}</span>
        </div>
      )}
      {rollbackNotice && (
        <div
          data-testid="script-rollback-notice"
          className="mx-4 mt-3 px-3 py-2 rounded bg-emerald-50 border border-emerald-200 text-xs text-emerald-800 flex items-center gap-2"
        >
          <CheckCircle2 size={14} className="flex-shrink-0" />
          <span className="flex-1 font-medium">{rollbackNotice}</span>
        </div>
      )}

      {/* Immutable Revision Timeline */}
      <div className="px-4 py-3 border-b border-border max-h-56 overflow-y-auto">
        <div className="flex items-center justify-between mb-2">
          <span className="text-[11px] font-semibold uppercase tracking-wider text-muted">
            Immutable Revisions ({revisions.length})
          </span>
          {listLoading && (
            <span className="inline-flex items-center gap-1 text-[11px] text-muted">
              <Loader2 size={12} className="animate-spin" />
              Loading...
            </span>
          )}
        </div>

        {revisions.length === 0 && !listLoading ? (
          <p className="text-xs text-muted py-2">No revisions recorded yet.</p>
        ) : (
          <ul className="space-y-2">
            {revisions.map((rev) => {
              const isRollingThis = rollingBackRevision === rev.revision_number;
              const kindLabel = formatRevisionChangeKindLabel(
                rev.change_kind,
                rev.source_revision_number
              );
              return (
                <li
                  key={rev.id}
                  data-testid={`revision-item-v${rev.revision_number}`}
                  className={`p-2.5 rounded border text-xs ${
                    rev.is_current
                      ? 'border-primary/40 bg-primary/5'
                      : 'border-border bg-gray-50/70'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 flex-wrap">
                      <GitCommit size={13} className="text-primary flex-shrink-0" />
                      <span className="font-semibold font-mono text-foreground">
                        v{rev.revision_number}
                      </span>
                      <span className="px-1.5 py-0.5 rounded bg-gray-200/80 text-gray-700 text-[11px]">
                        {kindLabel}
                      </span>
                      {rev.is_current && (
                        <span className="px-1.5 py-0.5 rounded bg-primary text-white text-[10px] font-medium">
                          Current
                        </span>
                      )}
                    </div>

                    <button
                      type="button"
                      data-testid={`rollback-to-v${rev.revision_number}`}
                      aria-label={`Rollback to v${rev.revision_number}`}
                      disabled={rollingBackRevision !== null || listLoading}
                      onClick={() => {
                        void handleRollback(rev.revision_number);
                      }}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded border border-border bg-white hover:bg-gray-100 text-[11px] font-medium text-foreground disabled:opacity-50 disabled:cursor-not-allowed"
                      title={`Append new revision restoring code from v${rev.revision_number}`}
                    >
                      {isRollingThis ? (
                        <Loader2 size={11} className="animate-spin" />
                      ) : (
                        <RotateCcw size={11} />
                      )}
                      <span>{isRollingThis ? 'Rolling back...' : 'Rollback'}</span>
                    </button>
                  </div>

                  <div className="mt-1 flex items-center justify-between text-[11px] text-muted font-mono">
                    <span>sha256:{formatShortSha256(rev.code_sha256)}</span>
                    <span>
                      {rev.line_count} lines · {formatTimestamp(rev.created_at)}
                    </span>
                  </div>

                  {rev.locked_datasets.length > 0 && (
                    <div className="mt-1.5 flex flex-wrap gap-1">
                      {rev.locked_datasets.map((locked) => (
                        <span
                          key={locked.lineage_id}
                          data-testid={`locked-dataset-badge-v${rev.revision_number}-${locked.dataset_name}`}
                          className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-emerald-50 border border-emerald-200 text-emerald-800 text-[10px] font-mono"
                        >
                          <Lock size={10} />
                          <span>Locked: {locked.dataset_name}</span>
                        </span>
                      ))}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {/* Two-Revision Myers Line Diff Controls & Viewer */}
      <div className="flex-1 flex flex-col overflow-hidden">
        <div className="px-4 py-2.5 border-b border-border bg-gray-50 flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex items-center gap-1.5">
            <ArrowLeftRight size={13} className="text-muted" />
            <select
              aria-label="Diff From Revision"
              data-testid="diff-from-select"
              value={fromRevision ?? ''}
              disabled={sortedAscendingForSelect.length === 0 || diffLoading}
              onChange={(e) => {
                const nextFrom = Number(e.target.value);
                if (Number.isFinite(nextFrom) && toRevision !== null) {
                  handlePairChange(nextFrom, toRevision);
                }
              }}
              className="h-7 px-2 rounded border border-border bg-white font-mono text-xs"
            >
              {sortedAscendingForSelect.map((r) => (
                <option key={`from-${r.revision_number}`} value={r.revision_number}>
                  v{r.revision_number} ({r.change_kind})
                </option>
              ))}
            </select>
            <span className="text-muted">→</span>
            <select
              aria-label="Diff To Revision"
              data-testid="diff-to-select"
              value={toRevision ?? ''}
              disabled={sortedAscendingForSelect.length === 0 || diffLoading}
              onChange={(e) => {
                const nextTo = Number(e.target.value);
                if (Number.isFinite(nextTo) && fromRevision !== null) {
                  handlePairChange(fromRevision, nextTo);
                }
              }}
              className="h-7 px-2 rounded border border-border bg-white font-mono text-xs"
            >
              {sortedAscendingForSelect.map((r) => (
                <option key={`to-${r.revision_number}`} value={r.revision_number}>
                  v{r.revision_number} ({r.change_kind})
                </option>
              ))}
            </select>
          </div>

          {diffData && (
            <span
              data-testid="diff-stats-summary"
              className="font-mono text-[11px] px-2 py-0.5 rounded bg-white border border-border text-foreground"
            >
              {formatDiffStatsSummary(diffData)}
            </span>
          )}
        </div>

        <div className="flex-1 overflow-auto bg-white font-mono text-xs">
          {diffLoading ? (
            <div className="p-6 flex items-center justify-center gap-2 text-muted text-xs">
              <Loader2 size={14} className="animate-spin" />
              <span>Computing line-level diff...</span>
            </div>
          ) : !diffData ? (
            <div className="p-6 text-center text-muted text-xs">
              Select two revisions above to inspect line-by-line changes.
            </div>
          ) : diffData.lines.length === 0 ? (
            <div className="p-6 text-center text-muted text-xs">Both revisions are empty.</div>
          ) : (
            <div data-testid="diff-lines-table" className="divide-y divide-gray-100">
              {diffData.lines.map((line, idx) => {
                const rowClass =
                  line.tag === 'insert'
                    ? 'bg-green-50 text-green-900'
                    : line.tag === 'delete'
                    ? 'bg-red-50 text-red-900'
                    : 'bg-white text-gray-700';
                const prefix =
                  line.tag === 'insert' ? '+' : line.tag === 'delete' ? '-' : ' ';
                return (
                  <div
                    key={`${idx}-${line.tag}-${line.old_line_no ?? 'n'}-${line.new_line_no ?? 'n'}`}
                    data-testid={`diff-line-${idx}`}
                    data-diff-tag={line.tag}
                    className={`flex items-stretch leading-5 ${rowClass}`}
                  >
                    <span className="w-9 px-1.5 text-right text-[10px] text-gray-400 select-none border-r border-gray-200/80 flex-shrink-0">
                      {line.old_line_no ?? ''}
                    </span>
                    <span className="w-9 px-1.5 text-right text-[10px] text-gray-400 select-none border-r border-gray-200/80 flex-shrink-0">
                      {line.new_line_no ?? ''}
                    </span>
                    <span className="w-5 text-center font-semibold select-none flex-shrink-0">
                      {prefix}
                    </span>
                    <pre className="flex-1 pr-3 whitespace-pre overflow-x-auto">
                      {line.content}
                      {line.line_ending === 'none' && (
                        <span
                          data-testid="diff-no-eof-newline-badge"
                          className="ml-2 px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 text-[10px] font-sans"
                        >
                          \ No newline at end of file
                        </span>
                      )}
                      {line.line_ending === 'crlf' && (
                        <span className="ml-2 px-1 py-0.5 rounded bg-gray-200 text-gray-700 text-[10px] font-sans">
                          CRLF
                        </span>
                      )}
                    </pre>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </aside>
  );
}
