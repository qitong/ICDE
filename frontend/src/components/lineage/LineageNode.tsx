import { Database, FunctionSquare, AlertTriangle } from 'lucide-react';
import type { DatasetType } from '../../types';
import {
  LINEAGE_NODE_HEIGHT,
  LINEAGE_NODE_WIDTH,
} from '../../utils/lineageLayout';

interface LineageNodeProps {
  id: string;
  name: string;
  type: DatasetType;
  version?: string | null;
  rowCount?: number | null;
  columnCount?: number | null;
  scriptName?: string | null;
  isFocused: boolean;
  isStale?: boolean;
  staleReason?: string | null;
  x: number;
  y: number;
  onClick: (id: string) => void;
}

export function LineageNode({
  id,
  name,
  type,
  version,
  rowCount,
  columnCount,
  scriptName,
  isFocused,
  isStale,
  staleReason,
  x,
  y,
  onClick,
}: LineageNodeProps) {
  const isRaw = type === 'RAW';

  const getFillColor = () => {
    if (isFocused) return '#E42313';
    return isRaw ? '#EFF6FF' : '#FFF7ED';
  };

  const getStrokeColor = () => {
    if (isFocused) return '#B91C1C';
    if (isStale) return '#F59E0B';
    return isRaw ? '#3B82F6' : '#F97316';
  };

  const getTextColor = () => (isFocused ? '#FFFFFF' : '#111827');
  const getSubTextColor = () => (isFocused ? 'rgba(255,255,255,0.88)' : '#6B7280');
  const getIconColor = () => {
    if (isFocused) return '#FFFFFF';
    return isRaw ? '#2563EB' : '#EA580C';
  };

  const displayName = name.length > 23 ? `${name.slice(0, 21)}...` : name;

  const metaParts: string[] = [];
  if (version) metaParts.push(version);
  if (typeof rowCount === 'number') metaParts.push(`N=${rowCount}`);
  if (typeof columnCount === 'number') metaParts.push(`${columnCount} cols`);
  const subtitle =
    metaParts.length > 0
      ? metaParts.join(' · ')
      : isRaw
      ? 'Locked RAW source'
      : 'Derived dataset';

  const tooltipLines = [
    `${name} (${type})`,
    subtitle,
    scriptName ? `Script: ${scriptName}` : null,
    isStale
      ? staleReason
        ? `Status: Stale — ${staleReason}`
        : 'Status: Stale'
      : null,
  ]
    .filter(Boolean)
    .join('\n');

  const badgeWidth = isRaw ? 34 : 50;

  return (
    <g
      className="cursor-pointer"
      transform={`translate(${x - LINEAGE_NODE_WIDTH / 2}, ${y - LINEAGE_NODE_HEIGHT / 2})`}
      onClick={() => onClick(id)}
      role="button"
      aria-label={`Dataset node ${name}`}
    >
      <title>{tooltipLines}</title>

      {/* Focus outer halo */}
      {isFocused && (
        <rect
          x={-4}
          y={-4}
          width={LINEAGE_NODE_WIDTH + 8}
          height={LINEAGE_NODE_HEIGHT + 8}
          rx={isRaw ? 24 : 14}
          fill="none"
          stroke="#FCA5A5"
          strokeWidth={2}
        />
      )}

      {/* Node card */}
      <rect
        width={LINEAGE_NODE_WIDTH}
        height={LINEAGE_NODE_HEIGHT}
        rx={isRaw ? 20 : 10}
        fill={getFillColor()}
        stroke={getStrokeColor()}
        strokeWidth={isFocused ? 2.5 : 1.5}
        strokeDasharray={isStale ? '4 2' : undefined}
      />

      {/* Icon */}
      <g transform="translate(12, 14)">
        {isRaw ? (
          <Database size={18} color={getIconColor()} />
        ) : (
          <FunctionSquare size={18} color={getIconColor()} />
        )}
      </g>

      {/* Full readable dataset name */}
      <text
        x={36}
        y={26}
        fill={getTextColor()}
        fontSize={11.5}
        fontFamily="Inter, system-ui, sans-serif"
        fontWeight={isFocused ? 700 : 600}
      >
        {displayName}
      </text>

      {/* Subtitle: version + row/col summary */}
      <text
        x={36}
        y={46}
        fill={getSubTextColor()}
        fontSize={9.5}
        fontFamily="Inter, system-ui, sans-serif"
      >
        {subtitle}
      </text>

      {/* Yellow STALE pill badge + icon */}
      {isStale && (
        <g
          transform={`translate(${LINEAGE_NODE_WIDTH - 62}, 6)`}
          data-testid={`lineage-stale-badge-${id}`}
        >
          <rect
            width={54}
            height={15}
            rx={4}
            fill="#FEF3C7"
            stroke="#F59E0B"
            strokeWidth={1}
          />
          <g transform="translate(4, 2)">
            <AlertTriangle size={10.5} color="#B45309" />
          </g>
          <text
            x={33}
            y={10.5}
            fill="#92400E"
            fontSize={8}
            fontWeight={700}
            fontFamily="Inter, system-ui, sans-serif"
            textAnchor="middle"
          >
            STALE
          </text>
        </g>
      )}

      {/* RAW / DERIVED pill badge */}
      <g
        transform={`translate(${LINEAGE_NODE_WIDTH - badgeWidth - 10}, ${
          LINEAGE_NODE_HEIGHT - 20
        })`}
      >
        <rect
          width={badgeWidth}
          height={14}
          rx={4}
          fill={
            isFocused
              ? 'rgba(255,255,255,0.22)'
              : isRaw
              ? '#DBEAFE'
              : '#FFEDD5'
          }
        />
        <text
          x={badgeWidth / 2}
          y={10}
          fill={isFocused ? '#FFFFFF' : isRaw ? '#1D4ED8' : '#C2410C'}
          fontSize={8}
          fontWeight={600}
          fontFamily="Inter, system-ui, sans-serif"
          textAnchor="middle"
        >
          {type}
        </text>
      </g>
    </g>
  );
}
