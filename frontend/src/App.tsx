import { useCallback } from 'react';
import { Sidebar, MainWorkspace, ChatPanel } from './components/layout';
import { UploadModal } from './components/upload';
import { ProjectSelector } from './components/header';
import { Bell, HelpCircle, ShieldAlert, User } from 'lucide-react';
import { useApp } from './contexts/AppContext';

function Header() {
  const { state } = useApp();

  const activeProject = state.projects.find((p) => p.id === state.currentProjectId);
  const isSyntheticTrial = Boolean(
    activeProject?.name?.startsWith('SYN-') ||
      activeProject?.description?.includes('[SYNTHETIC DEMO]') ||
      state.datasets.some(
        (d) =>
          (!state.currentProjectId || d.project_id === state.currentProjectId) &&
          d.name.startsWith('SYN_')
      )
  );

  return (
    <header className="h-[52px] border-b border-border bg-background flex items-center justify-between px-4">
      {/* Left: Logo & branding */}
      <div className="flex items-center gap-4">
        {/* Logo */}
        <div className="flex items-center gap-2">
          <div className="w-8 h-8 rounded-lg bg-primary flex items-center justify-center">
            <span className="text-white font-display font-bold text-sm">IC</span>
          </div>
          <span className="font-display font-semibold text-foreground text-lg tracking-tight">
            ICDE
          </span>
        </div>

        {/* Divider */}
        <div className="w-px h-6 bg-border" />

        {/* Project selector */}
        <ProjectSelector />

        {/* Synthetic Trial Data Notice Badge */}
        {isSyntheticTrial && (
          <div
            className="hidden md:inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-amber-50 border border-amber-300 text-amber-900 text-xs font-medium"
            title="All subjects, labs, and adverse events in this project are 100% deterministically generated synthetic records (SYN-*)."
          >
            <ShieldAlert size={13} className="text-amber-600 shrink-0" />
            <span>[SYNTHETIC DEMO] 100% Synthetic Trial Data (SYN-*) — No Real Patient Data</span>
          </div>
        )}
      </div>

      {/* Right: Actions */}
      <div className="flex items-center gap-1">
        {/* Analysis status */}
        <div className="flex items-center gap-2 px-3 py-1.5 mr-2">
          <div className={`w-2 h-2 rounded-full ${
            state.analysisStatus === 'running'
              ? 'bg-warning animate-pulse'
              : state.analysisStatus === 'complete'
              ? 'bg-success'
              : state.analysisStatus === 'error'
              ? 'bg-red-500'
              : 'bg-border'
          }`} />
          <span className="text-xs text-muted capitalize">
            {state.analysisStatus === 'idle' ? 'Ready' : state.analysisStatus}
          </span>
        </div>

        <button className="p-2 text-muted hover:text-foreground hover:bg-surface rounded-lg transition-colors">
          <HelpCircle size={18} />
        </button>
        <button className="p-2 text-muted hover:text-foreground hover:bg-surface rounded-lg transition-colors relative">
          <Bell size={18} />
          <span className="absolute top-1.5 right-1.5 w-2 h-2 bg-primary rounded-full" />
        </button>
        <div className="w-px h-6 bg-border mx-2" />
        <button className="flex items-center gap-2 p-1.5 hover:bg-surface rounded-lg transition-colors">
          <div className="w-7 h-7 rounded-full bg-primary/10 flex items-center justify-center">
            <User size={16} className="text-primary" />
          </div>
        </button>
      </div>
    </header>
  );
}

function App() {
  const { state, closeUploadModal, refreshDatasets } = useApp();

  const handleUploadComplete = useCallback(async () => {
    await refreshDatasets();
  }, [refreshDatasets]);

  return (
    <div className="h-screen w-screen flex flex-col overflow-hidden bg-background">
      {/* Header */}
      <Header />

      {/* Main content area with three panels */}
      <div className="flex-1 flex overflow-hidden">
        {/* Left sidebar - File navigation */}
        <Sidebar />

        {/* Middle - Main workspace */}
        <MainWorkspace />

        {/* Right - Chat panel */}
        <ChatPanel />
      </div>

      {/* Upload Modal */}
      <UploadModal
        isOpen={state.uploadModalOpen}
        onClose={closeUploadModal}
        onUploadComplete={handleUploadComplete}
      />
    </div>
  );
}

export default App;
