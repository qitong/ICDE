import type { LineageEdgeRelationship } from '../../types';

interface LineageEdgeProps {
  id: string;
  fromX: number;
  fromY: number;
  toX: number;
  toY: number;
  relationship: LineageEdgeRelationship;
  scriptName?: string | null;
  orientation?: 'horizontal' | 'vertical' | 'back_edge' | 'self_loop';
}

export function LineageEdge({
  id,
  fromX,
  fromY,
  toX,
  toY,
  relationship,
  scriptName,
  orientation = 'horizontal',
}: LineageEdgeProps) {
  const isVersion = relationship === 'version_of';
  const strokeColor = isVersion ? '#6366F1' : '#EA580C';
  const markerId = `arrow-${relationship}-${id.replace(/[^a-zA-Z0-9_-]/g, '_')}`;

  let path: string;
  let labelX: number;
  let labelY: number;

  if (orientation === 'self_loop') {
    path = `M ${fromX} ${fromY} C ${fromX + 10} ${fromY - 36}, ${toX + 38} ${
      toY - 34
    }, ${toX} ${toY}`;
    labelX = toX + 18;
    labelY = fromY - 24;
  } else if (orientation === 'vertical') {
    const midY = (fromY + toY) / 2;
    path = `M ${fromX} ${fromY} L ${toX} ${toY}`;
    labelX = (fromX + toX) / 2;
    labelY = midY;
  } else if (orientation === 'back_edge') {
    if (Math.abs(fromX - toX) < 10) {
      // Vertical cycle back-edge bowed cleanly to the right
      const bowX = Math.max(fromX, toX) + 42;
      path = `M ${fromX} ${fromY} C ${bowX} ${fromY}, ${bowX} ${toY}, ${toX} ${toY}`;
      labelX = bowX - 6;
      labelY = (fromY + toY) / 2;
    } else {
      // Horizontal cycle back-edge bowed cleanly underneath
      const bowY = Math.max(fromY, toY) + 46;
      path = `M ${fromX} ${fromY} C ${fromX} ${bowY}, ${toX} ${bowY}, ${toX} ${toY}`;
      labelX = (fromX + toX) / 2;
      labelY = bowY - 8;
    }
  } else {
    // Standard horizontal left-to-right cubic Bezier curve
    const dx = Math.max(40, Math.abs(toX - fromX) * 0.48);
    path = `M ${fromX} ${fromY} C ${fromX + dx} ${fromY}, ${
      toX - dx
    } ${toY}, ${toX} ${toY}`;
    labelX = (fromX + toX) / 2;
    labelY = (fromY + toY) / 2;
  }

  const badgeText = scriptName
    ? scriptName.length > 22
      ? `${scriptName.slice(0, 20)}..`
      : scriptName
    : isVersion
    ? 'version_of'
    : null;

  const badgeWidth = badgeText ? Math.max(58, badgeText.length * 5.7 + 14) : 0;
  const tooltip = scriptName
    ? `${relationship} via ${scriptName}`
    : relationship;

  return (
    <g>
      <title>{tooltip}</title>
      <defs>
        <marker
          id={markerId}
          viewBox="0 0 10 10"
          refX="8.8"
          refY="5"
          markerWidth="6.5"
          markerHeight="6.5"
          orient="auto-start-reverse"
        >
          <path d="M 0 0.5 L 10 5 L 0 9.5 z" fill={strokeColor} />
        </marker>
      </defs>

      <path
        d={path}
        fill="none"
        stroke={strokeColor}
        strokeWidth={1.75}
        strokeDasharray={isVersion ? '6 3' : undefined}
        markerEnd={`url(#${markerId})`}
      />

      {badgeText && (
        <g transform={`translate(${labelX - badgeWidth / 2}, ${labelY - 9})`}>
          <rect
            width={badgeWidth}
            height={18}
            rx={9}
            fill="#FFFFFF"
            stroke={isVersion ? '#C7D2FE' : '#FED7AA'}
            strokeWidth={1}
          />
          <text
            x={badgeWidth / 2}
            y={12.2}
            fill={isVersion ? '#4338CA' : '#9A3412'}
            fontSize={8.5}
            fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
            fontWeight={600}
            textAnchor="middle"
          >
            {badgeText}
          </text>
        </g>
      )}
    </g>
  );
}
