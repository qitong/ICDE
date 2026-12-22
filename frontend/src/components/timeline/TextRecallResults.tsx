import type { TimelineTextCandidate, TimelineTextRecall } from '../../utils/eventTimeline';
import { DISPOSITION_LABEL } from '../../utils/eventTimeline';

function source(candidate: TimelineTextCandidate): string {
  return `${candidate.event_file_name} · 第 ${candidate.event_row_number} 行 · ${candidate.text_column}`;
}

export function TextRecallResults({
  recall,
  confirmedIds,
  onConfirm,
}: {
  recall: TimelineTextRecall;
  confirmedIds: ReadonlySet<string>;
  onConfirm: (candidateId: string) => void;
}) {
  const confirmed = recall.candidates.filter(
    (candidate) => !candidate.blocked_reason && confirmedIds.has(candidate.candidate_id),
  );
  return (
    <section data-testid="timeline-text-recall" className="space-y-4">
      <div className="bg-white border border-border rounded-xl p-4">
        <h3 className="text-sm font-semibold">本地文本候选 · 逐条人工确认</h3>
        <p className="mt-1 text-xs text-muted">{recall.governance_notice}</p>
        {recall.truncated && <p className="mt-2 text-xs text-amber-700">仅显示前 200 条候选，请缩小检索词或表范围。</p>}
        {recall.candidates.length === 0 && <p className="mt-3 text-sm text-muted">没有找到同项目关联候选。</p>}
        <ul className="mt-3 space-y-3">
          {recall.candidates.map((candidate) => (
            <li key={candidate.candidate_id} className="border border-border rounded-lg p-3 text-sm">
              <div className="flex justify-between items-start gap-3">
                <div className="min-w-0">
                  <p className="font-mono text-xs">{candidate.subject_id} · {DISPOSITION_LABEL[candidate.date_disposition]}</p>
                  <p className="mt-1 whitespace-pre-wrap break-words">{candidate.text_raw}</p>
                  <p className="mt-1 text-xs text-muted">
                    基线 {candidate.baseline_date_raw || '缺失'} · {candidate.baseline_file_name} · 第 {candidate.baseline_row_number} 行 · {candidate.baseline_date_column}
                  </p>
                  <p className="text-xs text-muted">事件 {candidate.event_date_raw || '缺失'} · {source(candidate)} · 日期列 {candidate.event_date_column}</p>
                </div>
                {candidate.blocked_reason ? (
                  <span className="shrink-0 text-xs text-amber-700">否定表达，禁止确认</span>
                ) : (
                  <button
                    type="button"
                    data-testid={`timeline-confirm-${candidate.event_row_number}`}
                    onClick={() => onConfirm(candidate.candidate_id)}
                    className="shrink-0 rounded border border-border px-2 py-1 text-xs"
                  >
                    {confirmedIds.has(candidate.candidate_id) ? '撤销确认' : '确认进入时序'}
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>
      </div>
      <div data-testid="timeline-confirmed-text" className="bg-white border border-border rounded-xl p-4">
        <h3 className="text-sm font-semibold">已确认文本时序</h3>
        {confirmed.length === 0 ? (
          <p className="mt-2 text-sm text-muted">尚无人工确认的文本事件。</p>
        ) : (
          <ol className="mt-3 space-y-3">
            {confirmed.map((candidate) => (
              <li key={candidate.candidate_id} className="border-l-2 border-primary pl-3 text-sm">
                <span className="font-mono">{candidate.subject_id}</span>
                <span className="ml-2 text-xs text-muted">{DISPOSITION_LABEL[candidate.date_disposition]} · {candidate.event_date_raw || '日期缺失'}</span>
                <p className="mt-1 whitespace-pre-wrap break-words">{candidate.text_raw}</p>
                <p className="text-xs text-muted">基线 {candidate.baseline_file_name} · 第 {candidate.baseline_row_number} 行 · {candidate.baseline_date_column}</p>
                <p className="text-xs text-muted">事件 {source(candidate)} · 日期列 {candidate.event_date_column}</p>
              </li>
            ))}
          </ol>
        )}
      </div>
    </section>
  );
}
