import { BookMarked, BookOpen, ClipboardCheck, FileText, GitBranch, HeartPulse, ListFilter } from 'lucide-react';
import type { TabType } from '../../types';
import { useApp } from '../../contexts/AppContext';
import { isCohortTabAvailable } from '../../utils/cohortConsort';
import { isReferenceTabAvailable } from '../../utils/referenceLibrary';
import { isVariablesTabAvailable } from '../../utils/variablesCodebook';

export function TabBar() {
  const { state, setActiveTab } = useApp();
  const showVariablesTab = isVariablesTabAvailable(state);
  const showCohortTab = isCohortTabAvailable(state);
  const showReferenceTab = state.activeTab === 'reference' || isReferenceTabAvailable(state);

  const visibleTabs: { type: TabType; label: string; title?: string; icon: typeof FileText }[] = [
    { type: 'content', label: 'Content', icon: FileText },
    ...(showVariablesTab
      ? [
          {
            type: 'variables' as const,
            label: 'Variables',
            title: '临床变量字典 (Clinical Variable Codebook)',
            icon: BookOpen,
          },
        ]
      : []),
    ...(showVariablesTab || state.activeTab === 'quality'
      ? [{ type: 'quality' as const, label: 'Quality Gate', title: '只读数据质量门控', icon: ClipboardCheck }]
      : []),
    ...(showCohortTab
      ? [
          {
            type: 'cohort' as const,
            label: 'Cohort',
            title: '入排与 CONSORT 瀑布流 (Cohort & CONSORT)',
            icon: ListFilter,
          },
        ]
      : []),
    ...(showReferenceTab
      ? [
          {
            type: 'reference' as const,
            label: 'References',
            title: '临床方案与统计分析计划 (Protocol & SAP Reference Reader)',
            icon: BookMarked,
          },
        ]
      : []),
    ...(state.currentProjectId
      ? [{ type: 'reports' as const, label: 'Reports', title: 'F06/F08 溯源报告', icon: FileText }]
      : []),
    ...(state.currentProjectId
      ? [{ type: 'safety-ae' as const, label: 'Safety AE', icon: HeartPulse }]
      : []),
    { type: 'metadata', label: 'Metadata', icon: GitBranch },
  ];

  return (
    <div className="h-[44px] border-b border-border bg-background flex shrink-0 items-center overflow-x-auto px-2 gap-1">
      {visibleTabs.map((tab) => {
        const isActive = state.activeTab === tab.type;
        const TabIcon = tab.icon;

        return (
          <button
            key={tab.type}
            onClick={() => setActiveTab(tab.type)}
            title={tab.title || tab.label}
            className={`
              h-8 shrink-0 whitespace-nowrap px-3 flex items-center gap-2 rounded-md text-sm font-medium
              transition-all duration-150
              ${isActive
                ? 'bg-primary text-white'
                : 'text-muted hover:text-foreground hover:bg-surface'
              }
            `}
          >
            <TabIcon size={16} strokeWidth={1.5} />
            <span>{tab.label}</span>
          </button>
        );
      })}

      {/* Spacer */}
      <div className="flex-1" />

      {/* View controls placeholder */}
      <div className="flex shrink-0 items-center gap-2 whitespace-nowrap text-xs text-muted">
        <span>Zoom: 100%</span>
      </div>
    </div>
  );
}
