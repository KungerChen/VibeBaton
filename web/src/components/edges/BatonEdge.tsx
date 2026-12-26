import './BatonEdge.css';
import { memo } from 'react';
import { BaseEdge, EdgeLabelRenderer, getBezierPath, type EdgeProps } from '@xyflow/react';
import { useI18n } from '../../i18n';
import { translateHandle } from '../../i18n/presets';
import { useReducedMotion } from '../../lib/motion';

export type CanvasRunState = 'running' | 'paused' | 'failed' | 'complete';
/** Only `flowing` edges may animate; CanvasWorkspace derives the state for every edge. */
export type EdgeVisualState = 'flowing' | 'active' | 'paused' | 'failed' | 'static';
export const MAX_FLOWING_EDGES = 6;

export type EdgeSemanticTone = 'normal' | 'retry' | 'escalate';

export const EDGE_TONE_COLORS: Record<
  EdgeSemanticTone,
  { active: string; traversed: string; labelBg: string }
> = {
  normal: {
    active: 'var(--edge-normal-active)',
    traversed: 'var(--edge-normal-traversed)',
    labelBg: 'var(--status-progress-soft)',
  },
  retry: {
    active: 'var(--edge-retry-active)',
    traversed: 'var(--edge-retry-traversed)',
    labelBg: 'var(--status-progress-soft)',
  },
  escalate: {
    active: 'var(--edge-escalate-active)',
    traversed: 'var(--edge-escalate-traversed)',
    labelBg: 'var(--status-progress-soft)',
  },
};

export function edgeSemanticTone(sourceHandle?: string | null): EdgeSemanticTone {
  if (sourceHandle === 'escalate') return 'escalate';
  if (sourceHandle === 'fail' || sourceHandle === 'minor_fix' || sourceHandle === 'reject') {
    return 'retry';
  }
  return 'normal';
}

export const BatonEdge = memo(function BatonEdge({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  sourceHandleId,
  label,
  markerEnd,
  style,
  selected,
  data,
}: EdgeProps) {
  const { locale } = useI18n();
  const reducedMotion = useReducedMotion();
  const [edgePath, labelX, labelY] = getBezierPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
  });
  const localizedLabel = typeof label === 'string' ? translateHandle(label, locale) : label;

  const edgeData = (data ?? {}) as {
    active?: boolean;
    traversed?: boolean;
    semanticTone?: EdgeSemanticTone;
    visualState?: EdgeVisualState;
  };
  const visualState = edgeData.visualState ?? (edgeData.active ? 'active' : 'static');
  const active = visualState === 'flowing' || visualState === 'active';
  const traversed = Boolean(edgeData.traversed);
  const tone = edgeData.semanticTone ?? edgeSemanticTone(sourceHandleId);
  const palette = EDGE_TONE_COLORS[tone];
  const stroke = active ? palette.active
    : visualState === 'failed' ? 'var(--status-failed)'
    : visualState === 'paused' ? 'var(--border-strong)'
    : traversed ? palette.traversed : 'var(--muted-foreground)';
  const strokeWidth = visualState !== 'static' ? 3 : traversed ? 2.5 : 1.35;

  return (
    <>
      <BaseEdge
        id={id}
        path={edgePath}
        markerEnd={markerEnd}
        style={{
          ...style,
          stroke,
          strokeWidth,
          strokeDasharray: visualState === 'paused' ? '8 5' : visualState === 'failed' ? 'none' : style?.strokeDasharray,
          filter: active ? `drop-shadow(0 0 6px ${palette.active})` : undefined,
        }}
      />
      {visualState === 'flowing' && !reducedMotion && (
        <g className="baton-edge__particles" aria-hidden="true">
          <circle r={7.5} fill={palette.active} opacity={0.28}>
            <animateMotion dur="0.85s" repeatCount="indefinite" path={edgePath} />
          </circle>
          <circle r={4} fill={palette.active} opacity={0.98}>
            <animateMotion dur="0.85s" repeatCount="indefinite" path={edgePath} />
          </circle>
        </g>
      )}
      {Boolean(label) && (
        <EdgeLabelRenderer>
          <div
            className={`baton-edge__label baton-edge__label--${tone}${
              active ? ' baton-edge__label--active' : ''
            }${selected ? ' baton-edge__label--selected' : ''} nopan`}
            style={{
              backgroundColor: active ? palette.labelBg : undefined,
              transform: `translate(-50%, -50%) translate(${labelX}px,${labelY}px)`,
            }}
          >
            {localizedLabel}
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  );
});
