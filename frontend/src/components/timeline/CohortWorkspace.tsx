import { useState } from 'react';
import { CalendarRange, ListFilter } from 'lucide-react';
import { CohortConsortView } from '../cohort';
import { EventTimelineView } from './EventTimelineView';

type CohortWorkspaceMode = 'consort' | 'timeline';

export function CohortWorkspace() {
  const [mode, setMode] = useState<CohortWorkspaceMode>('consort');

  return (
    <div className="flex-1 min-h-0 flex flex-col bg-surface">
      <div className="h-11 shrink-0 border-b border-border bg-white px-4 flex items-center gap-2">
        <span className="text-xs text-muted">队列工作区</span>
        <button
          type="button"
          data-testid="cohort-mode-consort"
          onClick={() => setMode('consort')}
          className={`h-8 px-3 inline-flex items-center gap-1.5 rounded-md text-sm ${
            mode === 'consort' ? 'bg-primary text-white' : 'text-muted hover:bg-surface'
          }`}
        >
          <ListFilter size={14} strokeWidth={1.5} />
          纳排
        </button>
        <button
          type="button"
          data-testid="cohort-mode-timeline"
          onClick={() => setMode('timeline')}
          className={`h-8 px-3 inline-flex items-center gap-1.5 rounded-md text-sm ${
            mode === 'timeline' ? 'bg-primary text-white' : 'text-muted hover:bg-surface'
          }`}
        >
          <CalendarRange size={14} strokeWidth={1.5} />
          事件时序
        </button>
      </div>
      <div className="flex-1 min-h-0 flex flex-col">
        {mode === 'consort' ? <CohortConsortView /> : <EventTimelineView />}
      </div>
    </div>
  );
}
