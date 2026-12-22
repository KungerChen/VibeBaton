import type { NodeType } from '../../types/graph';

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
