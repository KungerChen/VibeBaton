import type { WorkflowGraph } from '../../types/graph';

export const deepseek_bulk_factory: WorkflowGraph = {
  schema_version: '1.0',
  id: 'deepseek_bulk_factory',
  name: 'OpenCode Go Bulk Factory',
  difficulty: 'intermediate',
  description: 'OpenCode Go plans batches and executes them across parallel workers. Automated tests check each batch before human sign-off.',
  recommended_for: [
    'Repository-wide migrations with OpenCode Go',
    'Bulk test generation with OpenCode Go',
  ],
  category: 'bulk_batch',
  required_providers: ['opencode_cli'],
  cost_tier: 'low',
  nodes: [
    {
      id: 'plan',
      type: 'planner_node',
      label: 'Batch Planning (OpenCode Go)',
      role: 'tactical_planner',
      position: { x: 80, y: 160 },
      config: { provider: 'opencode_cli', model: 'deepseek-v4.1-flash@max' },
    },
    {
      id: 'worker',
      type: 'worker_node',
      label: 'Parallel Batch Workers (OpenCode Go)',
      role: 'bulk_worker',
      position: { x: 380, y: 160 },
      config: { provider: 'opencode_cli', model: 'deepseek-v4.1-flash@max', concurrency: 4 },
    },
    {
      id: 'gate',
      type: 'gate_node',
      label: 'Test Changes from OpenCode Go',
      position: { x: 680, y: 160 },
      config: { commands: ['python -m unittest discover -s tests'] },
    },
    {
      id: 'human_final',
      type: 'human_gate_node',
      label: 'OpenCode Go Batch Sign-Off',
      position: { x: 980, y: 160 },
      config: {},
    },
  ],
  edges: [
    { id: 'e1', source: 'plan', sourceHandle: 'out', target: 'worker', targetHandle: 'in' },
    { id: 'e2', source: 'worker', sourceHandle: 'out', target: 'gate', targetHandle: 'in' },
    { id: 'e3', source: 'gate', sourceHandle: 'pass', target: 'human_final', targetHandle: 'in' },
    { id: 'e4', source: 'gate', sourceHandle: 'fail', target: 'worker', targetHandle: 'fix', max_loops: 2 },
  ],
};
