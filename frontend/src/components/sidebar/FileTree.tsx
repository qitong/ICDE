import React, { useMemo, useRef, useState } from 'react';
import { useApp } from '../../contexts/AppContext';
import {
  ChevronRight,
  ChevronDown,
  Database,
  FileSpreadsheet,
  FileText,
  Folder,
  FolderOpen,
  FolderTree,
  FileCode,
  GitFork,
  History,
  Clock,
  Layers,
  Plus,
  ArchiveRestore,
  AlertCircle,
  AlertTriangle,
  GitCompare,
  Table,
  Trash2,
  Upload,
} from 'lucide-react';
import type { Dataset, DatasetFile, ReferenceDocumentSummary, Script } from '../../types';
import { ScriptCreateModal } from '../modals';
import { LockInventoryCompareModal } from '../modals/LockInventoryCompareModal';
import { SubjectCoverageModal } from '../modals/SubjectCoverageModal';
import {
  formatReferenceFormatBadge,
  REFERENCE_FILE_ACCEPT_ATTR,
  validateClientReferenceFilename,
} from '../../utils/referenceLibrary';
import {
  buildCatalogCollapsedMarker,
  buildStudyLockCatalogTree,
  isCatalogFolderExpanded,
  type CatalogDatasetEntry,
  type CatalogLockVersionGroup,
  type CatalogStudyGroup,
} from '../../utils/studyLockCatalog';
import {
  filterProjectAssetTree,
  getScriptExtension,
  type FilteredDatasetEntry,
  type FilteredOrphanDerivedEntry,
} from '../../utils/treeFilter';

const INDENT_SIZE = 16;

interface TreeItemProps {
  depth: number;
  isExpanded?: boolean;
  isSelected?: boolean;
  icon: React.ReactNode;
  label: string;
  badge?: string;
  isStale?: boolean;
  staleReason?: string | null;
  staleTestId?: string;
  dataTestId?: string;
  chevronTestId?: string;
  onClick?: () => void;
  onToggle?: () => void;
  hasChildren?: boolean;
  className?: string;
}

function TreeItem({
  depth,
  isExpanded,
  isSelected,
  icon,
  label,
  badge,
  isStale = false,
  staleReason,
  staleTestId,
  dataTestId,
  chevronTestId,
  onClick,
  onToggle,
  hasChildren = true,
  className = '',
}: TreeItemProps) {
  const paddingLeft = 8 + depth * INDENT_SIZE;

  return (
    <button
      type="button"
      data-testid={dataTestId}
      aria-expanded={hasChildren && isExpanded !== undefined ? isExpanded : undefined}
      onClick={onClick}
      title={isStale && staleReason ? `${label} — Stale: ${staleReason}` : label}
      className={`w-full flex items-center gap-2 px-2 py-1.5 text-left text-sm
        transition-colors duration-100 rounded-md group
        ${
          isSelected
            ? 'bg-primary/10 text-primary font-medium'
            : 'text-foreground hover:bg-surface'
        } ${className}`}
      style={{ paddingLeft }}
    >
      {hasChildren ? (
        <span
          data-testid={chevronTestId}
          className="w-4 h-4 flex items-center justify-center text-muted"
          onClick={(e) => {
            e.stopPropagation();
            onToggle?.();
          }}
        >
          {isExpanded ? (
            <ChevronDown size={14} strokeWidth={2} />
          ) : (
            <ChevronRight size={14} strokeWidth={2} />
          )}
        </span>
      ) : (
        <span className="w-4" />
      )}
      {icon}
      <span className="truncate flex-1">{label}</span>
      {isStale && (
        <span
          data-testid={staleTestId}
          title={staleReason || 'Dataset is stale — upstream version updated'}
          className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 border border-amber-300 text-[10px] font-semibold shrink-0"
        >
          <AlertTriangle size={10} className="text-amber-700" />
          Stale
        </span>
      )}
      {badge && <span className="text-xs text-muted">{badge}</span>}
    </button>
  );
}

// ============ Folder Category Components ============

interface FolderCategoryProps {
  folderId: string;
  label: string;
  icon: React.ReactNode;
  iconOpen: React.ReactNode;
  children: React.ReactNode;
  badge?: string;
  defaultExpanded?: boolean;
  effectiveExpandedFolders: Set<string>;
  isSearching: boolean;
  onAdd?: () => void;
}

function FolderCategory({
  folderId,
  label,
  icon,
  iconOpen,
  children,
  badge,
  defaultExpanded = true,
  effectiveExpandedFolders,
  isSearching,
  onAdd,
}: FolderCategoryProps) {
  const { toggleFolder } = useApp();

  const isExpanded = isSearching
    ? effectiveExpandedFolders.has(folderId)
    : effectiveExpandedFolders.has(folderId) ||
      (!effectiveExpandedFolders.has(`${folderId}-collapsed`) && defaultExpanded);

  const handleToggle = () => {
    if (isSearching) return;
    toggleFolder(folderId);
    if (defaultExpanded && !effectiveExpandedFolders.has(folderId)) {
      toggleFolder(`${folderId}-collapsed`);
    }
  };

  return (
    <div>
      <div className="flex items-center group">
        <div className="flex-1">
          <TreeItem
            depth={0}
            isExpanded={isExpanded}
            icon={isExpanded ? iconOpen : icon}
            label={label}
            badge={badge}
            onClick={handleToggle}
            onToggle={handleToggle}
            hasChildren={true}
          />
        </div>
        {onAdd && (
          <button
            onClick={(e) => {
              e.stopPropagation();
              onAdd();
            }}
            className="p-1 mr-2 text-muted hover:text-primary hover:bg-primary/10 rounded transition-all"
            title={`Add new ${label.slice(0, -1)}`}
          >
            <Plus size={14} />
          </button>
        )}
      </div>
      {isExpanded && <div className="animate-fade-in">{children}</div>}
    </div>
  );
}

// ============ Dataset Components ============

interface SourceDatasetItemProps {
  entry: FilteredDatasetEntry;
  depth: number;
  effectiveExpandedFolders: Set<string>;
  isSearching: boolean;
}

