import { ArrowLeftRight, Loader2, X } from 'lucide-react';
import type { CohortDraftCompareResponse, CohortDraftSummary } from '../../types';

interface CohortComparePanelProps {
  drafts: CohortDraftSummary[];
  v1Id: string;
  v2Id: string;
  comparing: boolean;
  compareResult: CohortDraftCompareResponse | null;
  onChangeV1: (id: string) => void;
  onChangeV2: (id: string) => void;
  onRunCompare: () => void;
  onClose: () => void;
}

export function CohortComparePanel({
  drafts,
  v1Id,
  v2Id,
  comparing,
  compareResult,
  onChangeV1,
  onChangeV2,
  onRunCompare,
  onClose,
}: CohortComparePanelProps) {
  const formatDelta = (delta: number | null | undefined) => {
    if (delta === null || delta === undefined) return '—';
    if (delta > 0) return `+${delta}`;
    return String(delta);
  };

  return (
    <div
      data-testid="cohort-compare-panel"
      className="rounded-lg border border-border bg-white p-4 space-y-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-border">
        <div className="flex items-center gap-2">
          <ArrowLeftRight size={16} className="text-primary" />
          <h3 className="text-sm font-semibold text-foreground">
            多版入排草案并排差异对比 (Draft v1 ↔ Draft v2)
          </h3>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="p-1 rounded text-muted hover:text-foreground hover:bg-surface"
          aria-label="关闭对比面板"
        >
          <X size={16} />
        </button>
      </div>

      {/* Draft v1 & Draft v2 Selectors */}
      <div className="flex flex-wrap items-end gap-3">
        <div className="flex-1 min-w-[180px]">
          <label className="block text-xs font-medium text-muted mb-1">基准草案 (Draft v1)</label>
          <select
            value={v1Id}
            onChange={(e) => onChangeV1(e.target.value)}
            data-testid="compare-v1-select"
            className="w-full h-8 px-2.5 rounded border border-border text-xs bg-white"
          >
            <option value="">选择基准草案...</option>
            {drafts.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name} ({d.step_count} 步)
              </option>
            ))}
          </select>
        </div>

        <div className="flex-1 min-w-[180px]">
          <label className="block text-xs font-medium text-muted mb-1">对比草案 (Draft v2)</label>
          <select
            value={v2Id}
            onChange={(e) => onChangeV2(e.target.value)}
            data-testid="compare-v2-select"
            className="w-full h-8 px-2.5 rounded border border-border text-xs bg-white"
          >
            <option value="">选择对比草案...</option>
            {drafts.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name} ({d.step_count} 步)
              </option>
            ))}
          </select>
        </div>

        <button
          type="button"
          onClick={onRunCompare}
          disabled={!v1Id || !v2Id || comparing}
          data-testid="run-compare-btn"
          className="h-8 px-3.5 rounded bg-foreground text-white text-xs font-semibold hover:opacity-90 disabled:opacity-40 inline-flex items-center gap-1.5 cursor-pointer"
        >
          {comparing ? <Loader2 size={13} className="animate-spin" /> : <ArrowLeftRight size={13} />}
          <span>执行对比</span>
        </button>
      </div>

      {compareResult && (
        <div className="space-y-4 pt-2">
          {/* KPI Summary Grid */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 tabular-nums">
            <div className="rounded border border-border bg-surface p-2.5">
              <div className="text-[11px] text-muted">最终入选 N_final</div>
              <div className="text-sm font-bold text-foreground mt-0.5">
                {compareResult.v1_consort.n_final} → {compareResult.v2_consort.n_final}{' '}
                <span className="text-xs text-emerald-700">
                  ({formatDelta(compareResult.delta_final_count)})
                </span>
              </div>
            </div>

            <div className="rounded border border-border bg-surface p-2.5">
              <div className="text-[11px] text-muted">待评估组变化</div>
              <div className="text-sm font-bold text-amber-800 mt-0.5">
                {compareResult.v1_consort.total_pending_adjudication_count} →{' '}
                {compareResult.v2_consort.total_pending_adjudication_count} (
                {formatDelta(compareResult.delta_pending_count)})
              </div>
            </div>

            <div className="rounded border border-emerald-200 bg-emerald-50/50 p-2.5">
              <div className="text-[11px] text-emerald-800">v2 新增入选受试者</div>
              <div
                data-testid="compare-added-count"
                className="text-sm font-bold text-emerald-900 mt-0.5"
              >
                +{compareResult.added_subject_ids.length}
              </div>
            </div>

            <div className="rounded border border-rose-200 bg-rose-50/50 p-2.5">
              <div className="text-[11px] text-rose-800">v2 新被筛除受试者</div>
              <div
                data-testid="compare-removed-count"
                className="text-sm font-bold text-rose-900 mt-0.5"
              >
                -{compareResult.removed_subject_ids.length}
              </div>
            </div>
          </div>

          {/* Subject Set Diffs */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
            <div className="rounded border border-border p-3">
              <div className="font-semibold text-emerald-800 mb-1.5">
                新增入选 {compareResult.subject_key} ({compareResult.added_subject_ids.length})
              </div>
              {compareResult.added_subject_ids.length === 0 ? (
                <span className="text-muted">无新增受试者</span>
              ) : (
                <div className="flex flex-wrap gap-1">
                  {compareResult.added_subject_ids.map((sid) => (
                    <span
                      key={sid}
                      className="px-1.5 py-0.5 rounded font-mono bg-emerald-50 border border-emerald-200 text-emerald-900"
                    >
                      +{sid}
                    </span>
                  ))}
                </div>
              )}
            </div>

            <div className="rounded border border-border p-3">
              <div className="font-semibold text-rose-800 mb-1.5">
                新被筛除 {compareResult.subject_key} ({compareResult.removed_subject_ids.length})
              </div>
              {compareResult.removed_subject_ids.length === 0 ? (
                <span className="text-muted">无新筛除受试者</span>
              ) : (
                <div className="flex flex-wrap gap-1">
                  {compareResult.removed_subject_ids.map((sid) => (
                    <span
                      key={sid}
                      className="px-1.5 py-0.5 rounded font-mono bg-rose-50 border border-rose-200 text-rose-900"
                    >
                      -{sid}
                    </span>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* Step-by-Step Comparison Table */}
          <div className="overflow-x-auto border border-border rounded">
            <table className="w-full text-xs border-collapse tabular-nums">
              <thead>
                <tr className="bg-surface border-b border-border text-left text-muted">
                  <th className="p-2 font-medium">#</th>
                  <th className="p-2 font-medium">v1 步骤与留存</th>
                  <th className="p-2 font-medium">v2 步骤与留存</th>
                  <th className="p-2 font-medium text-right">Δ留存</th>
                </tr>
              </thead>
              <tbody>
                {compareResult.step_diffs.map((item) => (
                  <tr key={item.step_index} className="border-b border-border/60 last:border-b-0">
                    <td className="p-2 font-mono text-muted">#{item.step_index}</td>
                    <td className="p-2">
                      {item.v1_step ? (
                        <div>
                          <div className="font-medium text-foreground">{item.v1_step.label}</div>
                          <div className="text-[11px] text-muted">
                            留存 {item.v1_step.n_out} · 规则 -{item.v1_step.rule_excluded_count} · 缺失 -
                            {item.v1_step.missing_excluded_count} · 待评估{' '}
                            {item.v1_step.partial_date_pending_count}
                          </div>
                        </div>
                      ) : (
                        <span className="text-muted">—</span>
                      )}
                    </td>
                    <td className="p-2">
                      {item.v2_step ? (
                        <div>
                          <div className="font-medium text-foreground">{item.v2_step.label}</div>
                          <div className="text-[11px] text-muted">
                            留存 {item.v2_step.n_out} · 规则 -{item.v2_step.rule_excluded_count} · 缺失 -
                            {item.v2_step.missing_excluded_count} · 待评估{' '}
                            {item.v2_step.partial_date_pending_count}
                          </div>
                        </div>
                      ) : (
                        <span className="text-muted">—</span>
                      )}
                    </td>
                    <td className="p-2 text-right font-mono font-semibold">
                      {formatDelta(item.delta_n_out)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
