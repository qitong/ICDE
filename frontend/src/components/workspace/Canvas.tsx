import { BookOpen, ListFilter, MousePointer, FileText } from 'lucide-react';
import { useApp } from '../../contexts/AppContext';
import { CohortWorkspace } from '../timeline/CohortWorkspace';
import { MetadataView } from '../lineage';
import { isCohortTabAvailable } from '../../utils/cohortConsort';
import { isVariablesTabAvailable } from '../../utils/variablesCodebook';
import { ScriptView } from './ScriptView';
import { ScriptMetadataView } from './ScriptMetadataView';
import { FilePreviewView } from './FilePreviewView';
import { ReferenceReaderView } from './ReferenceReaderView';
import { VariablesCodebookView } from './VariablesCodebookView';
import { ReportWorkspace } from './ReportWorkspace';
import { SafetyAePanel } from './SafetyAePanel';
import { DataQualityGatePanel } from './DataQualityGatePanel';

export function Canvas() {
  const { state } = useApp();
  const { activeTab, selectedScriptId, selectedFilePreview, selectedDatasetId } = state;
  if (activeTab === 'safety-ae' && state.currentProjectId) {
    const key = JSON.stringify([state.currentProjectId, selectedDatasetId, selectedFilePreview?.fileId]);
    return <SafetyAePanel key={key} projectId={state.currentProjectId} datasets={state.datasets} />;
  }
  if (activeTab === 'reports' && state.currentProjectId) {
    return <ReportWorkspace key={state.currentProjectId} projectId={state.currentProjectId} />;
  }
  if (activeTab === 'quality') {
    const datasetId = selectedFilePreview?.datasetId ?? selectedDatasetId;
    if (state.currentProjectId && datasetId && isVariablesTabAvailable(state)) {
      return <DataQualityGatePanel key={`${state.currentProjectId}::${datasetId}::${selectedFilePreview?.fileId ?? ''}`}
        projectId={state.currentProjectId} datasetId={datasetId} fileId={selectedFilePreview?.fileId} />;
    }
    return <div className="flex-1 bg-surface p-6 text-sm text-muted">请选择项目中的表格数据集以运行只读质检。</div>;
  }

  // Variables (Clinical Codebook) tab
  if (activeTab === 'variables') {
    if (isVariablesTabAvailable(state)) {
      const codebookInstanceKey = [
        state.currentProjectId ?? '',
        selectedFilePreview?.datasetId ?? selectedDatasetId ?? '',
        selectedFilePreview?.fileId ?? '',
      ].join('::');
      return <VariablesCodebookView key={codebookInstanceKey} />;
    }

    return (
      <div className="flex-1 bg-surface flex items-center justify-center">
        <div className="text-center animate-fade-in">
          <div className="w-16 h-16 mx-auto mb-4 rounded-2xl bg-border/50 flex items-center justify-center">
            <BookOpen size={32} className="text-muted" strokeWidth={1} />
          </div>
          <h3 className="font-display font-semibold text-lg text-foreground mb-2">
            Clinical Variable Codebook
          </h3>
          <p className="text-sm text-muted max-w-xs mx-auto">
            Select a dataset or tabular file from the sidebar to inspect and edit its clinical variable dictionary
          </p>
        </div>
      </div>
    );
  }

  // Cohort & CONSORT Waterfall tab
  if (activeTab === 'cohort') {
    if (isCohortTabAvailable(state)) {
      const cohortInstanceKey = [
        state.currentProjectId ?? '',
        selectedFilePreview?.datasetId ?? selectedDatasetId ?? '',
        selectedFilePreview?.fileId ?? '',
      ].join('::');
      return <CohortWorkspace key={cohortInstanceKey} />;
    }

    return (
      <div className="flex-1 bg-surface flex items-center justify-center">
        <div className="text-center animate-fade-in">
          <div className="w-16 h-16 mx-auto mb-4 rounded-2xl bg-border/50 flex items-center justify-center">
            <ListFilter size={32} className="text-muted" strokeWidth={1} />
          </div>
          <h3 className="font-display font-semibold text-lg text-foreground mb-2">
            Cohort & CONSORT Waterfall
          </h3>
          <p className="text-sm text-muted max-w-xs mx-auto">
            Select a dataset or tabular file from the sidebar to configure inclusion/exclusion criteria and inspect the CONSORT waterfall
          </p>
        </div>
      </div>
    );
  }

  // Protocol & SAP Reference Reader tab (PIS-F15 / ICDE#15)
  if (activeTab === 'reference') {
    const refInstanceKey = [
      state.currentProjectId ?? '',
      state.selectedReferenceId ?? '',
    ].join('::');
    return <ReferenceReaderView key={refInstanceKey} />;
  }

  // Content tab: render based on what's selected
  if (activeTab === 'content') {
    // Script selected → show code editor
    if (selectedScriptId) {
      return <ScriptView />;
    }

    // File selected → show file preview
    if (selectedFilePreview) {
      return <FilePreviewView />;
    }

    // Nothing selected → show welcome state
    return (
      <div className="flex-1 bg-surface flex items-center justify-center">
        <div className="text-center animate-fade-in">
          <div className="w-16 h-16 mx-auto mb-4 rounded-2xl bg-border/50 flex items-center justify-center">
            <FileText size={32} className="text-muted" strokeWidth={1} />
          </div>
          <h3 className="font-display font-semibold text-lg text-foreground mb-2">
            Content View
          </h3>
          <p className="text-sm text-muted max-w-xs mx-auto">
            Select a file or script from the sidebar to view its contents
          </p>
          <div className="mt-6 flex items-center justify-center gap-2 text-xs text-muted">
            <MousePointer size={14} />
            <span>Click on an item in the sidebar</span>
          </div>
        </div>
      </div>
    );
  }

  // Metadata tab: render script metadata when a script is active, otherwise dataset lineage view (including empty-state SYN demo loader)
  if (activeTab === 'metadata') {
    if (selectedScriptId) {
      return <ScriptMetadataView />;
    }

    return <MetadataView key={state.currentProjectId ?? 'no-project'} />;
  }

  // Fallback
  return (
    <div className="flex-1 bg-surface flex items-center justify-center">
      <div className="text-center">
        <p className="text-muted">Unknown tab type</p>
      </div>
    </div>
  );
}