function SourceDatasetItem({
  entry,
  depth,
  effectiveExpandedFolders,
  isSearching,
}: SourceDatasetItemProps) {
  const { state, toggleFolder, viewDatasetMetadata, viewFile } = useApp();
  const { dataset, visibleFiles, historicalVersions, derivedDatasets } = entry;
  const folderId = `source-dataset-${dataset.id}`;
  const isExpanded = effectiveExpandedFolders.has(folderId);
  const isSelected = state.selectedDatasetId === dataset.id;
  const hasChildren =
    visibleFiles.length > 0 || historicalVersions.length > 0 || derivedDatasets.length > 0;

  const handleToggle = () => {
    if (!isSearching) {
      toggleFolder(folderId);
    }
  };

  const handleClick = () => {
    void viewDatasetMetadata(dataset.id);
  };

  const versionBadge = dataset.version_name || 'current';

  return (
    <div>
      <TreeItem
        depth={depth}
        isExpanded={isExpanded}
        isSelected={isSelected}
        icon={
          <Database
            size={16}
            strokeWidth={1.5}
            className={isSelected ? 'text-primary' : 'text-blue-500'}
          />
        }
        label={dataset.name}
        badge={versionBadge}
        onClick={handleClick}
        onToggle={handleToggle}
        hasChildren={hasChildren}
      />

      {isExpanded && (
        <div className="animate-fade-in">
          {visibleFiles.map((file) => (
            <button
              key={file.id}
              onClick={() =>
                void viewFile(dataset.id, file.id, file.original_name, file.file_type)
              }
              className="w-full flex items-center gap-2 px-2 py-1.5 text-sm text-foreground hover:bg-surface rounded-md cursor-pointer text-left"
              style={{ paddingLeft: 8 + (depth + 1) * INDENT_SIZE }}
            >
              <span className="w-4" />
              <FileSpreadsheet size={16} strokeWidth={1.5} className="text-green-600" />
              <span className="truncate flex-1 font-mono text-xs">{file.original_name}</span>
              <span className="text-xs text-muted">
                {file.row_count ? `${file.row_count} rows` : ''}
              </span>
            </button>
          ))}

          {historicalVersions.length > 0 && (
            <VersionHistoryFolder
              datasetId={dataset.id}
              versions={historicalVersions}
              depth={depth + 1}
              effectiveExpandedFolders={effectiveExpandedFolders}
              isSearching={isSearching}
            />
          )}

          {derivedDatasets.length > 0 && (
            <DerivedDatasetsFolder
              sourceDatasetId={dataset.id}
              derivedEntries={derivedDatasets}
              depth={depth + 1}
              effectiveExpandedFolders={effectiveExpandedFolders}
              isSearching={isSearching}
            />
          )}
        </div>
      )}
    </div>
  );
}

interface VersionHistoryFolderProps {
  datasetId: string;
  versions: Array<{ dataset: Dataset; visibleFiles: DatasetFile[] }>;
  depth: number;
  effectiveExpandedFolders: Set<string>;
  isSearching: boolean;
}

function VersionHistoryFolder({
  datasetId,
  versions,
  depth,
  effectiveExpandedFolders,
  isSearching,
}: VersionHistoryFolderProps) {
  const { toggleFolder } = useApp();
  const folderId = `history-folder-${datasetId}`;
  const isExpanded = effectiveExpandedFolders.has(folderId);

  const handleToggle = () => {
    if (!isSearching) {
      toggleFolder(folderId);
    }
  };

  const sortedVersions = [...versions].sort(
    (a, b) =>
      new Date(b.dataset.created_at).getTime() - new Date(a.dataset.created_at).getTime()
  );

  return (
    <div>
      <TreeItem
        depth={depth}
        isExpanded={isExpanded}
        icon={
          isExpanded ? (
            <History size={16} strokeWidth={1.5} className="text-gray-500" />
          ) : (
            <Clock size={16} strokeWidth={1.5} className="text-gray-500" />
          )
        }
        label="history"
        badge={`${versions.length}`}
        onClick={handleToggle}
        onToggle={handleToggle}
        hasChildren={true}
      />

      {isExpanded && (
        <div className="animate-fade-in">
          {sortedVersions.map((verEntry) => (
            <HistoricalVersionItem
              key={verEntry.dataset.id}
              dataset={verEntry.dataset}
              visibleFiles={verEntry.visibleFiles}
              depth={depth + 1}
              effectiveExpandedFolders={effectiveExpandedFolders}
              isSearching={isSearching}
            />
          ))}
        </div>
      )}
    </div>
  );
}

interface HistoricalVersionItemProps {
  dataset: Dataset;
  visibleFiles: DatasetFile[];
  depth: number;
  effectiveExpandedFolders: Set<string>;
  isSearching: boolean;
}

