import { useState } from 'react';
import {
  AlertTriangle,
  Check,
  Loader2,
  Save,
  X,
  XCircle,
} from 'lucide-react';
import type {
  CohortAdjudicationDecision,
  CohortStepConsortResult,
  CohortSubjectDetailItem,
} from '../../types';
import {
  type CohortDrawerBranch,
  getAdjudicationActionLabels,
} from '../../utils/cohortConsort';

interface CohortStepDrawerProps {
  step: CohortStepConsortResult;
  activeBranch: CohortDrawerBranch;
  onSelectBranch: (branch: CohortDrawerBranch) => void;
  onClose: () => void;
  hasSavedDraft: boolean;
  adjudicating: boolean;
  onSaveDraftBeforeAdjudication: () => Promise<void>;
  onSubmitAdjudication: (params: {
    stepId: string;
    subjectId: string;
    rawDateValue: string;
    columnName: string;
    decision: CohortAdjudicationDecision;
    note?: string;
  }) => Promise<void>;
}

export function CohortStepDrawer({
  step,
  activeBranch,
  onSelectBranch,
  onClose,
  hasSavedDraft,
  adjudicating,
  onSaveDraftBeforeAdjudication,
  onSubmitAdjudication,
}: CohortStepDrawerProps) {
  const [notesBySubject, setNotesBySubject] = useState<Record<string, string>>({});
  const actionLabels = getAdjudicationActionLabels(step.criterion_type);

  const branchTabs: Array<{
    key: CohortDrawerBranch;
    label: string;
    count: number;
    items: CohortSubjectDetailItem[];
  }> = [
    {
      key: 'pending',
      label: '日期不完整·待评估组',
      count: step.partial_date_pending_count,
      items: step.partial_date_pending_subjects,
    },
    {
      key: 'rule',
      label: step.criterion_type === 'inclusion' ? '不满足纳入' : '触发排除',
      count: step.rule_excluded_count,
      items: step.rule_excluded_subjects,
    },
    {
      key: 'missing',
      label: '因缺失未评估 (Missing)',
      count: step.missing_excluded_count,
      items: step.missing_subjects,
    },
    {
      key: 'partial_excluded',
      label: '人工判定筛除',
      count: step.partial_date_excluded_count,
      items: step.partial_date_excluded_subjects,
    },
    {
      key: 'partial_passed',
      label: '人工判定通过',
      count: step.partial_date_passed_count,
      items: step.partial_date_passed_subjects,
    },
  ];

  const currentTab = branchTabs.find((b) => b.key === activeBranch) ?? branchTabs[0];
  const isAdjudicableBranch =
    currentTab.key === 'pending' ||
    currentTab.key === 'partial_excluded' ||
    currentTab.key === 'partial_passed';

  return (
    <div
      data-testid="cohort-step-drawer"
      className="fixed inset-y-0 right-0 z-40 w-full max-w-xl bg-white border-l border-border shadow-xl flex flex-col"
    >
      {/* Drawer Header */}
      <div className="px-5 py-4 border-b border-border flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className="px-2 py-0.5 rounded text-xs font-mono font-semibold bg-surface border border-border">
              Step #{step.step_order}
            </span>
            <span
              className={`px-2 py-0.5 rounded text-xs font-semibold ${
                step.criterion_type === 'inclusion'
                  ? 'bg-emerald-50 text-emerald-800 border border-emerald-200'
                  : 'bg-rose-50 text-rose-800 border border-rose-200'
              }`}
            >
              {step.criterion_type === 'inclusion' ? '纳入标准' : '排除标准'}
            </span>
          </div>
          <h3 className="text-sm font-semibold text-foreground mt-1.5 break-words">
            {step.label}
          </h3>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="关闭明细抽屉"
          className="p-1.5 rounded-md text-muted hover:text-foreground hover:bg-surface"
        >
          <X size={18} />
        </button>
      </div>

      {/* Branch Selector Tabs */}
      <div className="px-5 py-2.5 border-b border-border bg-surface flex flex-wrap gap-1.5">
        {branchTabs.map((tab) => {
          const selected = tab.key === currentTab.key;
          return (
            <button
              key={tab.key}
              type="button"
              onClick={() => onSelectBranch(tab.key)}
              data-testid={`drawer-tab-${tab.key}`}
              className={`px-2.5 py-1 rounded text-xs font-medium transition-colors cursor-pointer tabular-nums ${
                selected
                  ? 'bg-foreground text-white'
                  : 'bg-white border border-border text-muted hover:text-foreground'
              }`}
            >
              {tab.label} ({tab.count})
            </button>
          );
        })}
      </div>

      {/* Guidance Banner for Partial Clinical Date Adjudication */}
      {isAdjudicableBranch && (
        <div className="mx-5 mt-4 rounded-lg border border-amber-300 bg-amber-50/80 p-3 text-xs text-amber-950 space-y-2">
          <div className="flex items-start gap-2">
            <AlertTriangle size={15} className="text-amber-600 shrink-0 mt-0.5" />
            <div>
              <strong>不完整临床日期人工裁定规范：</strong>
              严禁自动补日/补月（如补 -01 或 -15），严禁静默纳入或自动排除。选「通过本步」后该受试者将继续接受后续所有纳入与排除步骤检验；一旦修改本步列名/算子/阈值，原裁定自动失效。
            </div>
          </div>
          {!hasSavedDraft && (
            <div className="flex items-center justify-between gap-2 pt-1 border-t border-amber-200">
              <span>人工裁定记录需绑定在已保存的入排草案上以便可追溯审计。</span>
              <button
                type="button"
                onClick={() => void onSaveDraftBeforeAdjudication()}
                disabled={adjudicating}
                data-testid="save-draft-from-drawer-btn"
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-amber-700 text-white font-semibold hover:bg-amber-800 disabled:opacity-50 cursor-pointer shrink-0"
              >
                <Save size={12} />
                <span>先保存为草案</span>
              </button>
            </div>
          )}
        </div>
      )}

      {/* Subject List */}
      <div className="flex-1 overflow-y-auto p-5 space-y-3">
        {currentTab.items.length === 0 ? (
          <div className="py-12 text-center text-sm text-muted">
            当前分支（{currentTab.label}）暂无受试者记录。
          </div>
        ) : (
          currentTab.items.map((item) => {
            const noteVal =
              notesBySubject[item.subject_id] ?? item.adjudication_note ?? '';
            const rawDateStr = item.raw_value ?? '';
            const colName = item.column_name ?? step.column_name ?? '';

            return (
              <div
                key={item.subject_id}
                data-testid={`drawer-subject-${item.subject_id}`}
                className="rounded-lg border border-border bg-white p-3.5 space-y-2.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="text-xs font-mono font-bold px-2 py-0.5 rounded bg-surface border border-border text-foreground">
                      {item.subject_id}
                    </span>
                    {colName && (
                      <span className="text-xs text-muted">
                        字段: <code className="font-mono text-foreground">{colName}</code>
                      </span>
                    )}
                  </div>
                  <span className="text-xs font-mono px-2 py-0.5 rounded bg-amber-50 border border-amber-200 text-amber-900">
                    原始值: {rawDateStr === '' ? '(空值 / Missing)' : rawDateStr}
                  </span>
                </div>

                {Object.keys(item.column_values).length > 1 && (
                  <div className="flex flex-wrap gap-1.5 text-[11px] text-muted">
                    {Object.entries(item.column_values).map(([k, v]) => (
                      <span
                        key={k}
                        className="px-1.5 py-0.5 rounded bg-surface border border-border font-mono"
                      >
                        {k}={v ?? 'NULL'}
                      </span>
                    ))}
                  </div>
                )}

                {item.adjudication_decision && (
                  <div className="text-xs text-muted flex items-center gap-2">
                    <span>当前裁定:</span>
                    <span
                      className={`px-2 py-0.5 rounded font-semibold ${
                        item.adjudication_decision === 'pass_step'
                          ? 'bg-emerald-50 text-emerald-800 border border-emerald-200'
                          : 'bg-orange-50 text-orange-800 border border-orange-200'
                      }`}
                    >
                      {item.adjudication_decision === 'pass_step'
                        ? actionLabels.passLabel
                        : actionLabels.excludeLabel}
                    </span>
                  </div>
                )}

                {isAdjudicableBranch && (
                  <div className="pt-2 border-t border-border/70 space-y-2">
                    <input
                      type="text"
                      value={noteVal}
                      onChange={(e) =>
                        setNotesBySubject((prev) => ({
                          ...prev,
                          [item.subject_id]: e.target.value,
                        }))
                      }
                      placeholder="可选临床裁定依据备注（如：CRF 核实随机月份早于截止线）"
                      data-testid={`adjudicate-note-${item.subject_id}`}
                      className="w-full h-8 px-2.5 rounded border border-border text-xs bg-surface focus:bg-white focus:outline-none"
                    />
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        disabled={!hasSavedDraft || adjudicating}
                        onClick={() =>
                          void onSubmitAdjudication({
                            stepId: step.step_id,
                            subjectId: item.subject_id,
                            rawDateValue: rawDateStr,
                            columnName: colName,
                            decision: 'pass_step',
                            note: noteVal,
                          })
                        }
                        data-testid={`adjudicate-pass-${item.subject_id}`}
                        className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs font-semibold bg-emerald-600 text-white hover:bg-emerald-700 disabled:opacity-40 cursor-pointer"
                      >
                        {adjudicating ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />}
                        <span>{actionLabels.passLabel}</span>
                      </button>

                      <button
                        type="button"
                        disabled={!hasSavedDraft || adjudicating}
                        onClick={() =>
                          void onSubmitAdjudication({
                            stepId: step.step_id,
                            subjectId: item.subject_id,
                            rawDateValue: rawDateStr,
                            columnName: colName,
                            decision: 'exclude_at_step',
                            note: noteVal,
                          })
                        }
                        data-testid={`adjudicate-exclude-${item.subject_id}`}
                        className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded text-xs font-semibold bg-rose-600 text-white hover:bg-rose-700 disabled:opacity-40 cursor-pointer"
                      >
                        {adjudicating ? (
                          <Loader2 size={12} className="animate-spin" />
                        ) : (
                          <XCircle size={12} />
                        )}
                        <span>{actionLabels.excludeLabel}</span>
                      </button>
                    </div>
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}
