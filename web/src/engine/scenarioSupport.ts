import type { Scenario, WorkflowGraph } from '../types/graph';

type ScriptSupport = { supported: true } | { supported: false; recommendedPresetId: 'flagship_4tier' };
export type ScenarioSupport = Record<Scenario, ScriptSupport>;

export function detectScenarioSupport(graph: WorkflowGraph): ScenarioSupport {
  const types = new Map(graph.nodes.map(({ id, type }) => [id, type]));
  const retry = graph.edges.some((edge) => types.get(edge.source) === 'gate_node' && edge.sourceHandle === 'fail');
  const escalate = graph.edges.some((edge) => types.get(edge.source) === 'reviewer_node'
    && (edge.sourceHandle === 'escalate' || edge.sourceHandle === 'minor_fix'));
  const unsupported = { supported: false, recommendedPresetId: 'flagship_4tier' } as const;
  return {
    happy_path: { supported: true },
    gate_retry: retry ? { supported: true } : unsupported,
    escalate: escalate ? { supported: true } : unsupported,
  };
}
