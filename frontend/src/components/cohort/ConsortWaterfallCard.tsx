import {
  AlertTriangle,
  ArrowDown,
  CheckCircle2,
  Database,
  FileQuestion,
  ShieldAlert,
  ShieldCheck,
  UserCheck,
  UserMinus,
} from 'lucide-react';
import type { CohortConsortSummary, CohortStepConsortResult } from '../../types';
import {
  type CohortDrawerBranch,
  formatMarginalHitBadge,
  verifyConsortConservation,
} from '../../utils/cohortConsort';

interface ConsortWaterfallCardProps {
  consort: CohortConsortSummary;
  onInspectStepBranch: (step: CohortStepConsortResult, branch: CohortDrawerBranch) => void;
}

export function ConsortWaterfallCard({
  consort,
  onInspectStepBranch,
}: ConsortWaterfallCardProps) {
  const conservation = verifyConsortConservation(consort);
  const inclusionSteps = consort.steps.filter((s) => s.criterion_type === 'inclusion');
  const exclusionSteps = consort.steps.filter((s) => s.criterion_type === 'exclusion');

  const formatPct = (num: number, den: number) => {
    if (den <= 0) return '0.0%';
    return `${((num / den) * 100).toFixed(1)}%`;
  };

  const renderStepNode = (step: CohortStepConsortResult) => {
    const isInclusion = step.criterion_type === 'inclusion';
    const hasPending = step.partial_date_pending_count > 0;

    return (
      <div
        key={step.step_id}
        data-testid={`consort-step-${step.step_id}`}
        className={`rounded-lg border bg-white p-4 shadow-xs transition-all ${
          hasPending ? 'border-amber-400 ring-1 ring-amber-200' : 'border-border'
        }`}
      >
        {/* Step Header: Step Order + Type Badge + Label + N0 Marginal Badge */}
        <div className="flex flex-wrap items-start justify-between gap-2 pb-3 border-b border-border/70">
          <div className="flex items-start gap-2.5 min-w-0">
            <span className="inline-flex items-center justify-center h-6 px-2 rounded text-xs font-mono font-semibold bg-surface border border-border text-foreground shrink-0">
              #{step.step_order}
            </span>
            <span
              className={`inline-flex items-center h-6 px-2 rounded text-xs font-semibold shrink-0 ${
                isInclusion
                  ? 'bg-emerald-50 text-emerald-800 border border-emerald-200'
                  : 'bg-rose-50 text-rose-800 border border-rose-200'
              }`}
            >
              {isInclusion ? '纳入 Inclusion' : '排除 Exclusion'}
            </span>
            <div className="min-w-0">
              <div className="text-sm font-semibold text-foreground break-words">
                {step.label}
              </div>
              <div className="text-[11px] text-muted mt-0.5 font-mono">
                step_id={step.step_id} · sig={step.step_signature_sha256.slice(0, 10)}
              </div>
            </div>
          </div>

          {/* Locked Rule 2 + 8: Full-Table N0 Independent Marginal Hit Count */}
          <div
            data-testid={`consort-marginal-${step.step_id}`}
            title={`源表全量 N0=${step.n0} 独立评估：条件命中=${step.marginal_hit_count}，独立通过=${step.marginal_pass_count}，独立规则筛除=${step.marginal_rule_excluded_count}，全表缺失=${step.marginal_missing_count}，全表部分日期=${step.marginal_partial_date_count}`}
            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-slate-50 border border-slate-200 text-xs font-medium text-slate-700 tabular-nums shrink-0"
          >
            <span>{formatMarginalHitBadge(step)}</span>
            <span className="text-[11px] text-slate-500">
              (全表缺失 {step.marginal_missing_count} · 部分日期 {step.marginal_partial_date_count})
            </span>
          </div>
        </div>

        {/* Trunk Retention vs Mutually-Exclusive Deduction Branches */}
        <div className="mt-3 grid grid-cols-1 lg:grid-cols-12 gap-3 items-center">
          {/* Left: Sequential Trunk N_in -> N_out */}
          <div className="lg:col-span-5 flex items-center gap-3 bg-surface/80 rounded-md border border-border px-3 py-2.5">
            <div>
              <div className="text-[11px] text-muted uppercase tracking-wider">进入本步 N_in</div>
              <div className="text-base font-semibold text-foreground tabular-nums">
                {step.n_in}
              </div>
            </div>
            <ArrowDown className="-rotate-90 text-muted shrink-0" size={16} />
            <div>
              <div className="text-[11px] text-muted uppercase tracking-wider">主干留存 N_out</div>
              <div className="text-base font-bold text-emerald-700 tabular-nums">
                {step.n_out}{' '}
                <span className="text-xs font-normal text-muted">
                  ({formatPct(step.n_out, consort.n0)})
                </span>
              </div>
            </div>
            {step.partial_date_passed_count > 0 && (
              <button
                type="button"
                onClick={() => onInspectStepBranch(step, 'partial_passed')}
                data-testid={`consort-branch-passed-${step.step_id}`}
                className="ml-auto inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] font-medium bg-emerald-50 text-emerald-800 border border-emerald-200 hover:bg-emerald-100 transition-colors cursor-pointer tabular-nums"
                title="点击查看或复核经人工裁定通过本步的不完整日期受试者"
              >
                <UserCheck size={12} />
                <span>人工通过 +{step.partial_date_passed_count}</span>
              </button>
            )}
          </div>

          {/* Right: Separate Deduction & Pending Adjudication Branches */}
          <div className="lg:col-span-7 flex flex-wrap items-center gap-2">
            {/* 1. Rule Failure Deduction */}
            <button
              type="button"
              onClick={() => onInspectStepBranch(step, 'rule')}
              data-testid={`consort-branch-rule-${step.step_id}`}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md border text-xs font-medium transition-colors cursor-pointer tabular-nums ${
                step.rule_excluded_count > 0
                  ? 'bg-rose-50 border-rose-200 text-rose-800 hover:bg-rose-100'
                  : 'bg-surface border-border text-muted hover:text-foreground'
              }`}
            >
              <UserMinus size={13} />
              <span>
                {isInclusion ? '不满足纳入' : '触发排除'}: -{step.rule_excluded_count}
              </span>
            </button>

            {/* 2. Locked Rule 1: Missing (NaN & #17 missing_codes) Deduction */}
            <button
              type="button"
              onClick={() => onInspectStepBranch(step, 'missing')}
              data-testid={`consort-branch-missing-${step.step_id}`}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md border text-xs font-medium transition-colors cursor-pointer tabular-nums ${
                step.missing_excluded_count > 0
                  ? 'bg-zinc-100 border-zinc-300 text-zinc-800 hover:bg-zinc-200'
                  : 'bg-surface border-border text-muted hover:text-foreground'
              }`}
            >
              <FileQuestion size={13} />
              <span>因缺失未评估 (Missing): -{step.missing_excluded_count}</span>
            </button>

            {/* 3. Locked Rule 5: Partial Clinical Date -> Pending Adjudication Queue */}
            {(step.partial_date_pending_count > 0 ||
              step.conditions.some((c) => c.effective_data_type === 'date')) && (
              <button
                type="button"
                onClick={() => onInspectStepBranch(step, 'pending')}
                data-testid={`consort-branch-pending-${step.step_id}`}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md border text-xs font-semibold transition-colors cursor-pointer tabular-nums ${
                  hasPending
                    ? 'bg-amber-50 border-amber-400 text-amber-900 hover:bg-amber-100 shadow-2xs'
                    : 'bg-surface border-border text-muted hover:text-foreground'
                }`}
              >
                <AlertTriangle size={13} className={hasPending ? 'text-amber-600' : ''} />
                <span>
                  日期不完整·待评估组: {step.partial_date_pending_count}
                  {hasPending ? ' 例待裁定' : ''}
                </span>
              </button>
            )}

            {/* 4. Partial Clinical Date -> Manually Excluded at Step */}
            {step.partial_date_excluded_count > 0 && (
              <button
                type="button"
                onClick={() => onInspectStepBranch(step, 'partial_excluded')}
                data-testid={`consort-branch-partial-excl-${step.step_id}`}
                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md border border-orange-300 bg-orange-50 text-orange-900 hover:bg-orange-100 text-xs font-medium transition-colors cursor-pointer tabular-nums"
              >
                <ShieldAlert size={13} />
                <span>日期不完整·人工判定筛除: -{step.partial_date_excluded_count}</span>
              </button>
            )}
          </div>
        </div>
      </div>
    );
  };

  return (
    <div className="space-y-4" data-testid="consort-waterfall-card">
      {/* Root Source Cohort Box (N0) */}
      <div
        data-testid="consort-n0-card"
        className="rounded-lg border border-border bg-white p-4 flex flex-wrap items-center justify-between gap-3"
      >
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-lg bg-surface border border-border flex items-center justify-center text-foreground">
            <Database size={18} />
          </div>
          <div>
            <div className="text-xs font-medium text-muted uppercase tracking-wider">
              源数据集受试者总池 (N0 · Full Source Population)
            </div>
            <div className="text-sm font-semibold text-foreground mt-0.5">
              {consort.dataset_name}{' '}
              <span className="text-xs font-normal text-muted">({consort.filename})</span>
            </div>
          </div>
        </div>

        <div className="flex items-center gap-4">
          <div className="text-right">
            <div className="text-[11px] text-muted">唯一受试者主键</div>
            <div className="text-xs font-mono font-semibold text-foreground">
              {consort.subject_key}
            </div>
          </div>
          <div className="h-8 w-px bg-border" />
          <div className="text-right">
            <div className="text-[11px] text-muted">总受试者数 N0</div>
            <div className="text-xl font-bold text-foreground tabular-nums">{consort.n0}</div>
          </div>
        </div>
      </div>

      {consort.steps.length === 0 ? (
        <div className="rounded-lg border border-dashed border-border bg-surface/60 p-6 text-center text-sm text-muted">
          当前尚未配置纳入或排除条件，全部 <strong className="text-foreground">{consort.n0}</strong>{' '}
          例受试者留存。请在左侧构建器中添加结构化条件或使用自然语言解析生成草稿。
        </div>
      ) : (
        <div className="space-y-4">
          {/* Phase I: All Inclusions */}
          {inclusionSteps.length > 0 && (
            <div className="space-y-2.5">
              <div className="flex items-center gap-2 text-xs font-semibold text-emerald-800 uppercase tracking-wider px-1">
                <span className="w-2 h-2 rounded-full bg-emerald-600" />
                <span>阶段 I · 全部纳入标准（Inclusion Criteria · 共 {inclusionSteps.length} 步）</span>
              </div>
              {inclusionSteps.map(renderStepNode)}
            </div>
          )}

          {/* Phase II: All Exclusions */}
          {exclusionSteps.length > 0 && (
            <div className="space-y-2.5">
              <div className="flex items-center gap-2 text-xs font-semibold text-rose-800 uppercase tracking-wider px-1">
                <span className="w-2 h-2 rounded-full bg-rose-600" />
                <span>阶段 II · 全部排除标准（Exclusion Criteria · 共 {exclusionSteps.length} 步）</span>
              </div>
              {exclusionSteps.map(renderStepNode)}
            </div>
          )}
        </div>
      )}

      {/* Final Retained Analysis Set Card */}
      <div
        data-testid="consort-final-card"
        className="rounded-lg border border-emerald-300 bg-emerald-50/50 p-4 flex flex-wrap items-center justify-between gap-4"
      >
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-lg bg-emerald-600 text-white flex items-center justify-center">
            <CheckCircle2 size={20} />
          </div>
          <div>
            <div className="text-xs font-semibold text-emerald-900 uppercase tracking-wider">
              最终入选分析集 (Final Retained Cohort · N_final)
            </div>
            <div className="text-xs text-emerald-800 mt-0.5">
              {consort.total_pending_adjudication_count > 0
                ? `注意：仍有 ${consort.total_pending_adjudication_count} 例不完整日期处于「待评估组」，须逐例人工裁定后方可固化`
                : '全部结构化纳排步骤已完成确定性核算'}
            </div>
          </div>
        </div>

        <div className="flex items-baseline gap-2 tabular-nums">
          <span className="text-2xl font-bold text-emerald-900">{consort.n_final}</span>
          <span className="text-sm text-emerald-800">
            / {consort.n0} ({formatPct(consort.n_final, consort.n0)})
          </span>
        </div>
      </div>

      {/* Mathematical Conservation Verification Bar */}
      <div
        data-testid="consort-conservation-bar"
        className={`rounded-lg border px-4 py-3 text-xs flex flex-wrap items-center justify-between gap-2 tabular-nums ${
          conservation.globalConserved && conservation.stepsAllConserved
            ? 'bg-white border-border text-foreground'
            : 'bg-rose-50 border-rose-300 text-rose-900'
        }`}
      >
        <div className="flex items-center gap-2 font-medium">
          <ShieldCheck
            size={15}
            className={
              conservation.globalConserved && conservation.stepsAllConserved
                ? 'text-emerald-600'
                : 'text-rose-600'
            }
          />
          <span>
            总账守恒校验：N0 ({consort.n0}) = 入选 ({consort.n_final}) + 规则筛除 (
            {consort.total_rule_excluded_count}) + 因缺失未评估 (
            {consort.total_missing_excluded_count}) + 日期不完整待评估 (
            {consort.total_pending_adjudication_count}) + 人工判定筛除 (
            {consort.total_partial_date_excluded_count})
          </span>
        </div>
        <span
          className={`px-2 py-0.5 rounded font-semibold ${
            conservation.globalConserved && conservation.stepsAllConserved
              ? 'bg-emerald-50 text-emerald-800 border border-emerald-200'
              : 'bg-rose-100 text-rose-900'
          }`}
        >
          {conservation.globalConserved && conservation.stepsAllConserved
            ? `守恒恒等成立 (${conservation.computedRhsTotal} = ${conservation.expectedN0})`
            : '守恒异常'}
        </span>
      </div>
    </div>
  );
}
