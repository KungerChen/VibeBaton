import './BatonNode.css';
import { memo } from 'react';
import { Handle, Position, type Node, type NodeProps } from '@xyflow/react';
import {
  CircleAlert,
  Check,
  Clock,
  Compass,
  Eye,
  GitFork,
  Hammer,
  Merge,
  ShieldCheck,
  UserCheck,
  type LucideIcon,
} from 'lucide-react';
import { computeLiveSeconds, formatLiveDuration } from '../../engine/liveClock';
import type { SceneDomain } from '../../api/client';
import { useI18n } from '../../i18n';
import { formatProviderDisplay, translateHandle, translatePresetText, translateRole } from '../../i18n/presets';
import { cn } from '../../lib/utils';
import {
  tierForNodeType,
  type ExecutionState,
  type NodeTimingConfig,
  type NodeType,
} from '../../types/graph';
import {
  BaseNode,
  BaseNodeContent,
  BaseNodeFooter,
  BaseNodeHeader,
  BaseNodeHeaderTitle,
  NodeStatusBadge,
} from '../ui/base-node';
import { getReadinessState, type ModelPinFields, type ProviderHealthMap } from './readiness';

export type BatonNodeData = ModelPinFields & NodeTimingConfig & {
  label: string;
  nodeType: NodeType;
  role?: string;
  provider?: string;
  model?: string;
  showReadiness?: boolean;
  providerHealth?: ProviderHealthMap;
  readinessProvider?: string;
  readinessTime?: number;
  max_loops?: number;
  concurrency?: number;
  reviewer_provider?: string;
  reviewer_model?: string;
  review_state?: 'running' | 'passed' | 'rejected';
  domain?: SceneDomain;
  /** What the models chosen by hand for this run are; set only on nodes that have such a choice. */
  manual_models?: string;
  /** 这一步在等用户决定，徽标不能写成「运行中」。 */
  waiting_for_user?: boolean;
  state: ExecutionState;
  server_now?: number;
  now_epoch_sec?: number;
};

export type BatonFlowNode = Node<BatonNodeData, 'baton'>;

export const NODE_ICONS: Record<NodeType, LucideIcon> = {
  planner_node: Compass,
  router_node: GitFork,
  worker_node: Hammer,
  gate_node: ShieldCheck,
  reviewer_node: Eye,
  merge_node: Merge,
  human_gate_node: UserCheck,
};

// The presets also connect to planner rfc/out and reviewer pass/minor_fix.
export const NODE_HANDLES: Record<NodeType, { targets: string[]; sources: string[] }> = {
  planner_node: { targets: ['in'], sources: ['dag', 'critical', 'routine', 'rfc', 'out'] },
  router_node: { targets: ['in'], sources: ['critical', 'routine', 'out'] },
  worker_node: { targets: ['in', 'fix'], sources: ['out'] },
  gate_node: { targets: ['in'], sources: ['pass', 'fail', 'escalate'] },
  reviewer_node: { targets: ['in'], sources: ['approve', 'reject', 'escalate', 'pass', 'minor_fix'] },
  merge_node: { targets: ['in'], sources: ['out'] },
  human_gate_node: { targets: ['in'], sources: ['approve', 'reject'] },
};

const STATE_BADGE_VARIANT = {
  active: 'progress',
  retrying: 'progress',
  escalated: 'progress',
  passed: 'secondary',
  failed: 'failed',
} as const satisfies Record<Exclude<ExecutionState, 'idle'>, string>;

const READINESS_ICONS = { ready: Check, cooldown: Clock, missing: CircleAlert };

