import { memo, useCallback, useMemo } from 'react';
import type { RunHandoff } from '../../api/client';
import { graphToFlow } from '../../engine/flowAdapter';
import { projectLiveRunCanvas, type LiveRunGraphView } from '../../engine/liveRunGraph';
import { relayEdges } from '../../engine/relayHandoffs';
import { MESSAGES, type Locale } from '../../i18n/messages';
import type { ExecutionState } from '../../types/graph';
import { cn } from '../../lib/utils';
import { CanvasWorkspace } from '../CanvasWorkspace';
import type { BatonFlowNode } from '../nodes/BatonNode';
import type { RelaySelection } from './GuidedWorkbench';

const noop = () => {};

/** Changes only when the steps or lines of the relay graph change, never with their status. */
export function relayStructureKey(view: LiveRunGraphView): string {
  return [...view.graph.nodes.map((node) => node.id), ...view.graph.edges.map((edge) => edge.id)].join('|');
}

/**
 * The steps the graph keeps readable: those waiting for the user, then failed ones, then running ones, then the next
 * one to start. Tasks go before the milestone or gate that only mirrors them.
 */
export function canvasFocusIds(view: LiveRunGraphView, waitingNodeIds: readonly string[] = []): string[] {
  const ids = view.graph.nodes.map((node) => node.id);
  const waiting = waitingNodeIds.filter((id) => ids.includes(id));
  if (waiting.length) return waiting;
  const inState = (...states: ExecutionState[]) => {
    const found = ids.filter((id) => states.includes(view.nodeStates[id] ?? 'idle'));
    const tasks = found.filter((id) => id.startsWith('live-task-'));
    return tasks.length ? tasks : found;
  };
  for (const found of [inState('failed'), inState('active', 'retrying', 'escalated')]) if (found.length) return found;
  const next = ids.find((id) => view.nodeStates[id] !== 'passed') ?? ids.at(-1);
  return next ? [next] : [];
}

export interface GuidedLiveCanvasProps {
  view: LiveRunGraphView;
  /** The server's handoff list; null until it has been read. */
  handoffs: readonly RunHandoff[] | null;
  selection: RelaySelection | null;
  locale: Locale;
  /** Node ID to the models chosen by hand for it; those nodes show a "Manual" mark. */
  manualModels?: Readonly<Record<string, string>>;
  /** Nodes with an open human decision, the one shown in the drawer first. */
  waitingNodeIds?: readonly string[];
  onSelect(selection: RelaySelection | null): void;
}

/** The read-only live relay graph of Build: clicking only selects; nothing here edits the graph. */
function GuidedLiveCanvasInner({
  view,
  handoffs,
  selection,
  locale,
  manualModels,
  waitingNodeIds,
  onSelect,
}: GuidedLiveCanvasProps) {
  const copy = MESSAGES[locale].guided.relay;
  const waitingNodeIdSet = useMemo(() => new Set(waitingNodeIds), [waitingNodeIds]);
  const flow = useMemo(() => {
    const { nodes, edges } = graphToFlow(projectLiveRunCanvas(view.graph).graph, view.nodeStates);
    const labels = new Map(nodes.map((node) => [node.id, node.data.label]));
    const marked = nodes.map((node): BatonFlowNode => {
      const waiting = waitingNodeIdSet.has(node.id);
      return {
        ...node,
        ariaRole: 'button',
        ariaLabel: `${node.data.label} · ${waiting ? copy.waitingForYou : copy.node.states[node.data.state]}`,
        domAttributes: { 'aria-roledescription': copy.nodeRole },
        ...(waiting ? { className: 'guided-relay__node--waiting' } : {}),
        data: {
          ...node.data,
          ...(waiting ? { waiting_for_user: true } : {}),
          ...(manualModels?.[node.id] ? { manual_models: manualModels[node.id] } : {}),
        },
      };
    })
      // React Flow renders in array order, so this is also the Tab order: column by column, top to bottom.
      .sort((a, b) => a.position.x - b.position.x || a.position.y - b.position.y);
    const named = edges.map((edge) => ({
      ...edge, ariaLabel: copy.handoffAria(labels.get(edge.source) ?? edge.source, labels.get(edge.target) ?? edge.target),
      domAttributes: { 'aria-roledescription': undefined },
    }));
    return { nodes: marked, ...relayEdges(named, handoffs, view.activeEdgeIds, view.traversedEdgeIds, view.failedEdgeIds) };
  }, [view, handoffs, manualModels, waitingNodeIdSet, copy]);

  const shownNodes = useMemo(() => flow.nodes.map((node) => selection?.kind === 'node' && node.id === selection.id
    ? { ...node, className: cn(node.className, 'guided-relay__node--selected') } : node), [flow.nodes, selection]);
  const shownEdges = useMemo(() => flow.edges.map((edge) => selection?.kind === 'edge' && edge.id === selection.id
    ? { ...edge, className: cn(edge.className, 'guided-relay__edge--selected') } : edge), [flow.edges, selection]);

  const focus = useMemo(() => ({
    nodeIds: canvasFocusIds(view, waitingNodeIds),
    selectedIds: !selection ? [] : selection.kind === 'node' ? [selection.id]
      : flow.edges.filter((edge) => edge.id === selection.id).flatMap((edge) => [edge.source, edge.target]),
    locateLabel: copy.locate,
  }), [view, waitingNodeIds, selection, flow.edges, copy.locate]);

  const handleNodeClick = useCallback((id: string) => onSelect({ kind: 'node', id }), [onSelect]);
  const handleEdgeClick = useCallback((id: string) => onSelect({ kind: 'edge', id }), [onSelect]);
  const handlePaneClick = useCallback(() => onSelect(null), [onSelect]);

  return (
    <>
      <CanvasWorkspace
        // The graph grows when the plan arrives; a new set of steps is brought into view again.
        key={relayStructureKey(view)}
        nodes={shownNodes}
        edges={shownEdges}
        onNodesChange={noop}
        onEdgesChange={noop}
        onConnect={noop}
        onSelectionChange={noop}
        activeEdgeIds={flow.activeEdgeIds}
        traversedEdgeIds={flow.traversedEdgeIds}
        runState={view.runState}
        failedEdgeIds={flow.failedEdgeIds}
        readOnly
        focus={focus}
        waitingNodeIds={waitingNodeIdSet}
        onNodeClick={handleNodeClick}
        onEdgeClick={handleEdgeClick}
        onPaneClick={handlePaneClick}
      />
      <div className="guided-relay__legend" role="note" aria-label={copy.legendAria}>
        <span className="guided-relay__legend-item">
          <span className="guided-relay__swatch" aria-hidden="true" />{copy.legendRecorded}
        </span>
        <span className="guided-relay__legend-item">
          <span className="guided-relay__swatch guided-relay__swatch--planned" aria-hidden="true" />{copy.legendPlanned}
        </span>
      </div>
    </>
  );
}

export const GuidedLiveCanvas = memo(GuidedLiveCanvasInner) as unknown as typeof GuidedLiveCanvasInner;
