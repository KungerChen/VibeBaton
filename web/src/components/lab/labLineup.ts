import type { WorkflowGraph } from '../../types/graph';

export interface LabLineupHandoff {
  roles: Record<string, string>;
  model_overrides: Record<string, string>;
  mode: 'overnight' | 'panel';
}

export function lineupFromGraph(graph: WorkflowGraph): LabLineupHandoff {
  const roles: Record<string, string> = Object.create(null);
  const model_overrides: Record<string, string> = Object.create(null);
  for (const node of graph.nodes) {
    const role = node.role?.trim();
    const config = node.config;
    const provider = typeof config?.provider === 'string' ? config.provider.trim() : '';
    if (!role || !provider || Object.hasOwn(roles, role)) continue;
    roles[role] = provider;
    const pinned = config?.pinned === true && typeof config.assigned_model === 'string' && config.assigned_model.trim();
    const model = pinned || (typeof config?.model === 'string' ? config.model.trim() : '');
    if (model) model_overrides[role] = model.includes(':') ? model : `${provider}:${model}`;
  }
  return { roles, model_overrides, mode: graph.category === 'panel' ? 'panel' : 'overnight' };
}
