import { AlertCircle, CheckCircle2, FileDown, Loader2, ShieldCheck, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { useApp } from '../../contexts/AppContext';
import { api } from '../../services/api';
import {
  ManifestExportRunner,
  triggerBrowserTextDownload,
} from '../../utils/scriptRevisions';
import { Button } from '../ui';

export function ExportBar() {
  const { state, projectEpochCoordinator } = useApp();
  const currentProjectId = state.currentProjectId;

  const runnerRef = useRef<ManifestExportRunner | null>(null);
  if (runnerRef.current === null) {
    runnerRef.current = new ManifestExportRunner(projectEpochCoordinator);
  }

  const [isExporting, setIsExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [exportedFilename, setExportedFilename] = useState<string | null>(null);
  const exportOpGenRef = useRef(0);

  // Reset download state and cancel any stale export whenever active project switches
  useEffect(() => {
    exportOpGenRef.current += 1;
    runnerRef.current?.resetForProjectChange(currentProjectId);
    setIsExporting(false);
    setExportError(null);
    setExportedFilename(null);
  }, [currentProjectId]);

  useEffect(() => {
    const runner = runnerRef.current;
    return () => {
      runner?.cancel();
    };
  }, []);

  const handleExportManifest = async () => {
    if (!currentProjectId || isExporting) {
      return;
    }
    const runner = runnerRef.current;
    if (!runner || runner.isBusy) {
      return;
    }

    const capturedExportGen = ++exportOpGenRef.current;
    const targetProjectId = currentProjectId;
    setIsExporting(true);
    setExportError(null);
    setExportedFilename(null);

    try {
      const outcome = await runner.runExport(
        targetProjectId,
        (pid, signal) => api.exportProjectLineageManifest(pid, signal),
        triggerBrowserTextDownload
      );
      if (exportOpGenRef.current !== capturedExportGen) {
        return;
      }
      if (outcome.status === 'exported') {
        setExportedFilename(outcome.filename);
      } else if (outcome.status === 'error') {
        setExportError(outcome.errorMessage || 'Failed to export lineage manifest');
      }
    } finally {
      if (exportOpGenRef.current === capturedExportGen) {
        setIsExporting(false);
      }
    }
  };

  return (
    <div
      data-testid="workspace-export-bar"
      className="h-[60px] border-t border-border bg-background flex items-center justify-between px-4 gap-3"
    >
      {/* Left side - contextual status / feedback */}
      <div className="flex items-center gap-2 min-w-0 flex-1">
        {!currentProjectId ? (
          <div
            data-testid="export-bar-no-project-hint"
            className="flex items-center gap-2 text-xs text-muted"
          >
            <div className="w-2 h-2 rounded-full bg-gray-300 flex-shrink-0" />
            <span>Select a project workspace to export its lineage manifest</span>
          </div>
        ) : exportError ? (
          <div
            role="alert"
            data-testid="export-bar-error"
            className="flex items-center gap-2 text-xs text-red-700 bg-red-50 border border-red-200 px-2.5 py-1 rounded max-w-full"
          >
            <AlertCircle size={14} className="flex-shrink-0" />
            <span className="truncate">{exportError}</span>
            <button
              type="button"
              aria-label="Dismiss export error"
              onClick={() => setExportError(null)}
              className="text-red-500 hover:text-red-800 ml-1"
            >
              <X size={13} />
            </button>
          </div>
        ) : exportedFilename ? (
          <div
            data-testid="export-bar-success"
            className="flex items-center gap-2 text-xs text-emerald-700"
          >
            <CheckCircle2 size={14} className="flex-shrink-0" />
            <span className="truncate font-mono">Downloaded {exportedFilename}</span>
          </div>
        ) : (
          <div className="flex items-center gap-2 text-xs text-muted">
            <ShieldCheck size={14} className="text-emerald-600 flex-shrink-0" />
            <span className="truncate">
              Zero-free-text lineage manifest ready (SHA-256 topology only · no code or row data)
            </span>
          </div>
        )}
      </div>

      {/* Right side - manifest.json export button */}
      <div className="flex items-center gap-2 flex-shrink-0">
        <Button
          variant="primary"
          size="sm"
          data-testid="export-lineage-manifest-btn"
          disabled={!currentProjectId || isExporting}
          onClick={() => {
            void handleExportManifest();
          }}
          title={
            !currentProjectId
              ? 'Select an active project workspace first'
              : 'Download closed-set zero-free-text manifest.json'
          }
        >
          {isExporting ? (
            <Loader2 size={15} className="animate-spin" />
          ) : (
            <FileDown size={15} />
          )}
          <span>{isExporting ? 'Exporting...' : 'Export Lineage Manifest (manifest.json)'}</span>
        </Button>
      </div>
    </div>
  );
}
