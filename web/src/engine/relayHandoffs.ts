import type { Edge } from '@xyflow/react';
import type { RunHandoff } from '../api/client';

const REF_KINDS: Record<string, string> = { 'live-task-': 'task', 'live-ms-': 'milestone' };

/** The handoff end (`planner`, `task:<id>`, `milestone:<id>`, `final_gate`) behind a live graph node id. */
export function handoffRefFromNodeId(nodeId: string): string | null {
  if (nodeId === 'live-planner') return 'planner';
  if (nodeId === 'live-final-gate') return 'final_gate';
  const [, prefix, id] = /^(live-task-|live-ms-)(.+)$/s.exec(nodeId) ?? [];
  return id ? `${REF_KINDS[prefix]}:${id}` : null;
}

/** The server handoff id (`<from>><to>`) for a live graph edge; panel edges have none. */
export function handoffIdForEdge(source: string, target: string): string | null {
  const from = handoffRefFromNodeId(source);
  const to = handoffRefFromNodeId(target);
  return from && to ? `${from}>${to}` : null;
}

/** The handoff the server listed for this edge, if any. */
export function handoffForEdge(
  edge: Pick<Edge, 'source' | 'target'>,
  handoffs: readonly RunHandoff[] | null,
): RunHandoff | null {
  const id = handoffIdForEdge(edge.source, edge.target);
  return (id && handoffs?.find((handoff) => handoff.id === id)) || null;
}

export const UNRECORDED_EDGE_STYLE = { strokeDasharray: '6 5', opacity: 0.55 } as const;

/**
 * Edges backed by a recorded handoff keep the live look. Every other edge (not recorded, not listed,
 * or the list not loaded yet) is dashed and faded, and never shows as active, already walked or failed.
 */
export function relayEdges(
  edges: readonly Edge[],
  handoffs: readonly RunHandoff[] | null,
  activeEdgeIds: ReadonlySet<string>,
  traversedEdgeIds: ReadonlySet<string>,
  failedEdgeIds: ReadonlySet<string>,
): { edges: Edge[]; activeEdgeIds: Set<string>; traversedEdgeIds: Set<string>; failedEdgeIds: Set<string> } {
  // One pass over the list; the first entry for an id wins, as in handoffForEdge.
  const recordedById = new Map<string, boolean>();
  for (const { id, recorded } of handoffs ?? []) if (!recordedById.has(id)) recordedById.set(id, recorded);
  const recordedEdgeIds = new Set<string>();
  const styled = edges.map((edge) => {
    const id = handoffIdForEdge(edge.source, edge.target);
    const recorded = id !== null && recordedById.get(id) === true;
    if (recorded) recordedEdgeIds.add(edge.id);
    const shown = { ...edge, data: { ...edge.data, recorded } };
    return recorded ? shown
      : { ...shown, className: 'guided-relay__edge--unrecorded', style: { ...edge.style, ...UNRECORDED_EDGE_STYLE } };
  });
  const keepRecorded = (ids: ReadonlySet<string>) => new Set([...ids].filter((id) => recordedEdgeIds.has(id)));
  return {
    edges: styled, activeEdgeIds: keepRecorded(activeEdgeIds),
    traversedEdgeIds: keepRecorded(traversedEdgeIds), failedEdgeIds: keepRecorded(failedEdgeIds),
  };
}