function HistoricalVersionItem({
  dataset,
  visibleFiles,
  depth,
  effectiveExpandedFolders,
  isSearching,
}: HistoricalVersionItemProps) {
  const { state, toggleFolder, viewDatasetMetadata, viewFile } = useApp();
  const folderId = `history-version-${dataset.id}`;
  const isExpanded = effectiveExpandedFolders.has(folderId);
  const isSelected = state.selectedDatasetId === dataset.id;

  const handleToggle = () => {
    if (!isSearching) {
      toggleFolder(folderId);
    }
  };

  const handleClick = () => {
    void viewDatasetMetadata(dataset.id);
  };

  const formatDate = (dateStr: string) => {
    const date = new Date(dateStr);
    return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
  };

  const versionLabel = dataset.version_name || dataset.name || formatDate(dataset.created_at);

  return (
    <div>
      <TreeItem
        depth={depth}
        isExpanded={isExpanded}
        isSelected={isSelected}
        icon={
          <Database
            size={16}
            strokeWidth={1.5}
            className={isSelected ? 'text-primary' : 'text-gray-400'}
          />
        }
        label={versionLabel}
        badge={formatDate(dataset.created_at)}
        onClick={handleClick}
        onToggle={handleToggle}
        hasChildren={visibleFiles.length > 0}
      />

      {isExpanded && visibleFiles.length > 0 && (
        <div className="animate-fade-in">
          {visibleFiles.map((file) => (
            <button
              key={file.id}
              onClick={() =>
                void viewFile(dataset.id, file.id, file.original_name, file.file_type)
              }
              className="w-full flex items-center gap-2 px-2 py-1.5 text-sm text-muted hover:bg-surface rounded-md cursor-pointer text-left"
              style={{ paddingLeft: 8 + (depth + 1) * INDENT_SIZE }}
            >
              <span className="w-4" />
              <FileSpreadsheet size={16} strokeWidth={1.5} className="text-gray-400" />
              <span className="truncate flex-1 font-mono text-xs">{file.original_name}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

interface DerivedDatasetsFolderProps {
  sourceDatasetId: string;
  derivedEntries: FilteredOrphanDerivedEntry[];
  depth: number;
  effectiveExpandedFolders: Set<string>;
  isSearching: boolean;
}

function DerivedDatasetsFolder({
  sourceDatasetId,
  derivedEntries,
  depth,
  effectiveExpandedFolders,
  isSearching,
}: DerivedDatasetsFolderProps) {
  const { toggleFolder } = useApp();
  const folderId = `derived-folder-${sourceDatasetId}`;
  const isExpanded = effectiveExpandedFolders.has(folderId);

  const handleToggle = () => {
    if (!isSearching) {
      toggleFolder(folderId);
    }
  };

  const hasStaleChild = derivedEntries.some((entry) => entry.dataset.is_stale);

  return (
    <div>
      <TreeItem
        depth={depth}
        isExpanded={isExpanded}
        icon={
          isExpanded ? (
            <FolderOpen size={16} strokeWidth={1.5} className="text-purple-500" />
          ) : (
            <Folder size={16} strokeWidth={1.5} className="text-purple-500" />
          )
        }
        label="derived"
        badge={`${derivedEntries.length}`}
        isStale={!isExpanded && hasStaleChild}
        staleReason={
          hasStaleChild ? 'Contains stale derived dataset(s) requiring re-derive' : null
        }
        onClick={handleToggle}
        onToggle={handleToggle}
        hasChildren={true}
      />

      {isExpanded && (
        <div className="animate-fade-in">
          {derivedEntries.map((derivedEntry) => (
            <DerivedDatasetItem
              key={derivedEntry.dataset.id}
              dataset={derivedEntry.dataset}
              visibleFiles={derivedEntry.visibleFiles}
              depth={depth + 1}
              effectiveExpandedFolders={effectiveExpandedFolders}
              isSearching={isSearching}
            />
          ))}
        </div>
      )}
    </div>
  );
}

interface DerivedDatasetItemProps {
  dataset: Dataset;
  visibleFiles: DatasetFile[];
  depth: number;
  effectiveExpandedFolders: Set<string>;
  isSearching: boolean;
}

function DerivedDatasetItem({
  dataset,
  visibleFiles,
  depth,
  effectiveExpandedFolders,
  isSearching,
}: DerivedDatasetItemProps) {
  const { state, toggleFolder, viewDatasetMetadata, viewFile } = useApp();
  const folderId = `derived-dataset-${dataset.id}`;
  const isExpanded = effectiveExpandedFolders.has(folderId);
  const isSelected = state.selectedDatasetId === dataset.id;

  const handleToggle = () => {
    if (!isSearching) {
      toggleFolder(folderId);
    }
  };

  const handleClick = () => {
    void viewDatasetMetadata(dataset.id);
  };

  return (
    <div>
      <TreeItem
        depth={depth}
        isExpanded={isExpanded}
        isSelected={isSelected}
        icon={
          <GitFork
            size={16}
            strokeWidth={1.5}
            className={isSelected ? 'text-primary' : 'text-purple-500'}
          />
        }
        label={dataset.name}
        badge={dataset.is_manual ? 'Manual' : undefined}
        isStale={dataset.is_stale}
        staleReason={dataset.stale_reason}
        staleTestId={`tree-stale-badge-${dataset.id}`}
        onClick={handleClick}
        onToggle={handleToggle}
        hasChildren={visibleFiles.length > 0}
      />

      {isExpanded && visibleFiles.length > 0 && (
        <div className="animate-fade-in">
          {visibleFiles.map((file) => (
            <button
              key={file.id}
              onClick={() =>
                void viewFile(dataset.id, file.id, file.original_name, file.file_type)
              }
              className="w-full flex items-center gap-2 px-2 py-1.5 text-sm text-foreground hover:bg-surface rounded-md cursor-pointer text-left"
              style={{ paddingLeft: 8 + (depth + 1) * INDENT_SIZE }}
            >
              <span className="w-4" />
              <FileSpreadsheet size={16} strokeWidth={1.5} className="text-green-600" />
              <span className="truncate flex-1 font-mono text-xs">{file.original_name}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

// ============ Study > Lock Version > Dataset Catalog Components (PIS-F21) ============

interface CatalogDatasetItemProps {
  entry: CatalogDatasetEntry;
  depth: number;
  effectiveExpandedFolders: Set<string>;
  isSearching: boolean;
}

function CatalogDatasetItem({
  entry,
  depth,
  effectiveExpandedFolders,
  isSearching,
}: CatalogDatasetItemProps) {
  const { state, toggleFolder, viewDatasetMetadata, viewFile } = useApp();
  const { dataset, visibleFiles, folderId } = entry;
  const isExpanded = effectiveExpandedFolders.has(folderId);
  const isSelected = state.selectedDatasetId === dataset.id;
  const isDerived = dataset.type === 'DERIVED';
  const hasChildren = visibleFiles.length > 0;
  const paddingLeft = 8 + depth * INDENT_SIZE;

  const handleToggle = () => {
    if (!isSearching && hasChildren) {
      toggleFolder(folderId);
    }
  };

  const handleQuickPreview = (e: React.MouseEvent) => {
    e.stopPropagation();
    const primaryFile =
      visibleFiles.find((f) => f.parse_status === 'parsed') ?? visibleFiles[0];
    if (primaryFile) {
      void viewFile(
        dataset.id,
        primaryFile.id,
        primaryFile.original_name,
        primaryFile.file_type
      );
    }
  };

  return (
    <div>
      <div
        data-testid={`catalog-dataset-item-${dataset.id}`}
        className={`w-full flex items-center gap-1 pr-1.5 rounded-md group transition-colors duration-100 ${
          isSelected
            ? 'bg-primary/10 text-primary font-medium'
            : 'text-foreground hover:bg-surface'
        }`}
        style={{ paddingLeft }}
      >
        {hasChildren ? (
          <button
            type="button"
            aria-label={`Toggle files for ${dataset.name}`}
            onClick={(e) => {
              e.stopPropagation();
              handleToggle();
            }}
            className="w-4 h-4 flex items-center justify-center text-muted shrink-0 cursor-pointer"
          >
            {isExpanded ? (
              <ChevronDown size={13} strokeWidth={2} />
            ) : (
              <ChevronRight size={13} strokeWidth={2} />
            )}
          </button>
        ) : (
          <span className="w-4 shrink-0" />
        )}

        <button
          type="button"
          onClick={() => void viewDatasetMetadata(dataset.id)}
          title={
            dataset.is_stale && dataset.stale_reason
              ? `${dataset.name} — Stale: ${dataset.stale_reason}`
              : dataset.name
          }
          className="flex-1 flex items-center gap-2 py-1.5 text-left text-sm min-w-0 cursor-pointer"
        >
          {isDerived ? (
            <GitFork
              size={15}
              strokeWidth={1.5}
              className={isSelected ? 'text-primary shrink-0' : 'text-purple-500 shrink-0'}
            />
          ) : (
            <Database
              size={15}
              strokeWidth={1.5}
              className={isSelected ? 'text-primary shrink-0' : 'text-blue-500 shrink-0'}
            />
          )}
          <span className="truncate flex-1">{dataset.name}</span>
          {dataset.is_stale && (
            <span
              data-testid={`tree-stale-badge-${dataset.id}`}
              title={dataset.stale_reason || 'Dataset is stale — upstream version updated'}
              className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 border border-amber-300 text-[10px] font-semibold shrink-0"
            >
              <AlertTriangle size={10} className="text-amber-700" />
              Stale
            </span>
          )}
          {dataset.crf_version && (
            <span className="text-[10px] px-1.5 py-0.5 rounded bg-surface border border-border text-muted font-mono shrink-0">
              {dataset.crf_version}
            </span>
          )}
        </button>

        {visibleFiles.length > 0 && (
          <button
            type="button"
            data-testid={`catalog-preview-btn-${dataset.id}`}
            onClick={handleQuickPreview}
            title={`预览数据表 (${visibleFiles[0].original_name})`}
            aria-label={`Preview ${dataset.name}`}
            className="p-1 text-muted hover:text-primary hover:bg-primary/10 rounded opacity-75 group-hover:opacity-100 transition-all shrink-0 cursor-pointer"
          >
            <Table size={13} />
          </button>
        )}
      </div>

      {isExpanded && visibleFiles.length > 0 && (
        <div className="animate-fade-in">
          {visibleFiles.map((file) => (
            <button
              key={file.id}
              type="button"
              data-testid={`catalog-file-item-${file.id}`}
              onClick={() =>
                void viewFile(dataset.id, file.id, file.original_name, file.file_type)
              }
              className="w-full flex items-center gap-2 px-2 py-1.5 text-sm text-foreground hover:bg-surface rounded-md cursor-pointer text-left"
              style={{ paddingLeft: 8 + (depth + 1) * INDENT_SIZE }}
            >
              <span className="w-4" />
              <FileSpreadsheet size={15} strokeWidth={1.5} className="text-green-600 shrink-0" />
              <span className="truncate flex-1 font-mono text-xs">{file.original_name}</span>
              <span className="text-xs text-muted shrink-0">
                {file.row_count ? `${file.row_count} rows` : ''}
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

interface CatalogLockVersionFolderProps {
  studyName: string;
  versionGroup: CatalogLockVersionGroup;
  depth: number;
  effectiveExpandedFolders: Set<string>;
  isSearching: boolean;
  onCoverage?: (studyName: string, versionName: string) => void;
}

function CatalogLockVersionFolder({
  studyName,
  versionGroup,
  depth,
  effectiveExpandedFolders,
  isSearching,
  onCoverage,
}: CatalogLockVersionFolderProps) {
  const { toggleFolder } = useApp();
  const { folderId, versionName, isDefault, datasets, hasStaleDataset } = versionGroup;
  const collapsedMarker = buildCatalogCollapsedMarker(folderId);
  const isExpanded = isCatalogFolderExpanded(folderId, effectiveExpandedFolders, isSearching);

  const handleToggle = () => {
    if (isSearching) return;
    toggleFolder(collapsedMarker);
  };

  return (
    <div data-testid={`catalog-version-folder-${studyName}::${versionName}`}>
      <div className="flex items-center gap-1 pr-1">
      <div className="min-w-0 flex-1"><TreeItem
        depth={depth}
        isExpanded={isExpanded}
        dataTestId={`catalog-version-toggle-${studyName}::${versionName}`}
        chevronTestId={`catalog-version-chevron-${studyName}::${versionName}`}
        icon={
          <Layers
            size={15}
            strokeWidth={1.5}
            className={isDefault ? 'text-gray-400' : 'text-teal-600'}
          />
        }
        label={versionName}
        badge={`${datasets.length}`}
        isStale={!isExpanded && hasStaleDataset}
        staleReason={
          hasStaleDataset ? 'Contains stale derived dataset(s) requiring re-derive' : null
        }
        onClick={handleToggle}
        onToggle={handleToggle}
        hasChildren={true}
        className={isDefault ? 'italic text-muted' : ''}
      /></div>
      {!isDefault && onCoverage && (
        <button type="button" data-testid={`subject-coverage-open-${studyName}::${versionName}`}
          aria-label={`核查跨表受试者覆盖 ${studyName} ${versionName}`}
          onClick={() => onCoverage(
            datasets[0]?.dataset.study_name ?? studyName,
            datasets[0]?.dataset.version_name ?? versionName
          )}
          className="mr-1 shrink-0 rounded-md px-1.5 py-1 text-[10px] font-medium text-teal-700 hover:bg-teal-50">
          核查覆盖
        </button>
      )}
      </div>

      {isExpanded && (
        <div className="animate-fade-in">
          {datasets.map((dsEntry) => (
            <CatalogDatasetItem
              key={dsEntry.dataset.id}
              entry={dsEntry}
              depth={depth + 1}
              effectiveExpandedFolders={effectiveExpandedFolders}
              isSearching={isSearching}
            />
          ))}
        </div>
      )}
    </div>
  );
}

interface CatalogStudyFolderProps {
  studyGroup: CatalogStudyGroup;
  depth: number;
  effectiveExpandedFolders: Set<string>;
  isSearching: boolean;
  onCompare?: (studyName: string) => void;
  onCoverage?: (studyName: string, versionName: string) => void;
}

function CatalogStudyFolder({
  studyGroup,
  depth,
  effectiveExpandedFolders,
  isSearching,
  onCompare,
  onCoverage,
}: CatalogStudyFolderProps) {
  const { toggleFolder } = useApp();
  const { folderId, studyName, isUncategorized, datasetCount, versions, hasStaleDataset } =
    studyGroup;
  const collapsedMarker = buildCatalogCollapsedMarker(folderId);
  const isExpanded = isCatalogFolderExpanded(folderId, effectiveExpandedFolders, isSearching);

  const handleToggle = () => {
    if (isSearching) return;
    toggleFolder(collapsedMarker);
  };

  return (
    <div data-testid={`catalog-study-folder-${studyName}`}>
      <div className="flex items-center gap-1 pr-1">
        <div className="min-w-0 flex-1">
          <TreeItem
            depth={depth}
            isExpanded={isExpanded}
            dataTestId={`catalog-study-toggle-${studyName}`}
            chevronTestId={`catalog-study-chevron-${studyName}`}
            icon={
              isExpanded ? (
                <FolderOpen
                  size={16}
                  strokeWidth={1.5}
                  className={isUncategorized ? 'text-gray-400' : 'text-indigo-500'}
                />
              ) : (
                <Folder
                  size={16}
                  strokeWidth={1.5}
                  className={isUncategorized ? 'text-gray-400' : 'text-indigo-500'}
                />
              )
            }
            label={studyName}
            badge={`${datasetCount}`}
            isStale={!isExpanded && hasStaleDataset}
            staleReason={
              hasStaleDataset ? 'Contains stale derived dataset(s) requiring re-derive' : null
            }
            onClick={handleToggle}
            onToggle={handleToggle}
            hasChildren={true}
            className={isUncategorized ? 'italic text-muted' : 'font-medium'}
          />
        </div>
        {!isUncategorized && onCompare && (
          <button
            type="button"
            data-testid={`lock-inventory-open-${studyName}`}
            aria-label={`对比锁库分期清单 ${studyName}`}
            title={`对比 ${studyName} 的锁库分期数据集清单`}
            onClick={() => onCompare(studyName)}
            className="mr-1 inline-flex shrink-0 items-center gap-1 rounded-md px-1.5 py-1 text-[10px] font-medium text-indigo-700 hover:bg-indigo-50"
          >
            <GitCompare size={12} />
            对比
          </button>
        )}
      </div>

      {isExpanded && (
        <div className="animate-fade-in">
          {versions.map((versionGroup) => (
            <CatalogLockVersionFolder
              key={versionGroup.folderId}
              studyName={studyName}
              versionGroup={versionGroup}
              depth={depth + 1}
              effectiveExpandedFolders={effectiveExpandedFolders}
              isSearching={isSearching}
              onCoverage={!isUncategorized ? onCoverage : undefined}
            />
          ))}
        </div>
      )}
    </div>
  );
}

// ============ Script Components ============

interface ScriptItemProps {
  script: Script;
  depth: number;
}

function ScriptItem({ script, depth }: ScriptItemProps) {
  const { state, viewScript } = useApp();
  const isSelected = state.selectedScriptId === script.id;

  return (
    <TreeItem
      depth={depth}
      isSelected={isSelected}
      icon={
        <FileCode
          size={16}
          strokeWidth={1.5}
          className={isSelected ? 'text-primary' : 'text-yellow-600'}
        />
      }
      label={`${script.name}${getScriptExtension(script.language)}`}
      onClick={() => viewScript(script.id)}
      hasChildren={false}
    />
  );
}

// ============ Protocol & SAP Reference Item ============

interface ReferenceItemProps {
  reference: ReferenceDocumentSummary;
  depth: number;
  onDelete: (referenceId: string) => void;
  deletingId: string | null;
}

function ReferenceItem({ reference, depth, onDelete, deletingId }: ReferenceItemProps) {
  const { state, viewReference } = useApp();
  const isSelected =
    state.selectedReferenceId === reference.id && state.activeTab === 'reference';
  const paddingLeft = 8 + depth * INDENT_SIZE;

  return (
    <div
      data-testid={`tree-reference-item-${reference.id}`}
      className={`w-full flex items-center gap-1 px-2 py-1 text-sm rounded-md group transition-colors ${
        isSelected
          ? 'bg-primary/10 text-primary font-medium'
          : 'text-foreground hover:bg-surface'
      }`}
      style={{ paddingLeft }}
    >
      <button
        type="button"
        onClick={() => viewReference(reference.id)}
        title={
          !reference.has_text_layer
            ? `${reference.filename} — No embedded text layer`
            : `${reference.filename} (${reference.section_count} sections)`
        }
        className="flex-1 flex items-center gap-2 text-left min-w-0 py-0.5"
      >
        <span className="w-4 shrink-0" />
        <FileText
          size={15}
          strokeWidth={1.5}
          className={isSelected ? 'text-primary shrink-0' : 'text-orange-600 shrink-0'}
        />
        <span className="truncate flex-1 text-xs">{reference.filename}</span>
        {!reference.has_text_layer && (
          <span
            data-testid={`tree-reference-no-text-${reference.id}`}
            title={
              reference.parse_warning ||
              'No embedded text layer detected (scanned/image-only PDF)'
            }
            className="inline-flex items-center gap-0.5 px-1 py-0.5 rounded bg-amber-100 text-amber-800 border border-amber-300 text-[10px] font-semibold shrink-0"
          >
            <AlertTriangle size={10} className="text-amber-700" />
            No text
          </span>
        )}
        <span className="px-1 py-0.5 rounded bg-surface border border-border text-[10px] font-mono text-muted shrink-0">
          {formatReferenceFormatBadge(reference.file_type)}
        </span>
      </button>
      <button
        type="button"
        data-testid={`delete-reference-btn-${reference.id}`}
        aria-label={`Delete reference ${reference.filename}`}
        disabled={deletingId === reference.id}
        onClick={(e) => {
          e.stopPropagation();
          onDelete(reference.id);
        }}
        className="p-1 text-muted hover:text-red-600 hover:bg-red-50 rounded opacity-70 group-hover:opacity-100 transition-all shrink-0 disabled:opacity-30"
        title={`Delete ${reference.filename}`}
      >
        <Trash2 size={12} />
      </button>
    </div>
  );
}

// ============ Unassigned Legacy Assets Collapsible Section ============

function UnassignedAssetsSection() {
  const {
    state,
    assignDatasetToCurrentProject,
    assignScriptToCurrentProject,
  } = useApp();
  const [expanded, setExpanded] = useState(false);
  const [assigningId, setAssigningId] = useState<string | null>(null);
  const [assignError, setAssignError] = useState<string | null>(null);

  const totalUnassigned =
    state.unassignedDatasets.length + state.unassignedScripts.length;

  if (totalUnassigned === 0) {
    return null;
  }

  const activeProject = state.projects.find((p) => p.id === state.currentProjectId);

  const handleAssignDataset = async (datasetId: string) => {
    setAssignError(null);
    setAssigningId(`ds:${datasetId}`);
    try {
      await assignDatasetToCurrentProject(datasetId);
    } catch (err) {
      setAssignError(err instanceof Error ? err.message : '归入课题失败');
    } finally {
      setAssigningId(null);
    }
  };

  const handleAssignScript = async (scriptId: string) => {
    setAssignError(null);
    setAssigningId(`sc:${scriptId}`);
    try {
      await assignScriptToCurrentProject(scriptId);
    } catch (err) {
      setAssignError(err instanceof Error ? err.message : '归入课题失败');
    } finally {
      setAssigningId(null);
    }
  };

  return (
    <div className="mt-3 pt-2 border-t border-amber-200/90 bg-amber-50/40">
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        className="w-full flex items-center gap-2 px-2.5 py-1.5 text-left text-xs font-medium text-amber-900 hover:bg-amber-100/60 transition-colors"
      >
        {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        <ArchiveRestore size={14} className="text-amber-700 shrink-0" />
        <span className="truncate flex-1">未归属资产 (Unassigned)</span>
        <span className="px-1.5 py-0.5 rounded-full bg-amber-200/80 text-amber-950 text-[10px]">
          {totalUnassigned}
        </span>
      </button>

      {expanded && (
        <div className="px-2.5 pb-2.5 pt-1 space-y-1.5">
          <p className="text-[11px] text-amber-800 leading-snug">
            历史遗留 <code className="font-mono">project_id = NULL</code> 资产不会自动混入课题树，需手动确认归属。
          </p>

          {assignError && (
            <div className="p-2 rounded bg-red-50 border border-red-200 text-red-700 text-[11px] flex items-start gap-1.5">
              <AlertCircle size={12} className="shrink-0 mt-0.5" />
              <span className="break-words">{assignError}</span>
            </div>
          )}

          {state.unassignedDatasets.map((ds) => (
            <div
              key={ds.id}
              className="flex items-center justify-between gap-1.5 px-2 py-1.5 rounded bg-white border border-amber-200/80 text-xs"
            >
              <div className="flex items-center gap-1.5 min-w-0">
                <Database size={13} className="text-blue-500 shrink-0" />
                <span className="truncate" title={ds.name}>
                  {ds.name}
                </span>
              </div>
              <button
                type="button"
                disabled={!state.currentProjectId || assigningId === `ds:${ds.id}`}
                onClick={() => void handleAssignDataset(ds.id)}
                title={
                  activeProject
                    ? `归入当前课题「${activeProject.name}」`
                    : '请先选择目标课题项目'
                }
                className="shrink-0 px-2 py-0.5 rounded bg-primary/10 text-primary hover:bg-primary/20 disabled:opacity-40 text-[11px] font-medium transition-colors"
              >
                {assigningId === `ds:${ds.id}` ? '归入中...' : '归入当前项目'}
              </button>
            </div>
          ))}

          {state.unassignedScripts.map((sc) => (
            <div
              key={sc.id}
              className="flex items-center justify-between gap-1.5 px-2 py-1.5 rounded bg-white border border-amber-200/80 text-xs"
            >
              <div className="flex items-center gap-1.5 min-w-0">
                <FileCode size={13} className="text-yellow-600 shrink-0" />
                <span className="truncate font-mono" title={sc.name}>
                  {sc.name}
                  {getScriptExtension(sc.language)}
                </span>
              </div>
              <button
                type="button"
                disabled={!state.currentProjectId || assigningId === `sc:${sc.id}`}
                onClick={() => void handleAssignScript(sc.id)}
                title={
                  activeProject
                    ? `归入当前课题「${activeProject.name}」`
                    : '请先选择目标课题项目'
                }
                className="shrink-0 px-2 py-0.5 rounded bg-primary/10 text-primary hover:bg-primary/20 disabled:opacity-40 text-[11px] font-medium transition-colors"
              >
                {assigningId === `sc:${sc.id}` ? '归入中...' : '归入当前项目'}
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// ============ Main FileTree Component ============

export function FileTree() {
  const {
    state,
    setDatasetTreeViewMode,
    uploadReferenceDocument,
    deleteReferenceDocument,
    toggleFolder,
    setActiveTab,
  } = useApp();
  const [showScriptModal, setShowScriptModal] = useState(false);
  const [refUploading, setRefUploading] = useState(false);
  const [refActionError, setRefActionError] = useState<string | null>(null);
  const [deletingRefId, setDeletingRefId] = useState<string | null>(null);
  const [inventoryStudy, setInventoryStudy] = useState<string | null>(null);
  const [inventoryOpen, setInventoryOpen] = useState(false);
  const [inventorySession, setInventorySession] = useState(0);
  const [coverageScope, setCoverageScope] = useState<{ studyName: string; versionName: string } | null>(null);
  const [coverageSession, setCoverageSession] = useState(0);
  const referenceInputRef = useRef<HTMLInputElement | null>(null);

  const openLockInventory = (studyName: string | null) => {
    setInventoryStudy(studyName);
    setInventorySession((session) => session + 1);
    setInventoryOpen(true);
  };
  const openCoverage = (studyName: string, versionName: string) => {
    setCoverageScope({ studyName, versionName });
    setCoverageSession((session) => session + 1);
  };

  // Strictly guarantee only currentProjectId assets enter the active project tree
  const scopedDatasets = useMemo(
    () =>
      state.currentProjectId
        ? state.datasets.filter((d) => d.project_id === state.currentProjectId)
        : [],
    [state.datasets, state.currentProjectId]
  );

  const scopedScripts = useMemo(
    () =>
      state.currentProjectId
        ? state.scripts.filter((s) => s.project_id === state.currentProjectId)
        : [],
    [state.scripts, state.currentProjectId]
  );

  const scopedReferences = useMemo(
    () =>
      state.currentProjectId
        ? state.references.filter((r) => r.project_id === state.currentProjectId)
        : [],
    [state.references, state.currentProjectId]
  );

  const filteredTree = useMemo(
    () =>
      filterProjectAssetTree(
        scopedDatasets,
        scopedScripts,
        state.sidebarSearchQuery,
        state.expandedFolders,
        scopedReferences
      ),
    [
      scopedDatasets,
      scopedScripts,
      scopedReferences,
      state.sidebarSearchQuery,
      state.expandedFolders,
    ]
  );

  const handleOpenReferencePicker = () => {
    setRefActionError(null);
    if (!state.expandedFolders.has('folder-references')) {
      toggleFolder('folder-references');
    }
    referenceInputRef.current?.click();
  };

  const handleReferenceFileSelected = async (
    e: React.ChangeEvent<HTMLInputElement>
  ) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;

    const check = validateClientReferenceFilename(file.name);
    if (!check.valid) {
      setRefActionError(check.errorMessage);
      return;
    }

    setRefActionError(null);
    setRefUploading(true);
    try {
      await uploadReferenceDocument(file);
    } catch (err) {
      setRefActionError(
        err instanceof Error ? err.message : 'Failed to upload reference document'
      );
    } finally {
      setRefUploading(false);
    }
  };

  const handleDeleteReference = async (referenceId: string) => {
    setRefActionError(null);
    setDeletingRefId(referenceId);
    try {
      await deleteReferenceDocument(referenceId);
    } catch (err) {
      setRefActionError(
        err instanceof Error ? err.message : 'Failed to delete reference document'
      );
    } finally {
      setDeletingRefId(null);
    }
  };

  const catalogTree = useMemo(
    () =>
      buildStudyLockCatalogTree({
        datasets: scopedDatasets,
        projectTree: state.projectTree,
        currentProjectId: state.currentProjectId,
        rawQuery: state.sidebarSearchQuery,
        baseExpandedFolders: state.expandedFolders,
      }),
    [
      scopedDatasets,
      state.projectTree,
      state.currentProjectId,
      state.sidebarSearchQuery,
      state.expandedFolders,
    ]
  );

  const isStudyLockMode = state.datasetTreeViewMode === 'study_lock';
  const activeDatasetExpandedFolders = isStudyLockMode
    ? catalogTree.effectiveExpandedFolders
    : filteredTree.effectiveExpandedFolders;

  const uniqueDatasetCount = isStudyLockMode
    ? catalogTree.totalDatasets
    : filteredTree.sourceEntries.length + filteredTree.orphanedDerivedEntries.length;

  const totalActiveSearchMatches = isStudyLockMode
    ? catalogTree.totalMatches +
      filteredTree.visibleScripts.length +
      filteredTree.visibleReferences.length
    : filteredTree.totalMatches;

  return (
    <div className="py-2 flex flex-col min-h-full justify-between">
      <div>
        {!state.currentProjectId ? (
          <div className="px-4 py-6 text-xs text-muted text-center">
            请在顶部选择或新建一个课题项目以查看工作区资产
          </div>
        ) : filteredTree.isSearching && totalActiveSearchMatches === 0 ? (
          <div className="px-4 py-6 text-xs text-muted text-center">
            未找到匹配「{state.sidebarSearchQuery.trim()}」的研究、锁库分期、数据集或脚本
          </div>
        ) : (
          <>
            {/* datasets/ folder */}
            {(!filteredTree.isSearching || uniqueDatasetCount > 0) && (
              <FolderCategory
                folderId="folder-datasets"
                label="datasets"
                icon={<Folder size={16} strokeWidth={1.5} className="text-blue-500" />}
                iconOpen={<FolderOpen size={16} strokeWidth={1.5} className="text-blue-500" />}
                badge={`${uniqueDatasetCount}`}
                defaultExpanded={true}
                effectiveExpandedFolders={activeDatasetExpandedFolders}
                isSearching={filteredTree.isSearching}
              >
                {/* Study > Lock Version View Switcher */}
                <div
                  data-testid="dataset-tree-mode-switcher"
                  className="pr-2 py-1"
                  style={{ paddingLeft: 8 + INDENT_SIZE }}
                >
                  <div className="grid grid-cols-2 gap-1 p-0.5 rounded-md bg-surface border border-border text-[11px]">
                    <button
                      type="button"
                      data-testid="tree-mode-default-btn"
                      aria-pressed={!isStudyLockMode}
                      onClick={() => setDatasetTreeViewMode('default')}
                      className={`px-2 py-1 rounded flex items-center justify-center gap-1 transition-colors cursor-pointer ${
                        !isStudyLockMode
                          ? 'bg-background text-primary font-semibold shadow-2xs'
                          : 'text-muted hover:text-foreground'
                      }`}
                    >
                      <Database size={11} />
                      <span>默认视图</span>
                    </button>
                    <button
                      type="button"
                      data-testid="tree-mode-study-lock-btn"
                      aria-pressed={isStudyLockMode}
                      onClick={() => setDatasetTreeViewMode('study_lock')}
                      title="按「研究 > 锁库分期 > 数据集」三级目录树归类浏览"
                      className={`px-2 py-1 rounded flex items-center justify-center gap-1 transition-colors cursor-pointer ${
                        isStudyLockMode
                          ? 'bg-background text-primary font-semibold shadow-2xs'
                          : 'text-muted hover:text-foreground'
                      }`}
                    >
                      <FolderTree size={11} />
                      <span>研究分期</span>
                    </button>
                  </div>
                  {isStudyLockMode && (
                    <button
                      type="button"
                      data-testid="lock-inventory-open-header"
                      onClick={() => {
                        const firstCategorized = catalogTree.studies.find(
                          (study) => !study.isUncategorized
                        );
                        openLockInventory(firstCategorized?.studyName ?? null);
                      }}
                      className="mt-1 flex w-full items-center justify-center gap-1 rounded-md border border-indigo-200 bg-indigo-50/70 px-2 py-1 text-[11px] font-medium text-indigo-800 hover:bg-indigo-100/80"
                    >
                      <GitCompare size={12} />
                      锁库清单对比
                    </button>
                  )}
                </div>

                {uniqueDatasetCount === 0 ? (
                  <div
                    className="px-3 py-2 text-xs text-muted italic"
                    style={{ paddingLeft: 8 + INDENT_SIZE }}
                  >
                    No datasets yet
                  </div>
                ) : isStudyLockMode ? (
                  <div data-testid="study-lock-catalog-tree">
                    {catalogTree.studies.map((studyGroup) => (
                      <CatalogStudyFolder
                        key={studyGroup.folderId}
                        studyGroup={studyGroup}
                        depth={1}
                        effectiveExpandedFolders={catalogTree.effectiveExpandedFolders}
                        isSearching={catalogTree.isSearching}
                        onCompare={openLockInventory}
                        onCoverage={openCoverage}
                      />
                    ))}
                  </div>
                ) : (
                  <>
                    {filteredTree.sourceEntries.map((entry) => (
                      <SourceDatasetItem
                        key={entry.dataset.id}
                        entry={entry}
                        depth={1}
                        effectiveExpandedFolders={filteredTree.effectiveExpandedFolders}
                        isSearching={filteredTree.isSearching}
                      />
                    ))}
                    {filteredTree.orphanedDerivedEntries.map((entry) => (
                      <DerivedDatasetItem
                        key={entry.dataset.id}
                        dataset={entry.dataset}
                        visibleFiles={entry.visibleFiles}
                        depth={1}
                        effectiveExpandedFolders={filteredTree.effectiveExpandedFolders}
                        isSearching={filteredTree.isSearching}
                      />
                    ))}
                  </>
                )}
              </FolderCategory>
            )}

            {/* scripts/ folder */}
            {(!filteredTree.isSearching || filteredTree.visibleScripts.length > 0) && (
              <FolderCategory
                folderId="folder-scripts"
                label="scripts"
                icon={<Folder size={16} strokeWidth={1.5} className="text-yellow-600" />}
                iconOpen={<FolderOpen size={16} strokeWidth={1.5} className="text-yellow-600" />}
                badge={`${filteredTree.visibleScripts.length}`}
                defaultExpanded={true}
                effectiveExpandedFolders={filteredTree.effectiveExpandedFolders}
                isSearching={filteredTree.isSearching}
                onAdd={state.currentProjectId ? () => setShowScriptModal(true) : undefined}
              >
                {filteredTree.visibleScripts.length === 0 ? (
                  <div
                    className="px-3 py-2 text-xs text-muted italic"
                    style={{ paddingLeft: 8 + INDENT_SIZE }}
                  >
                    No scripts yet
                  </div>
                ) : (
                  filteredTree.visibleScripts.map((script) => (
                    <ScriptItem key={script.id} script={script} depth={1} />
                  ))
                )}
              </FolderCategory>
            )}

            {/* references/ folder (Protocol & SAP Reference Library, PIS-F15 / ICDE#15) */}
            {(!filteredTree.isSearching || filteredTree.visibleReferences.length > 0) && (
              <FolderCategory
                folderId="folder-references"
                label="references"
                icon={<Folder size={16} strokeWidth={1.5} className="text-orange-500" />}
                iconOpen={
                  <FolderOpen size={16} strokeWidth={1.5} className="text-orange-500" />
                }
                badge={`${filteredTree.visibleReferences.length}`}
                defaultExpanded={scopedReferences.length > 0}
                effectiveExpandedFolders={filteredTree.effectiveExpandedFolders}
                isSearching={filteredTree.isSearching}
                onAdd={state.currentProjectId ? handleOpenReferencePicker : undefined}
              >
                <div className="space-y-1">
                  {state.currentProjectId && !filteredTree.isSearching && (
                    <div
                      className="pr-2 py-1"
                      style={{ paddingLeft: 8 + INDENT_SIZE }}
                    >
                      <button
                        type="button"
                        data-testid="upload-reference-btn"
                        disabled={refUploading}
                        onClick={handleOpenReferencePicker}
                        className="w-full flex items-center justify-center gap-1.5 px-2.5 py-1 rounded-md border border-dashed border-orange-300 bg-orange-50/50 text-orange-800 hover:bg-orange-100/60 text-xs font-medium transition-colors disabled:opacity-50"
                      >
                        <Upload size={12} />
                        <span>{refUploading ? 'Uploading...' : '+ Upload Reference'}</span>
                      </button>
                    </div>
                  )}

                  {refActionError && (
                    <div
                      role="alert"
                      data-testid="reference-upload-error"
                      className="mx-2 p-2 rounded bg-red-50 border border-red-200 text-red-700 text-[11px] flex items-start gap-1.5"
                    >
                      <AlertCircle size={12} className="shrink-0 mt-0.5" />
                      <span className="break-words">{refActionError}</span>
                    </div>
                  )}

                  {filteredTree.visibleReferences.length === 0 ? (
                    <div
                      className="px-3 py-2 text-xs text-muted italic"
                      style={{ paddingLeft: 8 + INDENT_SIZE }}
                    >
                      No references yet (.md, .txt, .pdf, .docx, .json)
                    </div>
                  ) : (
                    filteredTree.visibleReferences.map((refDoc) => (
                      <ReferenceItem
                        key={refDoc.id}
                        reference={refDoc}
                        depth={1}
                        onDelete={(id) => void handleDeleteReference(id)}
                        deletingId={deletingRefId}
                      />
                    ))
                  )}
                </div>
              </FolderCategory>
            )}

            {/* Collapse unmatched reports branch automatically during active search */}
            {!filteredTree.isSearching && (
              <FolderCategory
                folderId="folder-reports"
                label="reports"
                icon={<Folder size={16} strokeWidth={1.5} className="text-red-500" />}
                iconOpen={<FolderOpen size={16} strokeWidth={1.5} className="text-red-500" />}
                defaultExpanded={false}
                effectiveExpandedFolders={filteredTree.effectiveExpandedFolders}
                isSearching={false}
              >
                <button type="button" onClick={() => setActiveTab('reports')}
                  className="px-3 py-2 text-xs text-primary text-left"
                  style={{ paddingLeft: 8 + INDENT_SIZE }}>
                  打开溯源报告工作区
                </button>
              </FolderCategory>
            )}
          </>
        )}
      </div>

      {/* Dedicated Unassigned Legacy Pool — strictly separated from active project tree */}
      <UnassignedAssetsSection />

      <input
        ref={referenceInputRef}
        type="file"
        data-testid="reference-file-input"
        accept={REFERENCE_FILE_ACCEPT_ATTR}
        onChange={(e) => void handleReferenceFileSelected(e)}
        className="hidden"
      />

      <ScriptCreateModal
        isOpen={showScriptModal}
        onClose={() => setShowScriptModal(false)}
      />

      {inventoryOpen && (
        <LockInventoryCompareModal
          key={`${inventorySession}:${inventoryStudy ?? ''}`}
          initialStudyName={inventoryStudy}
          onClose={() => setInventoryOpen(false)}
        />
      )}
      {coverageScope && (
        <SubjectCoverageModal
          key={coverageSession}
          studyName={coverageScope.studyName}
          versionName={coverageScope.versionName}
          onClose={() => setCoverageScope(null)}
        />
      )}
    </div>
  );
}
