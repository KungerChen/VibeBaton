import { useEffect, useMemo } from 'react';
import { useNodesState } from '@xyflow/react';
import type { RunHandoff } from '../../api/client';
import { graphToFlow } from '../../engine/flowAdapter';
import { projectLiveRunCanvas, type LiveRunGraphView } from '../../engine/liveRunGraph';
import { relayEdges } from '../../engine/relayHandoffs';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { cn } from '../../lib/utils';
import { CanvasWorkspace } from '../CanvasWorkspace';
import type { BatonFlowNode } from '../nodes/BatonNode';
import type { RelaySelection } from './GuidedWorkbench';

const noop = () => {};

/** Changes only when the steps or lines of the relay graph change, never with their status. */
export function relayStructureKey(view: LiveRunGraphView): string {
  return [...view.graph.nodes.map((node) => node.id), ...view.graph.edges.map((edge) => edge.id)].join('|');
}

export interface GuidedLiveCanvasProps {
  view: LiveRunGraphView;
  /** The server's handoff list; null until it has been read. */
  handoffs: readonly RunHandoff[] | null;
  selection: RelaySelection | null;
  locale: Locale;
  /** Node ID to the models chosen by hand for it; those nodes show a "Manual" mark. */
  manualModels?: Readonly<Record<string, string>>;
  onSelect(selection: RelaySelection | null): void;
}

/** The read-only live relay graph of Build: clicking only selects; nothing here edits the graph. */
export function GuidedLiveCanvas({
  view,
  handoffs,
  selection,
  locale,
  manualModels,
  onSelect,
}: GuidedLiveCanvasProps) {
  const flow = useMemo(() => {
    const { nodes, edges } = graphToFlow(projectLiveRunCanvas(view.graph).graph, view.nodeStates);
    const marked = manualModels ? nodes.map((node) => manualModels[node.id]
      ? { ...node, data: { ...node.data, manual_models: manualModels[node.id] } } : node) : nodes;
    return { nodes: marked, ...relayEdges(edges, handoffs, view.activeEdgeIds, view.traversedEdgeIds, view.failedEdgeIds) };
  }, [view, handoffs, manualModels]);
  const [nodes, setNodes, onNodesChange] = useNodesState<BatonFlowNode>(flow.nodes);

  useEffect(() => {
    setNodes(flow.nodes);
  }, [setNodes, flow.nodes]);

  const shownNodes = useMemo(() => nodes.map((node) => selection?.kind === 'node' && node.id === selection.id
    ? { ...node, className: 'guided-relay__node--selected' } : node), [nodes, selection]);
  const shownEdges = useMemo(() => flow.edges.map((edge) => selection?.kind === 'edge' && edge.id === selection.id
    ? { ...edge, className: cn(edge.className, 'guided-relay__edge--selected') } : edge), [flow.edges, selection]);
  const copy = MESSAGES[locale].guided.relay;

  return (
    <>
      <CanvasWorkspace
        // The graph grows when the plan arrives; a new set of steps is fitted into view again.
        key={relayStructureKey(view)}
        nodes={shownNodes}
        edges={shownEdges}
        onNodesChange={onNodesChange}
        onEdgesChange={noop}
        onConnect={noop}
        onSelectionChange={noop}
        activeEdgeIds={flow.activeEdgeIds}
        traversedEdgeIds={flow.traversedEdgeIds}
        runState={view.runState}
        failedEdgeIds={flow.failedEdgeIds}
        readOnly
        onNodeClick={(id) => onSelect({ kind: 'node', id })}
        onEdgeClick={(id) => onSelect({ kind: 'edge', id })}
        onPaneClick={() => onSelect(null)}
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