export const BatonNode = memo(function BatonNode({ data, isConnectable, selected }: NodeProps<BatonFlowNode>) {
  const { locale, messages } = useI18n();
  const { label, nodeType, role, provider, model, max_loops: maxLoops, concurrency, state = 'idle' } = data;
  const tier = tierForNodeType(nodeType, role);
  const Icon = NODE_ICONS[nodeType];
  const { targets, sources } = NODE_HANDLES[nodeType];
  const pinnedModel = data.pinned ? data.assigned_model?.trim() : undefined;
  const modelLabel = pinnedModel || (model && (provider ? `${formatProviderDisplay(provider)} / ${model}` : model));
  const parallelCount = concurrency !== undefined && concurrency > 1 ? concurrency : undefined;
  const reviewerModel = data.reviewer_model
    && (data.reviewer_provider ? `${formatProviderDisplay(data.reviewer_provider)} / ${data.reviewer_model}` : data.reviewer_model);
  const reviewMark = data.review_state === 'passed' ? ' ✓' : data.review_state === 'rejected' ? ' ✗' : '';
  const waiting = data.waiting_for_user === true;
  const stateText = waiting ? messages.guided.relay.waitingForYou : state !== 'idle' ? messages.nodeStates[state] : undefined;
  const localizedLabel = translatePresetText(label, locale);
  const localizedRole = role ? translateRole(role, locale) : undefined;
  const domainLabel = data.domain ? messages.guided.m3.lineup.sceneMode.domains[data.domain] : undefined;
  const nodeTypeLabel = messages.nodeTypes[nodeType];
  const showReadiness = data.showReadiness !== false;
  const readinessProvider = data.readinessProvider ?? provider?.trim();
  const requiresProvider = readinessProvider || role?.trim() || nodeType === 'planner_node' || nodeType === 'worker_node';
  const readiness = showReadiness && requiresProvider
    ? getReadinessState(data.providerHealth?.get(readinessProvider ?? ''), data.readinessTime ?? Date.now())
    : 'ready';
  const ReadinessIcon = READINESS_ICONS[readiness];
  const readinessLabel = messages.nodeReadiness.statuses[readiness];
  const { duration_sec: durationSec, server_now: serverNow, now_epoch_sec: nowEpochSec } = data;
  const timingActive = Boolean(data.is_timing_active);
  const tickActive = timingActive && Number.isFinite(data.started_at)
    && nowEpochSec !== undefined && Number.isFinite(serverNow);
  // The snapshot duration already includes elapsed time through server_now.
  const displaySec = computeLiveSeconds(durationSec ?? 0, serverNow, tickActive, nowEpochSec ?? 0);
  const showTiming = durationSec !== undefined || timingActive;

  return (
    <BaseNode
      className={cn(
        'baton-node w-[272px]',
        `baton-node--${state}`,
        selected && 'baton-node--selected',
      )}
    >
      {targets.map((id, index) => (
        <Handle
          key={id}
          className="baton-node__handle"
          type="target"
          position={Position.Left}
          id={id}
          isConnectable={isConnectable}
          style={{ top: `${(100 * (index + 1)) / (targets.length + 1)}%` }}
        />
      ))}

      <BaseNodeHeader>
        <div
          className="baton-node__squircle flex h-8 w-8 shrink-0 items-center justify-center rounded-xl"
          aria-hidden="true"
        >
          <Icon size={16} />
        </div>

        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5 mb-0.5">
            <span className="baton-node__tier">
              {tier} · {nodeTypeLabel}
            </span>
            {stateText && (
              <NodeStatusBadge
                variant={waiting || state === 'idle' ? 'waiting' : STATE_BADGE_VARIANT[state]}
                className={waiting ? undefined : state === 'active' ? 'baton-node__badge--active' : state === 'passed' ? 'baton-node__badge--passed' : undefined}
              >
                <span>{stateText}</span>
              </NodeStatusBadge>
            )}
            {data.manual_models && (
              <NodeStatusBadge variant="outline" title={data.manual_models} data-manual-models="true">
                {messages.nodeCard.manual}
              </NodeStatusBadge>
            )}
          </div>
          <BaseNodeHeaderTitle title={localizedLabel}>
            {localizedLabel}
          </BaseNodeHeaderTitle>
        </div>
        {showReadiness && (
          <span
            className={cn('baton-node__readiness', `baton-node__readiness--${readiness}`)}
            role="img"
            aria-label={readinessLabel}
            title={readinessLabel}
          >
            <ReadinessIcon size={11} aria-hidden="true" />
          </span>
        )}
      </BaseNodeHeader>

      {(localizedRole || modelLabel || domainLabel || maxLoops !== undefined || parallelCount !== undefined || reviewerModel || showTiming) && (
        <BaseNodeContent>
          {localizedRole && (
            <p className="m-0 text-xs leading-snug text-muted-foreground">
              {localizedRole}
            </p>
          )}
          {(modelLabel || domainLabel || maxLoops !== undefined || parallelCount !== undefined) && (
            <div className="flex flex-wrap items-center gap-1.5">
              {modelLabel && (
                <span
                  className="max-w-full truncate rounded-md border border-border bg-muted/75 px-2 py-0.5 text-2xs text-foreground"
                  title={modelLabel}
                >
                  {modelLabel}
                </span>
              )}
              {domainLabel && (
                <NodeStatusBadge variant="secondary" data-task-domain={data.domain}>
                  {domainLabel}
                </NodeStatusBadge>
              )}
              {parallelCount !== undefined && (
                <NodeStatusBadge variant="secondary" title={messages.nodeCard.parallelWorkersTitle}>
                  ×{parallelCount}
                </NodeStatusBadge>
              )}
              {maxLoops !== undefined && (
                <NodeStatusBadge variant="secondary">
                  ↻ ×{maxLoops}
                </NodeStatusBadge>
              )}
            </div>
          )}
          {reviewerModel && (
            <p
              className="m-0 truncate text-2xs leading-snug text-muted-foreground"
              data-review-state={data.review_state}
              title={`${messages.nodeCard.microReview}: ${reviewerModel}`}
            >
              {messages.nodeCard.microReview}: {reviewerModel}{reviewMark}
            </p>
          )}
          {showTiming && (
            <span className="baton-node-timing gap-1" data-active={timingActive}>
              {timingActive && <span className="sr-only">{messages.liveClock.liveBadgeLabel}</span>}
              <span aria-hidden="true">{timingActive ? '●' : '⏱'}</span>
              {formatLiveDuration(displaySec, locale)}
            </span>
          )}
        </BaseNodeContent>
      )}

      {sources.length > 0 && (
        <BaseNodeFooter className="px-0 py-1.5">
          {sources.map((id) => (
            <div
              key={id}
              className="relative flex items-center justify-end px-3.5 py-0.5"
            >
              <span className="baton-node__port-tag">
                {translateHandle(id, locale)}
              </span>
              <Handle
                className="baton-node__handle"
                type="source"
                position={Position.Right}
                id={id}
                isConnectable={isConnectable}
              />
            </div>
          ))}
        </BaseNodeFooter>
      )}
    </BaseNode>
  );
});
