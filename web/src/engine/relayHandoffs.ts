import type { Edge } from '@xyflow/react';
import type { RunHandoff } from '../api/client';
import { cn } from '../lib/utils';

/** The handoff end (`planner`, `task:<id>`, `milestone:<id>`, `final_gate`) behind a live graph node id. */
export function handoffRefFromNodeId(nodeId: string): string | null {
  if (nodeId === 'live-planner') return 'planner';
  if (nodeId === 'live-final-gate') return 'final_gate';
  const [, kind, id] = /^live-(task|ms)-(.+)$/s.exec(nodeId) ?? [];
  return id ? `${kind === 'ms' ? 'milestone' : kind}:${id}` : null;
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
  // One pass over the list, reversed so that the first entry for an id wins, as in handoffForEdge.
  const recordedById = new Map(handoffs?.map(({ id, recorded }) => [id, recorded] as const).reverse());
  const styled = edges.map((edge) => {
    const id = handoffIdForEdge(edge.source, edge.target);
    const recorded = id !== null && recordedById.get(id) === true;
    const shown = { ...edge, data: { ...edge.data, recorded } };
    const className = cn('guided-relay__edge--unrecorded', edge.className);
    return recorded ? shown : { ...shown, className, style: { ...edge.style, ...UNRECORDED_EDGE_STYLE } };
  });
  const keep = (ids: ReadonlySet<string>) => new Set(styled.flatMap(({ id, data }) => data.recorded && ids.has(id) ? [id] : []));
  return {
    edges: styled, activeEdgeIds: keep(activeEdgeIds),
    traversedEdgeIds: keep(traversedEdgeIds), failedEdgeIds: keep(failedEdgeIds),
  };
}
