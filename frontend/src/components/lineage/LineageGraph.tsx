import { useMemo, useState } from 'react';
import { RotateCcw, ZoomIn, ZoomOut } from 'lucide-react';
import { LineageNode } from './LineageNode';
import { LineageEdge } from './LineageEdge';
import { computeLineageLayout } from '../../utils/lineageLayout';
import type { Dataset, DatasetLineage, ProjectLineageGraph } from '../../types';

interface LineageGraphProps {
  lineageData?: DatasetLineage | null;
  projectGraph?: ProjectLineageGraph | null;
  focusDatasetId?: string | null;
  centerNodeRequest?: { nodeId: string; seq: number } | null;
  datasets: Dataset[];
  onNodeClick: (id: string) => void;
}

const MIN_ZOOM = 0.65;
const MAX_ZOOM = 1.85;
const ZOOM_STEP = 0.2;

export function LineageGraph({
  lineageData,
  projectGraph,
  focusDatasetId,
  centerNodeRequest = null,
  datasets,
  onNodeClick,
}: LineageGraphProps) {
  const [zoom, setZoom] = useState(1);
  const [dismissedCenterSeq, setDismissedCenterSeq] = useState<number>(0);

  const layout = useMemo(
    () =>
      computeLineageLayout({
        lineageData,
        projectGraph,
        focusDatasetId,
        datasets,
      }),
    [lineageData, projectGraph, focusDatasetId, datasets]
  );

  const activeCenteredNode = useMemo(() => {
    if (!centerNodeRequest || centerNodeRequest.seq <= dismissedCenterSeq) {
      return null;
    }
    return layout.nodes.find((n) => n.id === centerNodeRequest.nodeId) ?? null;
  }, [centerNodeRequest, dismissedCenterSeq, layout.nodes]);

  const viewBox = useMemo(() => {
    const { minX, minY, width, height } = layout.bounds;
    const centerX = activeCenteredNode
      ? activeCenteredNode.x + activeCenteredNode.width / 2
      : minX + width / 2;
    const centerY = activeCenteredNode
      ? activeCenteredNode.y + activeCenteredNode.height / 2
      : minY + height / 2;
    const scaledWidth = width / zoom;
    const scaledHeight = height / zoom;
    return `${centerX - scaledWidth / 2} ${
      centerY - scaledHeight / 2
    } ${scaledWidth} ${scaledHeight}`;
  }, [activeCenteredNode, layout.bounds, zoom]);

  if (layout.nodes.length === 0) {
    return (
      <div className="flex items-center justify-center h-full text-muted text-sm">
        No lineage data available
      </div>
    );
  }

  const handleZoomIn = () =>
    setZoom((z) => Math.min(MAX_ZOOM, Math.round((z + ZOOM_STEP) * 100) / 100));
  const handleZoomOut = () =>
    setZoom((z) => Math.max(MIN_ZOOM, Math.round((z - ZOOM_STEP) * 100) / 100));
  const handleZoomReset = () => {
    setZoom(1);
    if (centerNodeRequest) {
      setDismissedCenterSeq(centerNodeRequest.seq);
    }
  };

  return (
    <div className="relative w-full h-full select-none">
      <svg
        viewBox={viewBox}
        preserveAspectRatio="xMidYMid meet"
        className="w-full h-full"
        style={{ minHeight: '320px' }}
      >
        <defs>
          <pattern id="lineage-grid" width="36" height="36" patternUnits="userSpaceOnUse">
            <path
              d="M 36 0 L 0 0 0 36"
              fill="none"
              stroke="#F3F4F6"
              strokeWidth="0.75"
            />
          </pattern>
        </defs>
        <rect
          x={layout.bounds.minX - 600}
          y={layout.bounds.minY - 600}
          width={layout.bounds.width + 1200}
          height={layout.bounds.height + 1200}
          fill="url(#lineage-grid)"
        />

        {/* Hop-by-hop directed edges (rendered behind nodes) */}
        {layout.edges.map((edge) => (
          <LineageEdge
            key={edge.id}
            id={edge.id}
            fromX={edge.fromX}
            fromY={edge.fromY}
            toX={edge.toX}
            toY={edge.toY}
            relationship={edge.relationship}
            scriptName={edge.scriptName}
            orientation={edge.orientation}
          />
        ))}

        {/* Layered DAG dataset nodes */}
        {layout.nodes.map((node) => (
          <LineageNode
            key={node.id}
            id={node.id}
            name={node.name}
            type={node.type}
            version={node.version}
            rowCount={node.rowCount}
            columnCount={node.columnCount}
            scriptName={node.scriptName}
            isFocused={node.isFocused}
            isStale={node.isStale}
            staleReason={node.staleReason}
            x={node.x}
            y={node.y}
            onClick={onNodeClick}
          />
        ))}
      </svg>

      {/* Bottom-left Legend overlay (fixed in viewport, never clipped by viewBox zoom) */}
      <div className="absolute left-3 bottom-3 bg-white/95 backdrop-blur-sm border border-border rounded-lg px-3 py-2 shadow-sm text-xs text-muted flex flex-wrap items-center gap-x-4 gap-y-1.5 pointer-events-none">
        <span className="font-semibold text-foreground">Legend</span>
        <span className="inline-flex items-center gap-1.5">
          <span className="w-3 h-3 rounded-full bg-blue-50 border border-blue-500 inline-block" />
          <span>RAW (0o444)</span>
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="w-3 h-3 rounded-sm bg-orange-50 border border-orange-500 inline-block" />
          <span>DERIVED</span>
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="px-1 py-0.2 rounded bg-amber-100 border border-amber-400 text-[9px] font-semibold text-amber-900 leading-tight">
            STALE
          </span>
          <span>Upstream updated</span>
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="w-4 border-t-2 border-dashed border-indigo-500 inline-block" />
          <span>version_of</span>
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="w-4 border-t-2 border-orange-600 inline-block" />
          <span>derived_from (script)</span>
        </span>
      </div>

      {/* Bottom-right Zoom & Fit controls */}
      <div className="absolute right-3 bottom-3 bg-white/95 backdrop-blur-sm border border-border rounded-lg p-1 shadow-sm flex items-center gap-1">
        <button
          type="button"
          onClick={handleZoomOut}
          disabled={zoom <= MIN_ZOOM}
          title="缩小视图 (Zoom Out)"
          className="p-1.5 rounded hover:bg-surface text-muted hover:text-foreground disabled:opacity-40 cursor-pointer"
        >
          <ZoomOut size={14} />
        </button>
        <button
          type="button"
          onClick={handleZoomReset}
          title="重置自适应视图 (Fit View)"
          className="px-2 py-1 rounded hover:bg-surface text-xs font-mono text-foreground flex items-center gap-1 cursor-pointer"
        >
          <RotateCcw size={12} />
          <span>{Math.round(zoom * 100)}%</span>
        </button>
        <button
          type="button"
          onClick={handleZoomIn}
          disabled={zoom >= MAX_ZOOM}
          title="放大视图 (Zoom In)"
          className="p-1.5 rounded hover:bg-surface text-muted hover:text-foreground disabled:opacity-40 cursor-pointer"
        >
          <ZoomIn size={14} />
        </button>
      </div>
    </div>
  );
}
