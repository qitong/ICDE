import type { EventTimelinePreview, TimelineEventMark } from '../../utils/eventTimeline';
import { DISPOSITION_LABEL } from '../../utils/eventTimeline';

function sourceLine(fileName: string, rowNumber: number, columnName: string): string {
  return `${fileName} · 第 ${rowNumber} 行 · ${columnName}`;
}

function PairTable({
  testId,
  title,
  rows,
}: {
  testId: string;
  title: string;
  rows: TimelineEventMark[];
}) {
  return (
    <section data-testid={testId} className="bg-white border border-border rounded-xl overflow-hidden">
      <div className="px-4 py-3 border-b border-border flex items-center justify-between">
        <h3 className="text-sm font-semibold text-foreground">{title}</h3>
        <span className="text-xs font-mono text-muted">{rows.length}</span>
      </div>
      {rows.length === 0 ? (
        <p className="px-4 py-6 text-sm text-muted">这一组没有记录。</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="text-xs text-muted bg-surface">
              <tr>
                <th className="px-4 py-2 font-medium">受试者</th>
                <th className="px-4 py-2 font-medium">事件</th>
                <th className="px-4 py-2 font-medium">基线日期</th>
                <th className="px-4 py-2 font-medium">事件日期</th>
                <th className="px-4 py-2 font-medium">来源</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr
                  key={`${row.subject_id}-${row.event_dataset_id}-${row.event_row_number}`}
                  className="border-t border-border"
                >
                  <td className="px-4 py-2 font-mono text-xs">{row.subject_id}</td>
                  <td className="px-4 py-2">{row.event_label_raw || '—'}</td>
                  <td className="px-4 py-2 font-mono text-xs">{row.baseline_date_raw || '缺失'}</td>
                  <td className="px-4 py-2 font-mono text-xs">{row.event_date_raw || '缺失'}</td>
                  <td className="px-4 py-2 text-xs text-muted">
                    <div>
                      基线 {sourceLine(row.baseline_file_name, row.baseline_row_number, row.baseline_date_column)}
                    </div>
                    <div>
                      事件 {sourceLine(row.event_file_name, row.event_row_number, row.event_date_column)}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export function EventTimelineResults({ result }: { result: EventTimelinePreview }) {
  return (
    <div data-testid="event-timeline-results" className="space-y-4">
      <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
        {[
          ['命中', result.hit_count],
          ['未命中', result.miss_count],
          ['待人工', result.manual_count],
          ['未关联', result.unlinked_count],
        ].map(([label, count]) => (
          <div key={String(label)} className="bg-white border border-border rounded-lg px-3 py-2">
            <div className="text-[11px] text-muted">{label}</div>
            <div className="text-lg font-semibold font-mono">{count}</div>
          </div>
        ))}
      </div>

      <PairTable testId="timeline-hit-pairs" title="命中事件对" rows={result.hit_pairs} />

      <section data-testid="timeline-subjects" className="space-y-2">
        <h3 className="text-sm font-semibold text-foreground">受试者时间轴</h3>
        {result.subjects.map((subject) => (
          <article key={subject.subject_id} className="bg-white border border-border rounded-xl p-4">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h4 className="font-mono text-sm">{subject.subject_id}</h4>
              <p className="text-xs text-muted">
                基线 {subject.baseline_date_raw || '缺失'} · {subject.baseline_file_name} · 第{' '}
                {subject.baseline_row_number} 行
              </p>
            </div>
            {subject.events.length === 0 ? (
              <p className="mt-3 text-sm text-muted">没有关联到的事件。</p>
            ) : (
              <ol className="mt-3 space-y-2">
                {subject.events.map((event) => (
                  <li
                    key={`${event.event_row_number}-${event.event_label_raw}`}
                    className="flex flex-wrap items-center gap-2 text-sm"
                  >
                    <span className="px-1.5 py-0.5 rounded bg-surface border border-border text-[11px]">
                      {DISPOSITION_LABEL[event.disposition]}
                    </span>
                    <span>{event.event_label_raw || '—'}</span>
                    <span className="font-mono text-xs text-muted">{event.event_date_raw || '缺失'}</span>
                    <span className="text-xs text-muted">
                      {event.event_file_name} · 第 {event.event_row_number} 行
                    </span>
                  </li>
                ))}
              </ol>
            )}
          </article>
        ))}
      </section>

      <PairTable testId="timeline-manual-pairs" title="待人工评估" rows={result.manual_pairs} />
      <PairTable testId="timeline-missing-dates" title="日期完全缺失" rows={result.missing_date_pairs} />
      <PairTable testId="timeline-invalid-dates" title="非法日期" rows={result.invalid_date_pairs} />

      <section data-testid="timeline-unlinked" className="bg-white border border-border rounded-xl p-4">
        <h3 className="text-sm font-semibold">未关联事件</h3>
        {result.unlinked_events.length === 0 ? (
          <p className="mt-2 text-sm text-muted">没有未能关联的事件。</p>
        ) : (
          <ul className="mt-2 space-y-1 text-sm">
            {result.unlinked_events.map((event) => (
              <li key={`${event.dataset_id}-${event.row_number}`} className="font-mono text-xs">
                {event.raw_key} · {event.event_label_raw} · {event.event_date_raw} · {event.file_name} · 第{' '}
                {event.row_number} 行
              </li>
            ))}
          </ul>
        )}
      </section>

      <section data-testid="timeline-empty-keys" className="bg-white border border-border rounded-xl p-4">
        <h3 className="text-sm font-semibold">空连接键</h3>
        {result.empty_join_key_events.length === 0 ? (
          <p className="mt-2 text-sm text-muted">事件表没有空连接键。</p>
        ) : (
          <ul className="mt-2 space-y-1 text-sm">
            {result.empty_join_key_events.map((event) => (
              <li key={`${event.dataset_id}-${event.row_number}`} className="text-xs">
                第 {event.row_number} 行 · {event.event_label_raw || '—'} · {event.file_name}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
